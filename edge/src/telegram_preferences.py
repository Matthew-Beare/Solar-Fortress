"""Pi-side per-account Telegram preferences; no Internet access or bot tokens."""
import hashlib,hmac,json,math,re,secrets,time
from urllib.parse import urlsplit
import local_settings as s
import site_network

EVENTS={
 "mode":"Operating mode changes",
 "grid_down":"Utility grid unavailable",
 "grid_up":"Utility grid restored",
 "reserve":"Battery reserve warning",
 "controller":"Electrical controller failure",
 "telemetry":"Pi telemetry stale or disconnected",
 "influx_write":"Influx recording failure",
 "collector":"Collector failure",
 "influx":"InfluxDB failure",
 "prometheus":"Prometheus failure",
 "grafana":"Grafana failure",
 "studio":"Analytics API failure",
 "mission":"Mission Control failure",
 "disk":"VM102 disk warning",
 "host":"Solar Host metrics exporter failure",
 "ac_policy":"Grid acceptance policy changes",
 "ac_connected":"Grid connection changes",
 "charge":"Grid charging starts or stops",
 "maintenance":"Battery maintenance phase changes",
 "full":"New SmartShunt-confirmed full charge",
 "charge_stage":"MultiPlus charging-stage changes",
 "victron":"Victron communications failure",
 "alarm_overload":"MultiPlus overload indication",
 "alarm_lowbattery":"MultiPlus low-battery indication",
 "alarm_temperature":"MultiPlus temperature indication",
 "cpu":"VM102 sustained high CPU",
 "ram":"VM102 sustained high RAM",
 "proxmox":"Hypervisor management reachability",
 "plex":"Plex reachability",
 "ha":"Home Assistant reachability",
 "sonarr":"Sonarr reachability",
 "radarr":"Radarr reachability",
 "prowlarr":"Prowlarr reachability",
 "qbittorrent":"qBittorrent reachability",
 "recovery":"Recovery notifications for selected health alerts",
}
SOLAR_EVENTS=("mode","grid_down","grid_up","reserve","controller","telemetry","mission","ac_policy","ac_connected","charge","maintenance","full","charge_stage","victron","alarm_overload","alarm_lowbattery","alarm_temperature","recovery")
INFRA_EVENTS=tuple(k for k in EVENTS if k not in SOLAR_EVENTS)+("recovery",)
ROUTE="/api/telegram-sync"
NONCES={}
def status():
    v=s.read(s.ROOT/"telegram-status.json")
    return v if isinstance(v,dict) else {}
def key():
    record=s.read(s.ROOT/"telegram-sync.key")
    if not record or not re.fullmatch(r"[0-9a-f]{64}",record.get("key","")):
        raise RuntimeError("Telegram synchronization not provisioned")
    return bytes.fromhex(record["key"])
def mac(k,stamp,nonce,body):
    return hmac.new(k,("solar-telegram-v1\n"+str(stamp)+"\n"+nonce+"\n"+hashlib.sha256(body).hexdigest()).encode(),hashlib.sha256).hexdigest()
def reply(h,code,body,signature=None):
    h.send_response(code)
    h.send_header("Content-Type","application/json")
    h.send_header("Content-Length",str(len(body)))
    h.send_header("Cache-Control","no-store")
    if signature:h.send_header("X-Solar-Signature",signature)
    h.end_headers();h.wfile.write(body)
def checked_status(v):
    if not isinstance(v,dict):raise ValueError("Invalid status")
    bots=v.get("bots",{})
    if not isinstance(bots,dict) or len(bots)>8:raise ValueError("Invalid bots")
    clean={}
    for alias,username in bots.items():
        if not re.fullmatch(r"[a-z0-9_-]{1,24}",alias) or not isinstance(username,str) or not re.fullmatch(r"[A-Za-z0-9_]{5,32}",username):
            raise ValueError("Invalid bot metadata")
        clean[alias]=username
    links={}
    if not isinstance(v.get("links",{}),dict):raise ValueError("Invalid links")
    for ident,record in v.get("links",{}).items():
        if not re.fullmatch(r"[0-9a-f]{32}",ident) or not isinstance(record,dict) or len(links)>=32:raise ValueError("Invalid link status")
        if record.get("bot") not in clean:continue
        links[ident]={"bot":record["bot"],"linked":record.get("linked") is True,
            "test":record.get("test") if record.get("test") in ("sent","failed","pending") else "",
            "test_id":str(record.get("test_id",""))[:32],
            "delivery":record.get("delivery") if record.get("delivery") in ("sent","failed") else "",
            "delivery_at":float(record.get("delivery_at",0)),
            "error":record.get("error") if record.get("error") in ("chat already linked","link expired","bot unavailable","legacy unavailable") else ""}
    if any(not math.isfinite(r["delivery_at"]) for r in links.values()):raise ValueError("Invalid delivery time")
    history=[]
    for entry in v.get("history",[])[:60]:
        if not isinstance(entry,dict) or not re.fullmatch(r"[0-9a-f]{32}",entry.get("recipient","")) or entry.get("kind") not in ("delivery_sent","delivery_failed","delivery_cancelled"):raise ValueError("Invalid history")
        stamp=float(entry["at"])
        if not math.isfinite(stamp):raise ValueError("Invalid history time")
        history.append({"recipient":entry["recipient"],"kind":entry["kind"],"name":str(entry.get("name",""))[:100],"at":stamp})
    return {"bots":clean,"links":links,"history":history,"legacy_active":v.get("legacy_active") is True,"received":time.time()}
