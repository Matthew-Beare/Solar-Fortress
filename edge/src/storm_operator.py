"""Local live storm settings and signed shadow plans. No electrical writes."""
import hmac,json,re,time
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
import local_settings as s
import site_network
import storm_protocol as p
import storm_commands as commands
import storm_runtime as runtime
NONCES={}
def path(name):return s.ROOT/name
def boot():return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
def settings():
    record=s.read(path("storm-settings.json"))
    return p.migrate(record["values"] if record else p.defaults())
def save(q,actor):
    if q.get("confirm")!="SAVE":raise ValueError("Type SAVE to confirm storm settings")
    cfg=p.validate({"enabled":q.get("storm_enabled")=="1","zip_code":q["zip_code"].strip(),**{k:float(q[k]) for k in p.FIELDS}})
    s.atomic(path("storm-settings.json"),{"values":cfg,"actor":actor,"saved_at":time.time()})
    return "Storm settings saved. VM102 applies the revision on its next synchronization."
def current():
    return p.usable(s.read(path("storm-plan.json")),settings(),time.time(),time.monotonic(),boot())
def render(csrf,admin):
    cfg=settings();sync=s.read(path("storm-sync-state.json")) or {};plan=current()
    applied=sync.get("applied_revision")==p.revision(cfg) and 0<=time.time()-sync.get("received",0)<150
    out='<section><h2>Storm Mode</h2><p>Forecast configuration: '+('Applied on VM102' if applied else 'Awaiting VM102 confirmation')+'</p>'
    out+='<p>Plan delivery: '+(s.esc(plan["mode"].replace("_"," ")) if plan else 'No valid plan')+' · '+('Electrical actuation commissioned' if runtime.gate() else 'Electrical actuation not commissioned')+'</p>'
    actual=runtime.fresh_status()
    if actual:out+='<p>Local controller: '+s.esc(actual["storm_reason"])+'</p>'
    summary=sync.get("summary",{})
    location=summary.get("forecast_location","")
    if applied and location:out+='<p>Forecast location: '+s.esc(location)+'</p>'
    if summary.get("location_error"):out+='<p class="notice">'+s.esc(summary["location_error"])+'</p>'
    lead=summary.get("estimated_hours")
    out+='<p>Charge time: '+(s.esc(str(round(lead,2))+" hours · "+str(summary.get("estimate_source",""))) if p.number(lead) else 'Current SOC estimate unavailable')+'</p>'
    if p.number(summary.get("conservative_hours")):out+='<p>Preparation lead: '+s.esc(round(summary["conservative_hours"]+cfg["buffer_hours"],2))+' hours including buffer</p>'
    out+='<p>Confirmed grid-to-full cycles: '+s.esc(summary.get("cycles",0))+'</p>'
    if admin:
        fields=s.toggle("storm_enabled","Enable automatic storm planning",cfg["enabled"])
        fields+='<div class="fields">'+s.input_field("zip_code","Forecast ZIP code","text",cfg["zip_code"]).replace('type="text"','type="text" inputmode="numeric" pattern="[0-9]{5}" maxlength="5" autocomplete="postal-code"')
        for k,(label,_,lo,hi) in p.FIELDS.items():
            fields+=s.input_field(k,label,"number",cfg[k]).replace('type="number"','type="number" step="any" min="'+str(lo)+'" max="'+str(hi)+'"')
        fields+='</div>'
        out+=s.form(csrf,"storm_save",fields+s.input_field("confirm","Type SAVE to apply storm settings"),"Apply storm settings")
    else:
        out+='<dl><dt>Forecast ZIP code</dt><dd>'+s.esc(cfg['zip_code'])+'</dd>'+''.join('<dt>'+s.esc(v[0])+'</dt><dd>'+s.esc(cfg[k])+'</dd>' for k,v in p.FIELDS.items())+'</dl>'
    return out+'</section>'
def reply(h,status,data,signature=None):
    h.send_response(status);h.send_header("Content-Type","application/json");h.send_header("Content-Length",str(len(data)));h.send_header("Cache-Control","no-store")
    if signature:h.send_header("X-Solar-Signature",signature)
    h.end_headers();h.wfile.write(data)
