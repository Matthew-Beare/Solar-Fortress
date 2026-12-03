"""Pure storm policy; hardware writes remain in solar_fortress.py."""
import math
from storm_commands import number
def choose(now,soc,full_age,ac,baseline,emergency_soc,manual,plan,prior,recharge_soc=99):
    """Return mode, reason, next automatic state, next manual record, owner."""
    if not number(soc) or not 0<=soc<=100 or not number(now) or type(ac) is not bool:
        raise ValueError("Invalid electrical telemetry")
    # Critical reserve and original maintenance safety are never bypassed.
    safety=soc<=emergency_soc or not ac
    valid_age=number(full_age) and 0<=full_age
    if manual is not None:
        r=dict(manual);mode=r["mode"]
        if safety and mode not in ("full_charge","storm_charging"):return baseline,"Original local safety policy",prior,r,"safety"
        if mode=="normal":return baseline,"Manual unlatch; normal SOC/maintenance policy",prior,r,"manual"
        if mode=="storm_pass_through":return "pass_through","Manual storm pass-through",prior,r,"manual"
        if mode in ("full_charge","storm_charging"):
            if not valid_age and safety:return baseline,"Original local safety policy",prior,r,"safety"
            if not valid_age:return "pass_through","SmartShunt full history unavailable; charging withheld",prior,r,"manual"
            if mode in ("full_charge","storm_charging") and r["confirmed_full_at"] is None and soc>=100 and full_age<=3600:
                event=now-full_age
                if event>r["requested_at"]+1:
                    r["confirmed_full_at"]=event
                    if mode=="full_charge":r["expires_at"]=event+r["hold_hours"]*3600
            if safety:return baseline,"Original local safety policy",prior,r,"safety"
            if r["confirmed_full_at"] is not None:
                if now>=r["expires_at"]:return baseline,"Manual full-charge hold expired",prior,r,"normal"
                if soc<recharge_soc and r.get("recharge_started_at") is None:r["recharge_started_at"]=now
                if r.get("recharge_started_at") is not None:
                    if soc>=100 and full_age<=3600 and now-full_age>r["recharge_started_at"]+1:r["recharge_started_at"]=None
                    else:return "grid_charging","Manual reserve hold: restoring full charge",prior,r,"manual"
                return "pass_through","Manual full confirmed; preserve battery during hold",prior,r,"manual"
            return "grid_charging","Manual full charge requested" if mode=="full_charge" else "Manual storm charging",prior,r,"manual"
    if safety:return baseline,"Original local safety policy",prior,None,"safety"
    if not plan or plan["mode"]=="normal" and (plan.get("charge_start") is None or now<plan["charge_start"]):
        return baseline,"Normal SOC/maintenance policy",None,None,"normal"
    if not plan.get("incident") or not plan.get("recovery_until") or now>=plan["recovery_until"]:
        return baseline,"No active storm incident",None,None,"normal"
    incident=plan["incident"]
    state=dict(prior) if prior and prior.get("incident")==incident else {"incident":incident,"started":now,"full":False,"new_event_required":soc<100}
    # Below 99% during reserve hold: re-arm charging. This avoids cycling
    # on tiny shunt rounding changes while still restoring energy after an outage.
    if state["full"] and soc<recharge_soc:
        state.update(full=False,started=now,new_event_required=True)
    if not valid_age:return "pass_through","Storm reserve: SmartShunt full history unavailable",state,None,"storm"
    if not state["full"] and soc>=100 and full_age<=3600:
        event=now-full_age
        if not state["new_event_required"] or event>state["started"]+1:
            state["full"]=True
    if state["full"]:
        return "pass_through","Storm reserve: SmartShunt full confirmed; grid supplies loads",state,None,"storm"
    return "grid_charging","Storm preparation: charge until SmartShunt confirms full",state,None,"storm"