def snapshot(db):
    result=[]
    for name,r in (db or {}).get("accounts",{}).items():
        p=r.get("telegram")
        if r["enabled"] and p:
            result.append({"username":name,"admin":r["role"]=="admin",**p})
    return result
def sync(h,post):
    if not post or not site_network.sync_allowed(h):
        reply(h,403,b'{"error":"denied"}');return True
    try:
        stamp=int(h.headers.get("X-Solar-Time","0"))
        nonce=h.headers.get("X-Solar-Nonce","")
        signature=h.headers.get("X-Solar-Signature","")
        n=int(h.headers.get("Content-Length","0"))
        if abs(time.time()-stamp)>120 or not re.fullmatch(r"[0-9a-f]{32}",nonce) or not re.fullmatch(r"[0-9a-f]{64}",signature) or not 0<n<=65536 or h.headers.get("Transfer-Encoding"):
            raise ValueError("Invalid sync")
        h.connection.settimeout(5)
        body=h.rfile.read(n)
        k=key()
        if len(body)!=n or not hmac.compare_digest(mac(k,stamp,nonce,body),signature):raise ValueError("Bad signature")
        with s.LOCK,s.account_lock():
            now=time.monotonic()
            for x in list(NONCES):
                if NONCES[x]<now-240:del NONCES[x]
            if nonce in NONCES or len(NONCES)>=256:raise ValueError("Replay")
            NONCES[nonce]=now
            v=checked_status(json.loads(body))
            s.atomic(s.ROOT/"telegram-status.json",v)
            db=s.account_db(s.read(s.ACCOUNT))
            data=json.dumps({"subscriptions":snapshot(db)},separators=(",",":"),allow_nan=False).encode()
        reply(h,200,data,mac(k,stamp,nonce,data))
    except (ValueError,TypeError,KeyError,OSError,RuntimeError):
        reply(h,403,b'{"error":"sync rejected"}')
    return True
def default(admin=False):
    return {"id":secrets.token_hex(16),"bot":"shared","enabled":True,"events":list(EVENTS if admin else SOLAR_EVENTS),"challenge":"","expires":0,"test":"","claim":False}
def action(db,actor,q):
    target=q.get("username",actor)
    record=db["accounts"].get(target)
    if not record or not record["enabled"] or (target!=actor and not s.is_admin(db,actor)):
        raise ValueError("Action not permitted")
    p=dict(record.get("telegram") or default(record["role"]=="admin"))
    v=status()
    bots=v.get("bots",{}) or {"shared":"SolarFortressbot"}
    op=q["action"]
    if op=="telegram_save":
        bot=q.get("bot","shared")
        if bot not in bots:raise ValueError("Unknown Telegram bot")
        if bot!=p["bot"]:
            p=default(record["role"]=="admin");p["bot"]=bot
        p["enabled"]=q.get("telegram_enabled")=="1"
        p["events"]=[k for k in EVENTS if q.get("event_"+k)=="1"]
        msg="Telegram preferences saved."
    elif op=="telegram_preset":
        preset=q.get("preset")
        if preset not in ("solar","infra","all"):raise ValueError("Action not permitted")
        p["events"]=list(SOLAR_EVENTS if preset=="solar" else INFRA_EVENTS if preset=="infra" else EVENTS)
        msg="Notification preset saved."
    elif op=="telegram_link":
        if p["bot"] not in bots:raise ValueError("Unknown Telegram bot")
        p.update(id=secrets.token_hex(16),challenge=secrets.token_urlsafe(18),expires=time.time()+900,test="",claim=False)
        msg="Open the Telegram link and press Start. The link expires in 15 minutes."
    elif op=="telegram_existing":
        if target!=actor or not s.is_admin(db,actor) or not v.get("legacy_active") or p["bot"]!="shared":
            raise ValueError("Action not permitted")
        p.update(id=secrets.token_hex(16),challenge="",expires=time.time()+900,test="",claim=True)
        msg="Requested attachment of the existing Telegram chat. Refresh after the next alert cycle."
    elif op=="telegram_test":
        link=v.get("links",{}).get(p["id"],{})
        if not link.get("linked") or link.get("bot")!=p["bot"]:raise ValueError("Link Telegram first")
        if p["test"] and link.get("test_id")!=p["test"]:raise ValueError("Telegram test already pending")
        p["test"]=secrets.token_hex(16)
        msg="Test queued for the next alert cycle."
    elif op=="telegram_unlink":
        p.update(id=secrets.token_hex(16),challenge="",expires=0,test="",claim=False)
        msg="Telegram disconnected."
    else:raise ValueError("Action not permitted")
    record["telegram"]=p
    s.store_accounts(db,actor,op,target)
    return msg
