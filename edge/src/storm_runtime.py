"""Local-only runtime for the existing single electrical writer."""
import fcntl,hashlib,json,os,time
from functools import lru_cache
from pathlib import Path
import local_settings as s
import storm_protocol as p
from storm_policy import choose
VERSION="storm-control-v1"
STATUS=Path("/run/solar-fortress-control.json")
def boot():return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
@lru_cache(maxsize=4)
def _fingerprint(files):
    return hashlib.sha256(b"".join(hashlib.sha256(Path(n).read_bytes()).digest() for n,_,_,_ in files)).hexdigest()
def fingerprint():
    names=("solar_fortress.py","storm_runtime.py","storm_policy.py","storm_protocol.py","storm_commands.py","victron_hardware.py","controller.py","maintenance_runtime.py","maintenance_policy.py")
    files=[]
    for n in names:
        path=Path(__file__).with_name(n);st=path.stat()
        files.append((str(path),st.st_mtime_ns,st.st_size,st.st_ino))
    return _fingerprint(tuple(files))
def gate():
    try:
        g=s.read(s.ROOT/"storm-commissioned.json")
        if g and g.get("version")==VERSION and p.number(g.get("commissioned_at")) and 0<g["commissioned_at"]<=time.time() and g.get("fingerprint")==fingerprint():return g
    except (OSError,ValueError,TypeError,RuntimeError):pass
    return None
def fresh_status():
    try:
        r=s.read(STATUS)
        if r and r["boot"]==boot() and 0<=time.monotonic()-r["mono"]<=10 and r["version"]==VERSION:return r
    except (OSError,ValueError,KeyError,TypeError,RuntimeError):pass
    return None
def publish(record):
    # Volatile status, not an input. Atomic rename; no persistent wear.
    import tempfile
    fd,tmp=tempfile.mkstemp(prefix=".sf-control-",dir="/run")
    try:
        with os.fdopen(fd,"w") as f:json.dump(record,f,allow_nan=False)
        os.replace(tmp,STATUS)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def manual_valid(r,g,now,mono,b):
    if not r or not g or r.get("mode") not in ("full_charge","storm_charging","storm_pass_through","normal"):return None
    try:
        if not all(p.number(r[k]) for k in ("requested_at","expires_at","hold_hours")):return None
        if not g["commissioned_at"]<=r["requested_at"]<=now<r["expires_at"] or not 1<=r["hold_hours"]<=168:return None
        if r["confirmed_full_at"] is None:
            if not 3600<=r["expires_at"]-r["requested_at"]<=720*3600:return None
        elif not p.number(r["confirmed_full_at"]) or not r["requested_at"]<r["confirmed_full_at"]<=now:return None
        elif r["mode"]=="full_charge" and abs(r["expires_at"]-r["confirmed_full_at"]-r["hold_hours"]*3600)>1:return None
        elif r["mode"]!="full_charge" and not 3600<=r["expires_at"]-r["requested_at"]<=720*3600:return None
        if r.get("recharge_started_at") is not None and (not p.number(r["recharge_started_at"]) or not r["requested_at"]<=r["recharge_started_at"]<=now):return None
        if r.get("boot")==b and (not p.number(r.get("deadline_mono")) or mono>=r["deadline_mono"]):return None
        return r
    except (KeyError,TypeError):return None
def save_manual_if_current(old,new,now,mono,b):
    fd=os.open(s.ROOT/"accounts.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        path=s.ROOT/"storm-manual.json"
        if s.read(path)!=old:return False
        new=dict(new,boot=b,deadline_mono=mono+max(0,new["expires_at"]-now))
        s.atomic(path,new);return True
    except BlockingIOError:return False
    finally:os.close(fd)
class Runtime:
    def __init__(self):
        self.b=boot();self.last_mono=0;self.previous=None;self.last_wall=0;self.last_tick=0
    def evaluate(self,snapshot,baseline,full_age,emergency_soc,maintenance_phase,maintenance_ok):
        now=time.time();mono=time.monotonic();g=gate()
        actual=snapshot.operating_mode.value
        # Clock rollback invalidates all overrides for this boot until caught up.
        if now<self.last_wall-30:
            self.last_tick=mono
            return baseline,"Clock untrusted; normal local policy","safety",False,None
        self.last_wall=max(self.last_wall,now)
        s.safe_dir()
        cfg_record=s.read(s.ROOT/"storm-settings.json")
        cfg=p.migrate(cfg_record["values"] if cfg_record else p.defaults())
        plan=p.usable(s.read(s.ROOT/"storm-plan.json"),cfg,now,mono,self.b)
        raw=s.read(s.ROOT/"storm-manual.json")
        manual=manual_valid(raw,g,now,mono,self.b)
        # Observe commissioning requests only after local root creates a bounded test permit.
        test=s.read(s.ROOT/"storm-test.json")
        if not g and test and test.get("boot")==self.b and p.number(test.get("deadline_mono")) and 0<test["deadline_mono"]-mono<=180 and p.number(test.get("expires_at")) and 0<test["expires_at"]-now<=180 and test.get("mode") in ("pass_through","grid_charging","battery_first") and snapshot.ac_available and snapshot.soc>max(emergency_soc,30) and maintenance_phase=="idle" and maintenance_ok and p.number(full_age):
            return test["mode"],"On-site supervised hardware transition test","test",True,plan
        if not maintenance_ok:return baseline,"Maintenance telemetry error; original local policy","safety",False,plan
        # Automatic latch is persisted only when commissioned.
        prior=s.read(s.ROOT/"storm-auto-state.json") if g else self.previous
        mode,why,next_state,next_manual,owner=choose(now,snapshot.soc,full_age,snapshot.ac_available,baseline,emergency_soc,manual,plan,prior,cfg["recharge_soc"])
        if g:
            if next_state!=prior:
                s.atomic(s.ROOT/"storm-auto-state.json",next_state)
            if next_manual is not None and manual is not None and next_manual!=manual:
                if not save_manual_if_current(raw,next_manual,now,mono,self.b):
                    return baseline,"Manual request changed; re-evaluating","normal",False,plan
            # On a new boot re-establish monotonic failsafe for a still-valid manual lease.
            elif manual and manual.get("boot")!=self.b:
                if not save_manual_if_current(raw,manual,now,mono,self.b):
                    return baseline,"Manual lease changed; re-evaluating","normal",False,plan
        else:self.previous=next_state
        return mode,why,owner,bool(g),plan
    def report(self,snapshot,decision,proposed,reason,owner,enabled,plan,full_age,phase):
        mono=time.monotonic()
        if mono-self.last_mono<1:return
        self.last_mono=mono
        publish({"version":VERSION,"boot":self.b,"mono":mono,"epoch":time.time(),"pid":os.getpid(),"commissioned":bool(gate()),"owner":owner,"proposed_mode":proposed,"requested_mode":decision.requested_mode.value,"reason":decision.reason,"storm_reason":reason,"observed_mode":snapshot.operating_mode.value,"soc":snapshot.soc,"ac_available":snapshot.ac_available,"full_age":full_age,"maintenance_phase":phase,"plan_expires":plan.get("expires_at") if plan else None})
