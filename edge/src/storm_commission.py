#!/usr/bin/env python3
"""On-site commissioning; the controller remains the only inverter writer."""
import fcntl,hashlib,json,os,sys,time,urllib.request
from pathlib import Path
import local_settings as s
import site_network
import storm_runtime as r
import storm_operator as operator
RECEIPT="storm-commissioning-tests.json"
def fingerprint():return r.fingerprint()
def path(n):return s.ROOT/n
def receipt():
    v=s.read(path(RECEIPT))
    if not v or v.get("fingerprint")!=fingerprint():return {"fingerprint":fingerprint(),"transitions":[],"offline_boots":[]}
    return v
def heartbeat():
    h=r.fresh_status()
    if not h or h.get("commissioned"):raise RuntimeError("Expected fresh uncommissioned controller heartbeat")
    return h
def status():
    req=urllib.request.Request("http://127.0.0.1:8080/api/status",headers={"Host":site_network.operator_host()})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=5) as f:d=json.loads(f.read(1048576))
    if d.get("controller_running") is not True or d.get("victron_connected") is not True:raise RuntimeError("Controller or Victron unavailable")
    return d
def check_test_ready():
    h=heartbeat()
    if not h["ac_available"] or not 40<=h["soc"]<=95 or h["maintenance_phase"]!="idle" or h["full_age"] is None:raise RuntimeError("Test requires available grid, SOC 40–95%, idle maintenance and valid SmartShunt history")
    d=status()
    leds=d.get("vebus_leds",{})
    if any(leds.get(k)!=0 for k in ("Overload","LowBattery","Temperature")):raise RuntimeError("MultiPlus alarm present or unknown")
    return h
def observed(mode):
    h=check_test_ready();d=status()
    return h["owner"]=="test" and h["requested_mode"]==h["observed_mode"]==mode and d.get("mode")==mode.replace("_"," ").upper() and d.get("ac_connected") is (mode!="battery_first")
def confirm(prompt,word):
    if input(prompt+" Type "+word+": ").strip()!=word:raise RuntimeError("Cancelled")
def tests():
    if r.gate():raise RuntimeError("Disable commissioned operation before hardware tests")
    check_test_ready()
    confirm("On site, verify battery/BMS, charger limits, wiring and loads are safe for supervised mode transitions.","ON SITE")
    data=receipt();data["transitions"]=[];data["offline_boots"]=[];s.atomic(path(RECEIPT),data)
    previous=None;permit=None
    try:
        for mode in ("pass_through","grid_charging","pass_through","battery_first"):
            check_test_ready()
            confirm("Ready to test "+mode.replace("_"," ")+"?","TEST")
            if previous is not None and (time.monotonic()>=permit["deadline_mono"] or not observed(previous)):
                raise RuntimeError("Previous test state expired or changed; restart supervised sequence")
            permit={"boot":r.boot(),"mode":mode,"expires_at":time.time()+150,"deadline_mono":time.monotonic()+150}
            s.atomic(path("storm-test.json"),permit)
            deadline=time.monotonic()+100
            count=0
            while time.monotonic()<deadline:
                try:count=count+1 if observed(mode) else 0
                except (RuntimeError,OSError,ValueError):count=0
                if count>=3:break
                time.sleep(2)
            else:raise RuntimeError("Mode/AC readback did not stabilize")
            print("PASS: controller policy and AC connection readback:",mode,flush=True)
            confirm("Physically verify load supply, inverter indication, battery current and no alarms.","VERIFIED")
            if time.monotonic()>=permit["deadline_mono"] or not observed(mode):raise RuntimeError("Test permit expired or readback changed")
            data["transitions"].append({"mode":mode,"at":time.time(),"boot":r.boot()})
            s.atomic(path(RECEIPT),data);previous=mode
    finally:
        if permit is not None and s.read(path("storm-test.json"))==permit:path("storm-test.json").unlink(missing_ok=True)
    print("PASS: supervised hardware transitions; automatic storm operation remains disabled.")
def offline():
    if r.gate():raise RuntimeError("Keep automatic storm operation disabled during failure checks")
    h=heartbeat()
    if operator.current() is not None or h["owner"] not in ("normal","safety"):raise RuntimeError("A valid plan remains or local fallback not confirmed")
    status()
    confirm("VM102 plan renewal is stopped/unavailable, and the local normal policy is operating.","VERIFIED")
    data=receipt()
    data["offline_boots"]=[x for x in data["offline_boots"] if x["boot"]!=r.boot()]+[{"boot":r.boot(),"at":time.time()}]
    s.atomic(path(RECEIPT),data)
    print("PASS: no valid server lease; local controller healthy. Recorded boot:",r.boot())
def enable():
    h=heartbeat();data=receipt();now=time.time()
    if [x["mode"] for x in data["transitions"]]!=["pass_through","grid_charging","pass_through","battery_first"]:raise RuntimeError("Complete hardware transitions first")
    if len({x["boot"] for x in data["offline_boots"] if 0<=now-x["at"]<=7*86400})<2:raise RuntimeError("Complete offline fallback before and after actual Pi reboot")
    if any(not 0<=now-x["at"]<=7*86400 for x in data["transitions"]):raise RuntimeError("Hardware transition receipts expired")
    p=operator.current()
    if not p or p["mode"]!="normal" or p.get("charge_start") is not None:raise RuntimeError("Require restored signed normal-weather plan before enabling")
    if h["maintenance_phase"]!="idle" or not h["ac_available"]:raise RuntimeError("Require healthy grid and idle maintenance")
    status()
    confirm("Verify safe grid loss/restoration under supervision, original electrical protections, and all physical checks. Enabling automatic storm and Commander electrical commands.","ENABLE STORM")
    path("storm-test.json").unlink(missing_ok=True)
    path("storm-auto-state.json").unlink(missing_ok=True)
    # Any pre-commission shadow manual command is rejected by its older timestamp.
    s.atomic(path("storm-commissioned.json"),{"version":r.VERSION,"commissioned_at":time.time(),"fingerprint":fingerprint(),"tests":data})
    print("PASS: storm electrical actuation commissioned. Verify fresh controller status.")
def main():
    if os.geteuid()!=0:raise RuntimeError("Root required")
    if len(sys.argv)!=2 or sys.argv[1] not in ("status","test","verify-offline","enable","disable"):raise SystemExit("Usage: storm_commission.py status|test|verify-offline|enable|disable")
    s.safe_dir();action=sys.argv[1]
    if action=="status":
        print(json.dumps({"gate":bool(r.gate()),"controller":r.fresh_status(),"receipt":receipt()},indent=2));return
    if not sys.stdin.isatty():raise RuntimeError("Interactive on-site operator required")
    fd=os.open(path("storm-commissioning.lock"),os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if action=="test":tests()
        elif action=="verify-offline":offline()
        elif action=="enable":enable()
        else:
            path("storm-commissioned.json").unlink(missing_ok=True);path("storm-test.json").unlink(missing_ok=True)
            print("Storm actuation disabled. Original local controller remains authoritative.")
    finally:os.close(fd)
if __name__=="__main__":main()