def render(db,actor,csrf,focus=None):
    v=status()
    bots=v.get("bots",{}) or {"shared":"SolarFortressbot"}
    fresh=0<=time.time()-v.get("received",0)<=180
    out='<section><h2>Telegram notifications</h2><p>Choose the alerts each account receives. One shared bot can deliver to multiple private chats.</p><p><a href="/settings?tab=telegram">Refresh link and delivery status</a></p>'
    if not fresh:out+='<p>VM102 notification synchronization is unavailable or not yet verified.</p>'
    for name,r in sorted(db["accounts"].items()):
        if not r["enabled"] or (name!=actor and not s.is_admin(db,actor)):continue
        p=r.get("telegram") or {"id":"","bot":"shared","enabled":True,"events":list(EVENTS if r["role"]=="admin" else SOLAR_EVENTS),"challenge":"","expires":0,"test":"","claim":False}
        link=v.get("links",{}).get(p["id"],{})
        linked=link.get("linked") and link.get("bot")==p["bot"]
        target='<input type="hidden" name="username" value="'+s.esc(name)+'">'
        pending=bool(p['challenge'] and p['expires']>time.time() and not linked)
        out+='<details class="user"'+(' open' if focus==name or pending or (not s.is_admin(db,actor) and name==actor) else '')+'><summary>'+s.esc(name)+' · '+("Linked" if linked else "Not linked")+(" · notifications paused" if not p["enabled"] else "")+'</summary>'
        if linked and not fresh:out+='<p class="muted">Last reported link status; VM102 synchronization is stale.</p>'
        if link.get("error"):out+='<p>'+s.esc(link["error"])+'</p>'
        options='<label>Telegram bot<select name="bot">'
        for alias,user in bots.items():
            options+='<option value="'+s.esc(alias)+'"'+(" selected" if alias==p["bot"] else "")+'>@'+s.esc(user)+(" (shared)" if alias=="shared" else "")+'</option>'
        options+='</select></label>'
        fields=target+options+s.toggle("telegram_enabled","Receive Telegram notifications",p["enabled"])
        fields+='<details class="alert-group"><summary>Solar operation and emergency alerts</summary>'+''.join(s.toggle("event_"+k,EVENTS[k],k in p["events"]) for k in SOLAR_EVENTS if k!="recovery")+'</details>'
        fields+='<details class="alert-group"><summary>Installation infrastructure alerts</summary>'+''.join(s.toggle("event_"+k,EVENTS[k],k in p["events"]) for k in INFRA_EVENTS if k!="recovery")+'</details>'
        fields+=s.toggle("event_recovery",EVENTS["recovery"],"recovery" in p["events"])
        out+=s.form(csrf,"telegram_preset",target+'<label>Notification preset<select name="preset"><option value="solar">Solar only</option><option value="infra">Infrastructure only</option><option value="all">All alerts</option></select></label>',"Apply preset")
        out+=s.form(csrf,"telegram_save",fields,"Save notification preferences")
        if p["challenge"] and p["expires"]>time.time() and not linked and p["bot"] in bots:
            href="https://t.me/"+bots[p["bot"]]+"?start=sf_"+p["challenge"]
            out+='<p><a href="'+s.esc(href)+'" target="_blank" rel="noopener noreferrer">Open Telegram and press Start</a></p>'
        if not linked:
            out+=s.form(csrf,"telegram_link",target,"Link Telegram")
            if name==actor and s.is_admin(db,actor) and v.get("legacy_active") and p["bot"]=="shared":
                out+=s.form(csrf,"telegram_existing",target,"Use existing Telegram destination")
        else:
            if link.get("test"):out+='<p>Last test: '+s.esc(link["test"])+'</p>'
            if link.get("delivery"):out+='<p>Last delivery: '+s.esc(link["delivery"])+'</p>'
            rows=[e for e in v.get("history",[]) if e["recipient"]==p["id"]][-8:]
            if rows:
                out+='<details><summary>Recent delivery history</summary>'
                for e in reversed(rows):
                    stamp=time.strftime("%Y-%m-%d %H:%M UTC",time.gmtime(e["at"]))
                    out+='<p>'+s.esc(stamp+" · "+e["name"]+" · "+e["kind"].replace("delivery_",""))+'</p>'
                out+='</details>'
            out+=s.form(csrf,"telegram_test",target,"Send test notification")
            out+=s.form(csrf,"telegram_unlink",target,"Disconnect Telegram")
        out+='</details>'
    return out+'</section>'
