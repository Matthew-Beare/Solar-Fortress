"""Read-only explanation using current verified policy and existing controller log."""
import hashlib
import json
import math
from pathlib import Path
import re
import time
from functools import lru_cache
ROOT=Path("/data/solar-fortress")
LOG=ROOT/"logs/solar-fortress.log"
CONFIG=ROOT/"config/controller.json"
MODE={"PASS THROUGH":"pass_through","GRID CHARGING":"grid_charging","BATTERY FIRST":"battery_first","INVERTING":"battery_first"}
REQUEST=re.compile(r"^MODE CHANGE REQUEST: (battery_first|pass_through|grid_charging) -> (battery_first|pass_through|grid_charging)$")
APPLIED=re.compile(r"^MODE CHANGE APPLIED: (battery_first|pass_through|grid_charging)$")
@lru_cache(maxsize=12)
def file_hash(path,mtime,size,inode):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def sha(path):
    st=path.stat()
    return file_hash(str(path),st.st_mtime_ns,st.st_size,st.st_ino)
def last_transition(text):
    pending=why=last=None
    for line in text.splitlines():
        line=line.strip()
        if line.startswith(("Solar Fortress starting","Solar Fortress watchdog start:","HARDWARE ERROR","RESETTING QUALIFICATION","Solar Fortress exited")):
            pending=why=last=None
        m=REQUEST.fullmatch(line)
        if m:
            pending=m.group(2);why=None
        elif line.startswith("Reason: ") and pending:
            why=line[8:][:300]
        else:
            m=APPLIED.fullmatch(line)
            if m:
                if pending==m.group(1) and why:
                    last=(pending,why)
                    pending=why=None
                elif not last or last[0]!=m.group(1):
                    last=None
    return None if pending else last
@lru_cache(maxsize=2)
def tail_transition(inode,size,mtime):
    with LOG.open("rb") as f:
        f.seek(max(0,size-256*1024))
        data=f.read(256*1024)
    return last_transition(data.decode("utf-8",errors="replace"))
def logged():
    try:
        st=LOG.stat()
        return tail_transition(st.st_ino,st.st_size,st.st_mtime_ns)
    except OSError:return None
def explain(s,c,record=None):
    mode=MODE.get(s.get("mode"))
    if not mode or s.get("controller_running") is not True or s.get("victron_connected") is not True:return None
    soc=float(s["soc"])
    t=c["soc_thresholds"]
    low,cut,target=(float(t[k]) for k in ("grid_charge","grid_pass_through","battery_return"))
    if not math.isfinite(soc) or not 0<=soc<=100 or not 0<=low<cut<target<=100:return None
    m=s.get("maintenance",{})
    if s.get("ac_present") is False and mode=="battery_first":
        return mode,"Utility power is unavailable. Battery supplies the load.","live_state"
    if m.get("available") is not True:return None
    phase=m.get("phase")
    if phase=="hold":return mode,"Scheduled full-charge maintenance hold is active.","live_state"
    if phase=="requested":return mode,"Scheduled battery maintenance charge is active.","live_state"
    if phase!="idle":return None
    if mode=="pass_through":
        if soc<=low:return mode,f"Battery SOC is at or below the {low:g}% grid-charge threshold.","current_policy"
        if soc>=target:return mode,f"Battery SOC has reached the {target:g}% battery-return threshold.","current_policy"
        if record==("pass_through","SOC <= pass-through threshold for 60-second qualification"):
            return mode,f"Battery SOC remained at or below {cut:g}% for 60 seconds. Returning to battery power at {target:g}%.","recorded_transition"
        if record==("pass_through","SOC >= pass-through threshold for 60-second stop-charge qualification"):
            return mode,f"Battery reached the stop-charge threshold for 60 seconds. Returning to battery power at {target:g}%.","recorded_transition"
        if soc<=cut:
            return mode,f"Battery SOC is {soc:.1f}%, at or below the {cut:g}% cutoff. Returning to battery power at {target:g}%.","current_policy"
        return mode,f"Waiting for battery SOC to recover to {target:g}%.","current_policy"
    if mode=="grid_charging":
        if record==("grid_charging","SOC <= grid-charge threshold for 60-second qualification"):
            return mode,f"Battery SOC remained at or below the grid-charge threshold for 60 seconds. Current threshold: {low:g}%.","recorded_transition"
        if soc<cut:return mode,f"Battery SOC is below the {cut:g}% stop-charge threshold. Grid charging continues.","current_policy"
        return mode,f"Battery SOC has reached the {cut:g}% stop-charge threshold.","current_policy"
    return None
