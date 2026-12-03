"""Local superuser enrollment and reviewed configuration drafts. No actuator writes."""
import hashlib, hmac, html, json, math, os, re, secrets, stat, tempfile, threading, time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import site_network
ROOT=Path("/data/solar-fortress/state/operator")
ACCOUNT=ROOT/"superuser.json"
DRAFT=ROOT/"settings-draft.json"
SETUP=ROOT/"enrollment-code.json"
ORIGIN=site_network.operator_origin()
LOCK=threading.RLock()
SESSIONS={}
ATTEMPTS=[]
ITERATIONS=600000
# Bounds are conservative staging limits, not a certification of electrical safety.
FIELDS={
 "emergency_soc":("Emergency grid charge SOC (%)",20,20,40),
 "pass_through_soc":("Grid pass-through SOC (%)",30,21,90),
 "return_soc":("Battery return SOC (%)",35,22,100),
 "pass_through_seconds":("Pass-through qualification (seconds)",60,1,3600),
 "grid_charge_seconds":("Emergency charge qualification (seconds)",60,1,60),
 "stop_charge_seconds":("Stop-charge qualification (seconds)",60,1,3600),
 "maintenance_start_days":("Maintenance request interval (days)",10,1,30),
 "maintenance_grid_days":("Maintenance grid-charge interval (days)",14,2,45),
 "maintenance_hold_hours":("Maintenance hold (hours)",1,0.1,12),
 "maintenance_poll_seconds":("Maintenance sampling (seconds)",5,1,10),
 "manual_hold_hours":("Manual full-charge hold default (hours)",12,1,168),
 "manual_failsafe_hours":("Manual override failsafe (hours)",168,1,720),
 "anti_flap_first_soc":("First elevated return target (%)",40,22,100),
 "anti_flap_max_soc":("Maximum elevated return target (%)",50,22,100),
 "anti_flap_relapse_minutes":("Relapse window (minutes)",60,1,1440),
 "anti_flap_qualification_minutes":("Elevated return qualification (minutes)",30,1,120),
 "anti_flap_reset_hours":("Stable operation reset (hours)",24,1,168),
 "forecast_poll_minutes":("Forecast refresh (minutes)",15,5,120),
 "forecast_window_hours":("Forecast window (hours)",48,1,168),
 "storm_snow_inches":("Snow threshold (inches)",6,0.1,48),
 "storm_snow_window_hours":("Snow accumulation window (hours)",12,1,72),
 "storm_ice_inches":("Ice threshold (inches)",0.25,0.01,3),
 "storm_wind_mph":("Wind threshold (mph)",80,20,150),
 "storm_buffer_hours":("Charging lead buffer (hours)",4,0,48),
 "storm_recovery_hours":("Storm recovery (hours)",12,0,72),
 "storm_plan_minutes":("Storm plan lifetime (minutes)",30,5,60),
 "learning_min_samples":("Minimum learned charge cycles",5,1,100),
 "learning_history_days":("Charging learning lookback (days)",30,7,365),
 "telemetry_stale_seconds":("Stale telemetry warning (seconds)",60,5,600),
 "alert_soc":("Notification reserve SOC (%)",20,0,100),
 "alert_disk_percent":("Disk warning (%)",85,50,95),
}
def defaults():return {k:v[1] for k,v in FIELDS.items()}
def validate(v):
    if set(v)!=set(FIELDS):raise ValueError("All settings are required")
    out={}
    for k,(_,_,lo,hi) in FIELDS.items():
        x=v[k]
        if type(x) not in (int,float) or not math.isfinite(x) or not lo<=x<=hi:
            raise ValueError("Invalid value: "+k)
        out[k]=x
    if not out["emergency_soc"]<out["pass_through_soc"]<out["return_soc"]<=out["anti_flap_first_soc"]<=out["anti_flap_max_soc"]:raise ValueError("SOC thresholds must be ordered")
    if not out["maintenance_start_days"]<out["maintenance_grid_days"]:raise ValueError("Maintenance grid interval must be longer")
    if out["manual_hold_hours"]>out["manual_failsafe_hours"]:raise ValueError("Default hold exceeds failsafe duration")
    return out
def safe_dir():
    ROOT.mkdir(mode=0o700,exist_ok=True)
    st=ROOT.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.geteuid() or stat.S_IMODE(st.st_mode)!=0o700:raise RuntimeError("Unsafe operator state")
