"""Pure manual override semantics. No actuator or filesystem access."""
import math
MODES=("full_charge","storm_charging","storm_pass_through","normal","automatic")
def number(x):return type(x) in (int,float) and math.isfinite(x)
def request(mode,now,hold_hours,failsafe_hours):
    if mode not in MODES or not number(now) or now<=0 or not number(hold_hours) or not 1<=hold_hours<=168 or not number(failsafe_hours) or not 1<=failsafe_hours<=720:raise ValueError("Invalid override")
    return {"mode":mode,"requested_at":now,"expires_at":now+failsafe_hours*3600,"hold_hours":hold_hours,"confirmed_full_at":None}
def evaluate(record,now,soc,full_age,ac,normal,emergency_soc=20):
    """Candidate local policy, to be called only by the reconciled single controller."""
    if not number(now) or not number(soc) or not 0<=soc<=100 or type(ac) is not bool:raise ValueError("Invalid telemetry")
    if record is None or not record["requested_at"]<=now<record["expires_at"]:return None,None
    r=dict(record);mode=r["mode"]
    if mode=="automatic":return None,None
    if mode=="full_charge" and r["confirmed_full_at"] is None and number(full_age) and 0<=full_age<=3600 and soc>=100:
        event=now-full_age
        if event>r["requested_at"]+1:
            r["confirmed_full_at"]=event;r["expires_at"]=event+r["hold_hours"]*3600
            if now>=r["expires_at"]:return None,None
    if not ac or soc<=emergency_soc:return r,normal
    if mode=="normal":return r,normal
    if mode=="storm_pass_through" or mode=="full_charge" and r["confirmed_full_at"] is not None:return r,"pass_through"
    return r,"grid_charging"