def normal_reason(d, snapshot, config):
    """Explain only a verified normal-policy heartbeat; never change its decision."""
    reason=d["reason"]
    if d.get("owner")!="normal" or d.get("maintenance_phase")!="idle" or d.get("ac_available") is not True:
        return reason
    mode=d.get("requested_mode")
    if mode!=d.get("observed_mode") or MODE.get(snapshot.get("mode"))!=mode:
        return reason
    t=config["soc_thresholds"]
    low,cut,target=(float(t[k]) for k in ("grid_charge","grid_pass_through","battery_return"))
    soc=float(d["soc"])
    if not 0<=low<cut<target<=100 or not math.isfinite(soc) or not 0<=soc<=100:
        return reason
    if mode=="pass_through" and reason=="Grid pass-through continues" and low<soc<target:
        return f"Waiting for battery SOC to recover to {target:g}%."
    if mode=="grid_charging" and reason=="Grid charging continues" and soc<cut:
        return f"Grid charging continues until battery SOC reaches {cut:g}% (currently {soc:.1f}%)."
    if mode=="pass_through" and reason=="Waiting for grid-charge qualification" and soc<=low:
        seconds=float(config["qualification_seconds"]["grid_charge"])
        if math.isfinite(seconds) and seconds>0:
            return f"Battery SOC is at or below {low:g}% ({soc:.1f}%). Waiting for the {seconds:g}-second grid-charge qualification."
    if mode=="grid_charging" and reason=="Waiting for stop-charge qualification" and soc>=cut:
        seconds=float(config["qualification_seconds"]["stop_grid_charge"])
        if math.isfinite(seconds) and seconds>0:
            return f"Battery SOC reached {cut:g}% ({soc:.1f}%). Waiting for the {seconds:g}-second stop-charge qualification."
    return reason

def verified_policy(d):
    # The running normal controller reads this file at initialization, and
    # after maintenance transitions. Do not assume a later edit is active.
    if sha(ROOT/"src"/"controller.py")!="7b97d2f658ffe7d253d81b940bdfe6128ba7ec01dc730095b9d514e808fc52d9":
        return None
    import os
    pid=int(d["pid"])
    if pid<=1:return None
    proc=Path("/proc")/str(pid)
    args=(proc/"cmdline").read_bytes().split(b"\0")
    if b"--apply" not in args or not any(x==b"solar_fortress.py" or x.endswith(b"/solar_fortress.py") for x in args):
        return None
    ticks=int((proc/"stat").read_text().rsplit(")",1)[1].split()[19])
    start=float(d["epoch"])-float(d["mono"])+ticks/os.sysconf("SC_CLK_TCK")
    before=CONFIG.stat()
    if before.st_mtime>start:return None
    config=json.loads(CONFIG.read_text())
    after=CONFIG.stat()
    if (before.st_ino,before.st_mtime_ns,before.st_size)!=(after.st_ino,after.st_mtime_ns,after.st_size):return None
    return config

def decision_reason(snapshot):
    try:
        from storm_runtime import fresh_status
        d=fresh_status()
        if d and snapshot.get("controller_running") is True and snapshot.get("victron_connected") is True:
            reason=d["reason"]
            try:
                c=verified_policy(d)
                if c is not None:reason=normal_reason(d,snapshot,c)
            except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError):pass
            return {"available":True,"requested_mode":d["requested_mode"],"reason":reason,"raw_reason":d["reason"],"source":"controller_decision","sample_epoch":d["epoch"],"maintenance_phase":d["maintenance_phase"]}
    except Exception:pass
    try:
        for name,expected in (("controller.py","7b97d2f658ffe7d253d81b940bdfe6128ba7ec01dc730095b9d514e808fc52d9"),("solar_fortress.py","9cf99d0ca6683f061dc9aa0a15c2476389b08a9ecc798c7ec61767ffda7e9275")):
            if sha(ROOT/"src"/name)!=expected:return {"available":False}
        c=json.loads(CONFIG.read_text())
        # Existing controller logs hard-code 60 seconds. Use their historical
        # statement only for the reviewed original config and matching live timer.
        record=logged() if sha(CONFIG)=="9a813bde76e8afeabd7ae2320d5f44b4895f3b896d3c3b1c1693b0cd08317670" else None
        result=explain(snapshot,c,record)
        if not result:return {"available":False}
        mode,why,source=result
        return {"available":True,"requested_mode":mode,"reason":why,"source":source,"sample_epoch":time.time(),"maintenance_phase":snapshot.get("maintenance",{}).get("phase")}
    except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError):
        return {"available":False}


def self_test():
    c={"soc_thresholds":{"grid_charge":20,"grid_pass_through":30,"battery_return":35},
       "qualification_seconds":{"grid_charge":60,"stop_grid_charge":60}}
    d={"reason":"Grid pass-through continues","owner":"normal","maintenance_phase":"idle",
       "ac_available":True,"requested_mode":"pass_through","observed_mode":"pass_through","soc":33.7}
    snapshot={"mode":"PASS THROUGH"}
    assert normal_reason(d,snapshot,c)=="Waiting for battery SOC to recover to 35%."
    for key,value in (("owner","storm"),("maintenance_phase","hold"),("ac_available",False),
                      ("observed_mode","battery_first"),("soc",35),("soc",20)):
        assert normal_reason(dict(d,**{key:value}),snapshot,c)==d["reason"]
    assert normal_reason(d,{"mode":"INVERTING"},c)==d["reason"]
    q=dict(d,reason="Waiting for grid-charge qualification",soc=19.9)
    assert "60-second grid-charge qualification" in normal_reason(q,snapshot,c)
    g=dict(d,reason="Grid charging continues",requested_mode="grid_charging",observed_mode="grid_charging",soc=25)
    assert "30%" in normal_reason(g,{"mode":"GRID CHARGING"},c)
    assert normal_reason(dict(d,reason="Battery-first operation continues"),snapshot,c)=="Battery-first operation continues"
    print("PASS: verified SOC policy reasons, qualification, override and mismatch preservation")

if __name__=="__main__":
    import sys
    if sys.argv[1:]!=["--self-test"]:raise SystemExit("Use --self-test")
    self_test()