def read(path):
    if not path.exists():
        if path.is_symlink():raise RuntimeError("Unsafe symlink")
        return None
    st=path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid() or stat.S_IMODE(st.st_mode)!=0o600:raise RuntimeError("Unsafe operator file")
    with path.open("rb") as f:
        raw=f.read(131073)
    if len(raw)>131072:raise RuntimeError("Operator file too large")
    return json.loads(raw)
def atomic(path,data):
    fd,tmp=tempfile.mkstemp(prefix=".operator-",dir=ROOT)
    try:
        with os.fdopen(fd,"w") as f:
            os.fchmod(f.fileno(),0o600);json.dump(data,f,allow_nan=False);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
        fd=os.open(ROOT,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def password_hash(password,salt):
    return hashlib.pbkdf2_hmac("sha256",password.encode("utf-8"),bytes.fromhex(salt),ITERATIONS).hex()
def enroll(username,p1,p2):
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}",username):raise ValueError("Choose a username of 1–64 letters, digits, dots, underscores or hyphens")
    if not 8<=len(p1)<=256:raise ValueError("Password must contain 8–256 characters")
    if p1!=p2:raise ValueError("Passwords do not match")
    if read(ACCOUNT) is not None:raise ValueError("Enrollment closed")
    salt=secrets.token_hex(32)
    atomic(ACCOUNT,{"username":username,"salt":salt,"hash":password_hash(p1,salt),"iterations":ITERATIONS,"created_at":time.time()})
def authenticated(account,username,password):
    if not account or not 8<=len(password)<=256:return False
    digest=password_hash(password,account["salt"])
    return hmac.compare_digest(account["hash"],digest) and hmac.compare_digest(account["username"].encode(),username.encode())

# Version 3 introduces real server-side viewer and administrator permissions.
# Legacy v1/v2 records were administrators by design; preserve their credentials.
SESSION_SECONDS=12*3600
MAX_ACCOUNTS=32
def account_db(raw):
    if raw is None:return None
    if "accounts" not in raw:
        raw={"version":2,"accounts":{raw["username"]:raw}}
    if raw.get("version") not in (2,3) or not isinstance(raw.get("accounts"),dict) or not raw["accounts"]:
        raise RuntimeError("Invalid account database")
    records={}
    for name,record in raw["accounts"].items():
        if name!=record.get("username") or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}",name):
            raise RuntimeError("Invalid account record")
        role=record.get("role","admin" if raw["version"]==2 else None)
        enabled=record.get("enabled",True if raw["version"]==2 else None)
        if role not in ("admin","viewer") or type(enabled) is not bool:
            raise RuntimeError("Invalid account permissions")
        records[name]={k:v for k,v in record.items() if k!="recovery"}
        records[name].update(role=role,enabled=enabled)
    db={"version":3,"accounts":records,"audit":raw.get("audit",[])}
    if not any(r["enabled"] and r["role"]=="admin" for r in records.values()):
        raise RuntimeError("No active administrator")
    return db
def new_record(username,p1,p2,role="viewer",enabled=True):
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}",username):raise ValueError("Invalid username")
    if not 8<=len(p1)<=256:raise ValueError("Password must contain 8–256 characters")
    if p1!=p2:raise ValueError("Passwords do not match")
    if role not in ("admin","viewer") or type(enabled) is not bool:raise ValueError("Invalid permissions")
    salt=secrets.token_hex(32)
    return {"username":username,"salt":salt,"hash":password_hash(p1,salt),"iterations":ITERATIONS,"created_at":time.time(),"role":role,"enabled":enabled}
def credential_epoch(record):
    return hashlib.sha256((record["username"]+":"+record["salt"]+":"+record["hash"]+":"+record["role"]+":"+str(record["enabled"])+":"+record.get("revision","")).encode()).hexdigest()
def is_admin(db,user):
    record=db["accounts"].get(user) if db else None
    return bool(record and record["enabled"] and record["role"]=="admin")
def store_accounts(db,actor,action,target):
    if not any(r["enabled"] and r["role"]=="admin" for r in db["accounts"].values()):
        raise ValueError("Cannot remove the last active administrator")
    db["audit"]=(db.get("audit",[])+[{"at":time.time(),"actor":actor,"action":action,"target":target}])[-100:]
    atomic(ACCOUNT,db)
def require_password(db,user,password):
    record=db["accounts"].get(user)
    if not record or not record["enabled"] or not authenticated(record,user,password):
        raise ValueError("Invalid current password")