def sync(h,post):
    if not post or not site_network.sync_allowed(h):
        reply(h,403,b'{}');return True
    try:
        stamp=int(h.headers.get("X-Solar-Time","0"));nonce=h.headers.get("X-Solar-Nonce","");sig=h.headers.get("X-Solar-Signature","")
        n=int(h.headers.get("Content-Length","0"))
        if abs(time.time()-stamp)>60 or not re.fullmatch(r"[0-9a-f]{32}",nonce) or not re.fullmatch(r"[0-9a-f]{64}",sig) or not 0<n<=16384 or h.headers.get("Transfer-Encoding"):raise ValueError("Invalid exchange")
        h.connection.settimeout(5);body=h.rfile.read(n);k=p.key(path("telegram-sync.key"))
        if len(body)!=n or not hmac.compare_digest(p.mac(k,"request",stamp,nonce,body),sig):raise ValueError("Bad signature")
        data=json.loads(body)
        with s.LOCK,s.account_lock():
            s.safe_dir();now=time.time();mono=time.monotonic()
            for x in list(NONCES):
                if mono-NONCES[x]>120:del NONCES[x]
            if nonce in NONCES or len(NONCES)>=256:raise ValueError("Replay")
            NONCES[nonce]=mono;cfg=settings();plan=data.get("plan")
            if plan is not None:
                try:
                    p.validate_plan(plan,cfg,now)
                    old=s.read(path("storm-plan.json"))
                    if old and old["plan"]["generated_at"]>plan["generated_at"]:raise ValueError("Old plan")
                    if not old or old["plan"]!=plan or old["boot"]!=boot():
                        s.atomic(path("storm-plan.json"),{"plan":plan,"boot":boot(),"received_mono":mono,"deadline_mono":mono+max(0,plan["expires_at"]-now)})
                except ValueError:pass
            summary=data.get("summary",{})
            if not isinstance(summary,dict):raise ValueError("Invalid summary")
            clean={"estimated_hours":summary.get("estimated_hours") if p.number(summary.get("estimated_hours")) else None,"estimate_source":str(summary.get("estimate_source",""))[:80],"cycles":max(0,min(100000,int(summary.get("cycles",0))))}
            clean["conservative_hours"]=summary.get("conservative_hours") if p.number(summary.get("conservative_hours")) else None
            clean["forecast_location"]=str(summary.get("forecast_location",""))[:120]
            clean["location_error"]=str(summary.get("location_error",""))[:150]
            rev=data.get("applied_revision")
            s.atomic(path("storm-sync-state.json"),{"received":now,"applied_revision":rev if rev==p.revision(cfg) else None,"summary":clean})
            response=p.encode({"config":cfg,"revision":p.revision(cfg),"accepted_plan":current(),"actuation_enabled":bool(runtime.gate())})
        reply(h,200,response,p.mac(k,"response",stamp,nonce,response))
    except (ValueError,TypeError,KeyError,OSError,RuntimeError,OverflowError):
        reply(h,403,b'{}')
    return True

def manual(q):
    mode=q.get("mode")
    if q.get("confirm")!="CONFIRM":raise ValueError("Type CONFIRM to replace or cancel override")
    cfg=settings()
    if mode=="automatic":
        s.atomic(path("storm-manual.json"),{"mode":"automatic","requested_at":time.time(),"expires_at":time.time()+1,"hold_hours":cfg["manual_hold_hours"],"confirmed_full_at":None})
        return "Local override cancelled; automatic planning restored."
    hold=float(q.get("hold_hours",cfg["manual_hold_hours"]))
    try:duration=float(q.get("duration_hours",""))
    except (ValueError,TypeError):raise ValueError("Enter an explicit override expiration in hours") from None
    if not p.number(duration) or not 1<=duration<=720:raise ValueError("Enter an explicit override expiration in hours")
    record=commands.request(mode,time.time(),hold,duration)
    record.update(boot=boot(),deadline_mono=time.monotonic()+duration*3600)
    s.atomic(path("storm-manual.json"),record)
    return "Local override requested." if runtime.gate() else "Shadow override recorded. Electrical actuation is not commissioned."
def commander(csrf):
    cfg=settings();r=s.read(path("storm-manual.json"))
    active=r and r["mode"]!="automatic" and time.time()<r["expires_at"]
    out='<section><h2>Commander controls</h2><p class="notice">'+('Local electrical controls commissioned.' if runtime.gate() else 'Commissioning only. Requests are recorded locally but cannot yet change the inverter.')+'</p>'
    if active:out+='<p>Recorded request: '+s.esc(r["mode"].replace("_"," "))+' · Expires '+s.esc(datetime.fromtimestamp(r['expires_at'],ZoneInfo('America/New_York')).strftime('%b %d, %Y %I:%M %p %Z'))+' · '+s.esc(round((r["expires_at"]-time.time())/3600,2))+' hours remaining</p>'
    else:out+='<p>No local override.</p>'
    options='<label>Request<select name="mode"><option value="full_charge">Request full charge</option><option value="storm_charging">Storm charging</option><option value="storm_pass_through">Storm pass-through</option><option value="normal">Unlatch / normal operation</option></select></label>'
    fields=options+s.input_field("hold_hours","Hold after a NEW confirmed full charge (hours)","number",cfg["manual_hold_hours"])+s.input_field("duration_hours","Required expiration from now (hours; full charge = failsafe)","number","").replace('type="number"','type="number" min="1" max="720" step="any" placeholder="Suggested: '+s.esc(cfg["manual_failsafe_hours"])+' hours"')+s.input_field("confirm","Type CONFIRM")
    out+=s.form(csrf,"storm_manual",fields,"Confirm local request")
    out+=s.form(csrf,"storm_manual",'<input type="hidden" name="mode" value="automatic">'+s.input_field("confirm","Type CONFIRM to cancel"),"Cancel override / automatic")
    return out+'</section>'
