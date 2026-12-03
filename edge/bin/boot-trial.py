#!/usr/bin/env python3
"""Single-writer boot trial and exact legacy entrypoint fallback; no hardware I/O."""
import hashlib,json,os,secrets,signal,stat,subprocess,sys,tempfile,time,urllib.request
from pathlib import Path
BASE=Path("/data/solar-fortress")
SRC=BASE/"src"
STATE=BASE/"state/boot-trial"
ARMED=STATE/"armed.json"
APPROVAL=Path("/run/solar-fortress-boot-approval.json")
HEARTBEAT=Path("/run/solar-fortress-control.json")
LEGACY="6803f8fc4c8ac9891f8ce622488537761e0f7a21"
WATCHDOG="036444d9d7352d83568ed456098043bd43b1b128"
def blob(data):return hashlib.sha1(("blob %d\0"%len(data)).encode()+data).hexdigest()
def boot():return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
def private(path,mode):
    st=path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or stat.S_IMODE(st.st_mode)!=mode:raise RuntimeError("Unsafe file: "+str(path))
    return path.read_bytes()
def atomic(path,data,mode=0o600):
    fd,tmp=tempfile.mkstemp(prefix=".boot-trial-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            os.fchmod(f.fileno(),mode);f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
        fd=os.open(path.parent,os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def record(v,phase,detail):
    v.update(phase=phase,detail=detail,updated_at=time.time())
    atomic(ARMED,json.dumps(v,allow_nan=False).encode())
    print("BOOT TRIAL:",phase,detail,flush=True)
def writers():
    found=[]
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():continue
        try:
            args=(p/"cmdline").read_bytes().split(b"\0")
            if not args or b"python" not in args[0]:continue
            if b"--apply" in args and any(a.rsplit(b"/",1)[-1]==b"solar_fortress.py" for a in args):found.append(int(p.name))
        except OSError:continue
    return sorted(found)
def backups():
    original=private(STATE/"legacy-controller.py",0o600)
    watchdog=private(STATE/"legacy-watchdog.sh",0o600)
    if blob(original)!=LEGACY or blob(watchdog)!=WATCHDOG:raise RuntimeError("Rollback backup identity mismatch")
    return original,watchdog
def restore_watchdog(v,watchdog):
    atomic(BASE/"bin/watchdog.sh",watchdog,v["watchdog_mode"])
    if blob((BASE/"bin/watchdog.sh").read_bytes())!=WATCHDOG:raise RuntimeError("Watchdog restore verification failed")
def rollback(v,reason):
    if writers():raise RuntimeError("Cannot roll back while an electrical writer remains")
    original,watchdog=backups()
    APPROVAL.unlink(missing_ok=True)
    atomic(SRC/"solar_fortress.py",original,v["controller_mode"])
    if blob((SRC/"solar_fortress.py").read_bytes())!=LEGACY:raise RuntimeError("Legacy restore verification failed")
    record(v,"rolled_back",reason)
    restore_watchdog(v,watchdog)
    print("PASS: exact legacy controller restored; watchdog will launch normal policy",flush=True)
    return 0
def healthy(h,pid,b,now):
    return (isinstance(h,dict) and h.get("pid")==pid and h.get("boot")==b
            and h.get("version")=="storm-control-v1" and h.get("commissioned") is False
            and type(h.get("mono")) in (int,float) and 0<=now-h["mono"]<=8
            and h.get("owner")!="test" and h.get("ac_available") is True
            and type(h.get("soc")) in (int,float) and 25<h["soc"]<=100
            and h.get("maintenance_phase")=="idle"
            and type(h.get("full_age")) in (int,float) and 0<=h["full_age"]
            and h.get("observed_mode") in ("battery_first","pass_through","grid_charging")
            and h.get("requested_mode") in ("battery_first","pass_through","grid_charging"))
def read_health(pid):
    try:
        h=json.loads(private(HEARTBEAT,0o600))
        if not healthy(h,pid,boot(),time.monotonic()):return None
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:8080/api/status",timeout=3) as f:d=json.load(f)
        c=d.get("storm_control")
        if d.get("controller_running") is not True or d.get("victron_connected") is not True or not isinstance(c,dict) or c.get("pid")!=pid:return None
        return h["mono"]
    except (OSError,ValueError,TypeError,RuntimeError):return None
def stop(child,read_only):
    if child.poll() is not None:return True
    child.terminate()
    try:child.wait(timeout=20 if read_only else 90);return True
    except subprocess.TimeoutExpired:
        if not read_only:return False
        # Before the unique approval token is written, this candidate cannot
        # invoke apply_mode. Only that unapproved read-only child may be killed.
        child.kill();child.wait(timeout=10);return True
def main():
    if os.geteuid()!=0:raise RuntimeError("Root required")
    st=STATE.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=0 or stat.S_IMODE(st.st_mode)!=0o700:raise RuntimeError("Unsafe trial state")
    v=json.loads(private(ARMED,0o600));original,watchdog=backups()
    if writers():print("BOOT TRIAL: existing writer; refusing second launch",flush=True);return 75
    if v["phase"] in ("accepted","rolled_back"):
        restore_watchdog(v,watchdog);return 0
    if v["phase"]!="armed":return rollback(v,"Previous trial interrupted or failed before acceptance")
    if blob((SRC/"solar_fortress.py").read_bytes())!=v["candidate_blob"]:return rollback(v,"Candidate source changed after arming")
    operator=BASE/"state/operator"
    if any((operator/n).exists() for n in ("storm-commissioned.json","storm-test.json")):return rollback(v,"Unexpected storm actuation permit")
    record(v,"trial","Starting one-shot local boot validation")
    APPROVAL.unlink(missing_ok=True)
    try:
        subprocess.run([sys.executable,"-u",str(SRC/"full_sim_test.py")],cwd=SRC,check=True,timeout=90)
    except (subprocess.SubprocessError,OSError) as ex:return rollback(v,"Candidate self-test failed: "+type(ex).__name__)
    token=secrets.token_hex(32)
    env=dict(os.environ,SOLAR_FORTRESS_BOOT_TRIAL_TOKEN=token)
    child=subprocess.Popen([sys.executable,"-u","solar_fortress.py","--apply","--interval","1","--status-every","300"],cwd=SRC,env=env)
    approved=False
    interrupted=False
    def shutdown(signum,frame):
        nonlocal interrupted
        interrupted=True
    signal.signal(signal.SIGTERM,shutdown);signal.signal(signal.SIGINT,shutdown)
    try:
        deadline=time.monotonic()+120;first=None;last=None
        while time.monotonic()<deadline and not interrupted and child.poll() is None:
            sample=read_health(child.pid)
            if sample is None:first=None;last=None
            elif sample!=last:
                if first is None:first=sample
                last=sample
                if sample-first>=15:break
            time.sleep(1)
        else:
            if not stop(child,True):return 75
            if interrupted:return 75
            return rollback(v,"Candidate failed local read-only heartbeat/telemetry trial")
        if writers()!=[child.pid]:raise RuntimeError("Unexpected writer identity")
        # Approval is the only mechanism that unlocks the boot-trial process.
        # A failed or interrupted approval is treated conservatively as live.
        atomic(APPROVAL,json.dumps({"boot":boot(),"pid":child.pid,"token":token}).encode())
        approved=True
        record(v,"probation","Read-only trial passed; normal policy enabled, storm disabled")
        start=time.monotonic();last_good=start
        while not interrupted and child.poll() is None:
            now=time.monotonic()
            if read_health(child.pid) is not None:last_good=now
            if now-start>=60 and now-last_good<=8:
                record(v,"accepted","Healthy read-only trial and normal-policy probation")
                restore_watchdog(v,watchdog)
                APPROVAL.unlink(missing_ok=True)
                print("PASS: boot trial accepted; storm remains uncommissioned",flush=True)
                while not interrupted and child.poll() is None:time.sleep(2)
                if interrupted:stop(child,False)
                return 0 if child.poll() is not None else 75
            if now-last_good>=120:break
            time.sleep(2)
        if not stop(child,False):
            record(v,"blocked","Candidate did not stop cooperatively; never launch a second writer")
            return 75
        if interrupted:return 75
        return rollback(v,"Candidate failed normal-policy probation")
    except BaseException:
        read_only=not approved and not APPROVAL.exists()
        if stop(child,read_only) and not interrupted:return rollback(v,"Unexpected boot trial supervisor failure")
        record(v,"blocked","Trial interrupted or child did not stop; no second writer")
        return 75
if __name__=="__main__":sys.exit(main())