def change_credentials(db,user,username,p1,p2,actor=None):
    if username!=user and username in db["accounts"]:raise ValueError("Username already exists")
    old=db["accounts"][user]
    record=new_record(username,p1,p2,old["role"],old["enabled"])
    record["created_at"]=old.get("created_at",record["created_at"])
    if "telegram" in old:record["telegram"]=old["telegram"]
    del db["accounts"][user]
    db["accounts"][username]=record
    store_accounts(db,actor or user,"credentials_changed",username)
def create_user(db,actor,username,p1,p2,role):
    if not is_admin(db,actor):raise ValueError("Action not permitted")
    if username in db["accounts"]:raise ValueError("Username already exists")
    if len(db["accounts"])>=MAX_ACCOUNTS:raise ValueError("User limit reached")
    db["accounts"][username]=new_record(username,p1,p2,role)
    store_accounts(db,actor,"user_created",username)
def set_permissions(db,actor,target,role,enabled):
    if not is_admin(db,actor):raise ValueError("Action not permitted")
    if target not in db["accounts"]:raise ValueError("Unknown user")
    if role not in ("admin","viewer") or type(enabled) is not bool:raise ValueError("Invalid permissions")
    if target==actor and (role!="admin" or not enabled):raise ValueError("Cannot disable or demote your own administrator account")
    db["accounts"][target].update(role=role,enabled=enabled,revision=secrets.token_hex(16))
    store_accounts(db,actor,"permissions_changed",target)
def reset_user(db,actor,target,p1,p2):
    if not is_admin(db,actor):raise ValueError("Action not permitted")
    if target not in db["accounts"]:raise ValueError("Unknown user")
    change_credentials(db,target,target,p1,p2,actor)
def delete_user(db,actor,target):
    if not is_admin(db,actor):raise ValueError("Action not permitted")
    if target==actor:raise ValueError("Cannot delete your own account")
    if target not in db["accounts"]:raise ValueError("Unknown user")
    del db["accounts"][target]
    store_accounts(db,actor,"user_deleted",target)
def account_lock():
    # Serialize HTTP and root-console recovery operations across processes.
    import fcntl
    from contextlib import contextmanager
    @contextmanager
    def locked():
        safe_dir()
        fd=os.open(ROOT/"accounts.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:
            st=os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid() or stat.S_IMODE(st.st_mode)!=0o600:raise RuntimeError("Unsafe account lock")
            fcntl.flock(fd,fcntl.LOCK_EX)
            yield
        finally:os.close(fd)
    return locked()
def root_recovery():
    import getpass,sys
    if os.geteuid()!=0 or not sys.stdin.isatty():raise RuntimeError("Root interactive console required")
    # Never reopen initial enrollment or expose any existing secret.
    with account_lock():
        db=account_db(read(ACCOUNT))
        if not db:raise RuntimeError("No enrolled administrator")
        print("Existing users: "+", ".join(sorted(db["accounts"])))
    user=input("Username to reset: ").strip()
    if input("Type RESET to confirm: ")!="RESET":raise ValueError("Cancelled")
    p=getpass.getpass("New password: ")
    p2=getpass.getpass("Repeat password: ")
    with account_lock():
        db=account_db(read(ACCOUNT))
        if not db or user not in db["accounts"]:raise ValueError("Unknown user")
        change_credentials(db,user,user,p,p2,"root-console")
        print("PASS: Password reset; old sessions invalidated. Permissions preserved.")

def esc(v):return html.escape(str(v),quote=True)
def input_field(name,label,kind="text",value=""):
    return '<label>'+esc(label)+'<input name="'+esc(name)+'" type="'+kind+'" value="'+esc(value)+'" required></label>'
def toggle(name,label,checked):
    return '<label class="toggle"><input type="checkbox" name="'+esc(name)+'" value="1"'+(" checked" if checked else "")+'>'+esc(label)+'</label>'
def form(csrf,action,body,button):
    tab="telegram" if action.startswith("telegram_") else "users" if action in ("create_user","set_permissions","reset_user","delete_user") else "commander" if action=="storm_manual" else "storm" if action=="storm_save" else "operating" if action=="save" else "account"
    return '<form method="post" action="/settings?tab='+tab+'"><input type="hidden" name="csrf" value="'+esc(csrf)+'"><input type="hidden" name="action" value="'+action+'">'+body+'<button>'+button+'</button></form>'

FIELD_GROUPS=(
    ("Battery protection and grid policy",("emergency_soc","pass_through_soc","return_soc","pass_through_seconds","grid_charge_seconds","stop_charge_seconds")),
    ("Battery maintenance",("maintenance_start_days","maintenance_grid_days","maintenance_hold_hours","maintenance_poll_seconds")),
    ("Manual and emergency overrides",("manual_hold_hours","manual_failsafe_hours")),
    ("Adaptive SOC hysteresis",("anti_flap_first_soc","anti_flap_max_soc","anti_flap_relapse_minutes","anti_flap_qualification_minutes","anti_flap_reset_hours")),
    ("Weather and storm planning",("forecast_poll_minutes","forecast_window_hours","storm_snow_inches","storm_snow_window_hours","storm_ice_inches","storm_wind_mph","storm_buffer_hours","storm_recovery_hours","storm_plan_minutes")),
    ("Charging intelligence",("learning_min_samples","learning_history_days")),
    ("Monitoring and alert thresholds",("telemetry_stale_seconds","alert_soc","alert_disk_percent")),
)
def settings_tab(path,action,admin):
    tabs=("account","users","telegram","storm","operating") if admin else ("account","telegram","storm","operating")
    if action and action.startswith("telegram_"):return "telegram"
    if admin and action in ("create_user","set_permissions","reset_user","delete_user"):return "users"
    if action=="storm_manual":return "commander"
    if admin and action=="storm_save":return "storm"
    if admin and action=="save":return "operating"
    if action in ("login","change_credentials"):return "account"
    selected=parse_qs(urlsplit(path).query).get("tab",["account"])[0]
    return selected if selected in tabs else "account"
def settings_nav(tab,admin):
    labels=(("account","My account"),("users","Users"),("telegram","Telegram"),("storm","Storm Mode"),("operating","Operating settings"))
    return '<nav class="settings-nav" aria-label="Settings sections">'+''.join('<a href="/settings?tab='+k+'"'+(' aria-current="page"' if k==tab else '')+'>'+label+'</a>' for k,label in labels if admin or k!="users")+'</nav>'
def operating_fields(values,admin):
    keys=[k for _,group in FIELD_GROUPS for k in group]
    if len(keys)!=len(set(keys)) or set(keys)!=set(FIELDS):raise RuntimeError("Incomplete settings groups")
    out=''
    for i,(label,group) in enumerate(FIELD_GROUPS):
        if label in ("Weather and storm planning","Charging intelligence","Manual and emergency overrides"):
            out+='<p><a href="/settings?tab=storm">'+esc(label)+' · live Storm Mode settings</a></p>'
            if admin:out+=''.join('<input type="hidden" name="'+k+'" value="'+esc(values[k])+'">' for k in group)
            continue
        out+='<details class="settings-group"'+(' open' if i==0 else '')+'><summary>'+esc(label)+' <small>'+str(len(group))+' settings</small></summary><div class="fields">'
        if admin:
            for k in group:
                title,_,lo,hi=FIELDS[k]
                out+=input_field(k,title,"number",values[k]).replace('type="number"','type="number" step="any" min="'+str(lo)+'" max="'+str(hi)+'"')
        else:
            out+='<dl>'+''.join('<dt>'+esc(FIELDS[k][0])+'</dt><dd>'+esc(values[k])+'</dd>' for k in group)+'</dl>'
        out+='</div></details>'
    return out

def page(title,body):
    return ('<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Solar Fortress Settings</title><style>body{background:#091524;color:#e5eef7;font:16px system-ui;margin:0;padding:24px}main{max-width:1040px;margin:auto}h1{color:#ffd071}a{color:#8cc6e8}label{display:block;margin:12px 0;color:#b8cedf}input{display:block;box-sizing:border-box;width:100%;padding:10px;margin-top:4px;color:white;background:#12273b;border:1px solid #3b5368;border-radius:5px}button{margin:12px 0;padding:10px 20px;background:#ffd071;border:0;border-radius:6px;color:#152132;font-weight:bold}section{border:1px solid #38516a;border-radius:8px;padding:20px;margin:12px 0}p{line-height:1.5}details{margin:12px 0;border:1px solid #30465b;border-radius:7px;padding:12px;background:#102131}summary{cursor:pointer;font-weight:600}button{cursor:pointer}button:hover{filter:brightness(1.08)}.user{padding:12px;border-top:1px solid #30465b;margin-top:12px}.toggle{display:flex;align-items:center;gap:10px}.toggle input{display:inline-block;width:20px;height:20px;accent-color:#ffd071;margin:0}select{display:block;width:100%;padding:10px;margin-top:4px;color:white;background:#12273b;border:1px solid #3b5368;border-radius:5px}dt{color:#b8cedf}dd{margin:4px 0 14px}input:focus-visible,button:focus-visible,summary:focus-visible{outline:2px solid #ffd071;outline-offset:2px}.settings-nav{display:flex;gap:8px;flex-wrap:wrap;margin:20px 0 26px}.settings-nav a{padding:12px 18px;border:1px solid #38516a;background:#102131;border-radius:8px;text-decoration:none;font-weight:600}.settings-nav a[aria-current=page]{border-color:#62cbe6;color:#e5eef7;background:#15354b}.settings-group{padding:0;overflow:hidden}.settings-group>summary{padding:15px}.settings-group>summary small{color:#8fa8ba;font-weight:400;margin-left:8px}.fields{padding:0 16px 14px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 18px}.fields dl{grid-column:1/-1}.user>summary{padding:8px 0}.alert-group{margin:10px 0}.alert-group>summary{padding:6px 0}.notice{border-left:3px solid #ffd071;padding:10px 15px;background:#12273b}.muted{color:#9bb4c8}.actions{display:flex;flex-wrap:wrap;gap:8px}@media(max-width:640px){body{padding:14px}.fields{grid-template-columns:1fr}.settings-nav a{flex:1 1 35%;text-align:center}section{padding:14px}}</style></head><body><main><a href="/">Mission Control</a><h1>'+esc(title)+'</h1>'+body+'</main></body></html>').encode()
def response(h,status,body,cookie=None):
    h.send_response(status)
    for k,v in (("Content-Type","text/html; charset=utf-8"),("Content-Length",str(len(body))),("Cache-Control","no-store"),("X-Content-Type-Options","nosniff"),("Referrer-Policy","same-origin"),("X-Frame-Options","DENY"),("Content-Security-Policy","default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")):h.send_header(k,v)
    if cookie:h.send_header("Set-Cookie","sf_admin="+cookie+"; Path=/settings; HttpOnly; SameSite=Strict")
    h.end_headers();h.wfile.write(body)
def session(h):
    now=time.monotonic()
    for k in list(SESSIONS):
        if SESSIONS[k]["expires"]<=now:del SESSIONS[k]
    token=next((x.strip()[9:] for x in h.headers.get("Cookie","").split(";") if x.strip().startswith("sf_admin=")),None)
    if token in SESSIONS:return token,SESSIONS[token]
    if len(SESSIONS)>=64:
        guests=[k for k in SESSIONS if not SESSIONS[k]["user"]]
        if not guests:raise ValueError("Too many sessions")
        del SESSIONS[min(guests,key=lambda k:SESSIONS[k]["expires"])]
    token=secrets.token_urlsafe(32)
    s={"csrf":secrets.token_urlsafe(32),"expires":now+900,"user":None}
    SESSIONS[token]=s
    return token,s
def require_local(h):
    return site_network.operator_allowed(h)

def handle(h,post):
    if urlsplit(h.path).path=="/api/storm-sync":
        import storm_operator
        return storm_operator.sync(h,post)
    if urlsplit(h.path).path=="/api/telegram-sync":
        import telegram_preferences as telegram
        return telegram.sync(h,post)
    if urlsplit(h.path).path!="/settings":return False
    if not require_local(h):
        response(h,403,page("Settings", "<p>Settings are accessible from the private Solar Fortress network.</p>"));return True
    with LOCK:
        try:
            return handle_locked(h,post)
        except (OSError,RuntimeError):
            response(h,503,page("Settings","<p>Settings unavailable.</p>"));return True

def handle_locked(h,post):
    with account_lock():
        token=None;s={"user":None};action=None;admin=False
        try:
            safe_dir()
            token,s=session(h)
            account=read(ACCOUNT)
            db=account_db(account)
            if s["user"] and (not db or s["user"] not in db["accounts"] or not db["accounts"][s["user"]]["enabled"] or s.get("epoch")!=credential_epoch(db["accounts"][s["user"]])):
                s["user"]=None
                s.pop("epoch",None)
            msg=""
            action=None
            q={}
            admin=is_admin(db,s["user"])
            if s["user"]:s["expires"]=min(time.monotonic()+SESSION_SECONDS,s.get("absolute",time.monotonic()+24*3600))
            if post:
                origin=h.headers.get("Origin")
                referer=h.headers.get("Referer")
                # Some HTTP form submissions send null or omit Origin. The mandatory
                # per-session CSRF token remains the authoritative anti-CSRF check.
                if origin not in (None,"null",ORIGIN) or (referer and not referer.startswith(ORIGIN+"/")):
                    raise ValueError("Invalid request origin")
                if h.headers.get("Transfer-Encoding") or h.headers.get("Content-Type","").split(";")[0]!="application/x-www-form-urlencoded":raise ValueError("Invalid form")
                n=int(h.headers.get("Content-Length","0"))
                if not 0<n<=16384:raise ValueError("Invalid form length")
                h.connection.settimeout(5)
                q=parse_qs(h.rfile.read(n).decode("utf-8"),keep_blank_values=True,max_num_fields=80)
                if any(len(v)!=1 for v in q.values()):raise ValueError("Repeated form fields")
                q={k:v[0] for k,v in q.items()}
                if not hmac.compare_digest(q.get("csrf","").encode(),s["csrf"].encode()):raise ValueError("Session expired or invalid. Open Settings again.")
                action=q.get("action")
                if action in ("enroll","login"):
                    now=time.monotonic()
                    ATTEMPTS[:]=[x for x in ATTEMPTS if now-x<60]
                    if len(ATTEMPTS)>=10:raise ValueError("Too many attempts; wait one minute")
                    ATTEMPTS.append(now)
                if action=="enroll" and account is None:
                    setup=read(SETUP)
                    if not setup or not hmac.compare_digest(q.get("setup_code","").strip().encode(),setup["code"].encode()):raise ValueError("Invalid enrollment code")
                    enroll(q["username"],q["password"],q["repeat"])
                    account=read(ACCOUNT);db=account_db(account)
                    ATTEMPTS.clear()
                    if SETUP.exists():SETUP.unlink()
                    msg="Superuser enrolled. Sign in."
                elif action=="login" and db and db["accounts"].get(q.get("username",""),{}).get("enabled") and authenticated(db["accounts"].get(q.get("username","")),q.get("username",""),q.get("password","")):
                    del SESSIONS[token];token=secrets.token_urlsafe(32)
                    s={"csrf":secrets.token_urlsafe(32),"expires":time.monotonic()+SESSION_SECONDS,"absolute":time.monotonic()+24*3600,"user":q["username"],"epoch":credential_epoch(db["accounts"][q["username"]])}
                    ATTEMPTS.clear()
                    SESSIONS[token]=s;msg="Signed in."
                elif action=="login":raise ValueError("Invalid credentials")
                elif action=="logout" and s["user"]:
                    del SESSIONS[token];token=secrets.token_urlsafe(32)
                    s={"csrf":secrets.token_urlsafe(32),"expires":time.monotonic()+900,"user":None};SESSIONS[token]=s
                elif action=="change_credentials" and s["user"] and db:
                    actor=s["user"]
                    require_password(db,actor,q.get("current_password",""))
                    change_credentials(db,actor,q["username"],q["password"],q["repeat"])
                    del SESSIONS[token]
                    token=secrets.token_urlsafe(32)
                    s={"csrf":secrets.token_urlsafe(32),"expires":time.monotonic()+900,"user":None}
                    SESSIONS[token]=s
                    msg="Credentials changed. Sign in again."
                    account=read(ACCOUNT);db=account_db(account)
                elif action in ("create_user","set_permissions","reset_user","delete_user") and admin:
                    actor=s["user"];target=q["username"]
                    if action=="create_user":
                        create_user(db,actor,target,q["password"],q["repeat"],"admin" if q.get("administrator")=="1" else "viewer")
                        msg="User created."
                    elif action=="set_permissions":
                        set_permissions(db,actor,target,"admin" if q.get("administrator")=="1" else "viewer",q.get("enabled")=="1")
                        msg="Permissions updated."
                    elif action=="reset_user":
                        reset_user(db,actor,target,q["password"],q["repeat"])
                        msg="Password reset."
                    elif action=="delete_user":
                        if q.get("confirm")!="DELETE":raise ValueError("Type DELETE to confirm")
                        delete_user(db,actor,target)
                        msg="User deleted."
                    if action!="create_user":
                        for k in list(SESSIONS):
                            if SESSIONS[k]["user"]==target:del SESSIONS[k]
                        if target==actor:
                            token=secrets.token_urlsafe(32)
                            s={"csrf":secrets.token_urlsafe(32),"expires":time.monotonic()+900,"user":None}
                            SESSIONS[token]=s
                    account=read(ACCOUNT);db=account_db(account)
                elif action in ("telegram_save","telegram_preset","telegram_link","telegram_existing","telegram_test","telegram_unlink") and s["user"] and db:
                    import telegram_preferences as telegram
                    msg=telegram.action(db,s["user"],q)
                    account=read(ACCOUNT);db=account_db(account)
                elif action=="storm_manual":
                    import storm_operator
                    msg=storm_operator.manual(q)
                elif action=="storm_save" and admin:
                    import storm_operator
                    msg=storm_operator.save(q,s["user"])
                elif action=="save" and admin:
                    if q.get("confirm")!="SAVE":raise ValueError("Type SAVE to confirm draft")
                    values=validate({k:float(q[k]) for k in FIELDS})
                    prev=read(DRAFT)
                    # One atomic record contains previous and proposed values; not applied to controller.
                    atomic(DRAFT,{"values":values,"previous":prev["values"] if prev else None,"actor":s["user"],"saved_at":time.time(),"status":"draft"})
                    msg="Draft saved. Running electrical settings have not changed."
                else:raise ValueError("Action not permitted")
            csrf=s["csrf"]
            if action=="storm_manual" or parse_qs(urlsplit(h.path).query).get("tab",[""])[0]=="commander":
                import storm_operator
                body=storm_operator.commander(csrf)
            elif account is None:
                body=form(csrf,"enroll",input_field("setup_code","One-time setup code")+input_field("username","Choose username")+input_field("password","Choose password (8–256 characters)","password")+input_field("repeat","Repeat password","password"),"Enroll superuser")
            elif not s["user"]:
                body='<section><h2>Sign in</h2>'+form(csrf,"login",input_field("username","Username")+input_field("password","Password","password"),"Sign in")+'<p>Forgot your password? Ask an administrator to reset it. If no administrator can sign in, use the local root recovery utility.</p></section>'
            else:
                admin=is_admin(db,s["user"])
                tab=settings_tab(h.path,action,admin)
                body=settings_nav(tab,admin)
                if tab=="account":
                    body+="<section><h2>My account</h2><p>Signed in as "+esc(s["user"])+" · "+("Administrator" if admin else "Read only")+"</p>"
                    body+=form(csrf,"logout","","Sign out")
                    body+='<details><summary>Change my username or password</summary>'+form(csrf,"change_credentials",input_field("current_password","Current password","password")+input_field("username","Username",value=s["user"])+input_field("password","New password","password")+input_field("repeat","Repeat password","password"),"Change credentials")+'</details></section>'
                elif tab=="telegram":
                    import telegram_preferences as telegram
                    body+=telegram.render(db,s["user"],csrf,focus=q.get("username"))
                elif tab=="users" and admin:
                    body+='<section><h2>Users and permissions</h2><p class="muted">Manage access without changing electrical control.</p>'
                    for name,record in sorted(db["accounts"].items()):
                        expanded=q.get("username")==name and action in ("create_user","set_permissions","reset_user")
                        body+='<details class="user"'+(" open" if expanded else "")+'><summary>'+esc(name)+' · '+("Administrator" if record["role"]=="admin" else "Read only")+" · "+("Enabled" if record["enabled"] else "Disabled")+'</summary>'
                        if name!=s["user"]:
                            target='<input type="hidden" name="username" value="'+esc(name)+'">'
                            body+=form(csrf,"set_permissions",target+toggle("administrator","Administrator access",record["role"]=="admin")+toggle("enabled","Account enabled",record["enabled"]),"Save permissions")
                            body+='<details><summary>Reset password</summary>'+form(csrf,"reset_user",target+input_field("password","New password","password")+input_field("repeat","Repeat password","password"),"Reset password")+'</details>'
                            body+='<details><summary>Delete user</summary>'+form(csrf,"delete_user",target+input_field("confirm","Type DELETE"),"Delete user")+'</details>'
                        else:body+='<p>Your current administrator account cannot be disabled or demoted here.</p>'
                        body+='</details>'
                    body+='</section><section><h2>Create user</h2><p>Read-only access by default. Administrator permission allows editing settings and managing users.</p>'+form(csrf,"create_user",input_field("username","Username")+input_field("password","Password","password")+input_field("repeat","Repeat password","password")+toggle("administrator","Administrator access",False),"Create user")+'</section>'
                    body+='<details><summary>Recent user changes</summary>'
                    for event in reversed(db["audit"][-10:]):
                        stamp=time.strftime("%Y-%m-%d %H:%M UTC",time.gmtime(event["at"]))
                        body+='<p>'+esc(stamp+" · "+event["actor"]+" · "+event["action"].replace("_"," ")+" · "+event["target"])+'</p>'
                    body+='</details>'
                elif tab=="storm":
                    import storm_operator
                    body+=storm_operator.render(csrf,admin)
                elif tab=="operating":
                    draft=read(DRAFT)
                    values=validate(draft["values"]) if draft else defaults()
                    fields=operating_fields(values,admin)
                    if admin:
                        body+='<section><h2>Operating settings</h2><p class="notice">Draft only. Saving does not change the running electrical controller.</p>'+form(csrf,"save",fields+input_field("confirm","Type SAVE to confirm draft"),"Save configuration draft")+'</section>'
                    else:
                        body+='<section><h2>Read-only configuration</h2><p class="notice">Draft values, not necessarily the active electrical policy.</p>'+fields+'</section>'
            body+='<p><a href="/settings?tab=commander">Commander controls</a></p>'
            response(h,200,page("Superuser settings",('<p class="notice" role="status">'+esc(msg)+"</p>" if msg else "")+body),token)
        except (ValueError,KeyError,TypeError) as e:
            # Only show known validation strings, never arbitrary exception details
            # (which could contain submitted passwords or setup codes).
            allowed={"Invalid request origin","Invalid form","Invalid form length","Repeated form fields","Session expired or invalid. Open Settings again.","Too many attempts; wait one minute","Invalid enrollment code","Choose a username of 1–64 letters, digits, dots, underscores or hyphens","Password must contain 8–256 characters","Passwords do not match","Enrollment closed","Invalid credentials","Type SAVE to confirm draft","Action not permitted","Too many sessions","SOC thresholds must be ordered","Maintenance grid interval must be longer","Default hold exceeds failsafe duration","All settings are required"}|{"Invalid value: "+k for k in FIELDS}
            allowed|={"Invalid username","Username already exists","Invalid current password","Invalid recovery credentials","Invalid or expired invitation","Administrator limit reached","Invitation limit reached","Cannot remove the last administrator","Cannot revoke your own account","Unknown administrator","Type GENERATE to replace recovery codes","Type REVOKE to confirm"}
            allowed|={"Invalid permissions","User limit reached","Unknown user","Cannot remove the last active administrator","Cannot disable or demote your own administrator account","Cannot delete your own account","Type DELETE to confirm"}
            allowed|={"Unknown Telegram bot","Link Telegram first","Telegram test already pending"}
            message=str(e) if isinstance(e,ValueError) and (str(e) in allowed or str(e) in ("Type SAVE to confirm storm settings","Plan lifetime must exceed refresh by two minutes","Invalid storm configuration","Enter a five-digit US ZIP code","Custom coordinates require explicit ZIP migration","Type CONFIRM to replace or cancel override","Invalid override","Enter an explicit override expiration in hours") or str(e).startswith(("Invalid storm setting: ","Whole numbers required: "))) else "Invalid form data."
            back=settings_tab(h.path,action,admin) if s["user"] else "account"
            response(h,400,page("Settings",'<p class="notice">'+esc(message)+'</p><p>Return to <a href="/settings?tab='+back+'">Settings</a> and retry.</p>'),token)
        except (OSError,RuntimeError):
            response(h,503,page("Settings","<p>Settings unavailable.</p>"))
    return True


def add_local_entry(payload):
    """Keep settings discoverable in whichever autonomous HTML is served."""
    if b'id="iamroot"' in payload:
        return payload
    payload=payload.replace(b'<a class="btn-outline" href="/settings">Superuser</a>',b'')
    link=b'<a id="iamroot" href="/settings" aria-label="IAMROOT administrator settings">IAMROOT</a>'
    anchor=b'<div class="service-links">'
    if anchor in payload:
        return payload.replace(anchor,anchor+link,1)
    # The legacy autonomous UI does not necessarily have a Services view.
    # Provide a visible, locally rendered Services entry in that case.
    footer=b'<div style="padding:12px 18px;text-align:right;color:#8197ac;font-size:12px">Services &middot; <a id="iamroot" href="/settings" style="color:#9bb5cb">IAMROOT</a></div>'
    return payload.replace(b'</body>',footer+b'</body>',1)

if __name__=="__main__":
    root_recovery()
