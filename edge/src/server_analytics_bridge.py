"""Read-only dashboard snapshot adapter; overview never waits on VM102."""
import json
import map_pull
import site_network
import sys
from pathlib import Path
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

RELEASE = Path("/data/solar-fortress/mission-control/server-edition/current")
ENABLED = Path("/data/solar-fortress/mission-control/server-edition.enabled")
ROUTES = frozenset(("/api/live", "/api/catalog", "/api/archive", "/api/observed-mode", "/api/panel-harvest", "/api/storm-advisory"))
MAX_JSON = 4 * 1024 * 1024
MAX_HTML = 1024 * 1024
SLOTS = threading.BoundedSemaphore(2)
LOCK = threading.Lock()
# Temporary compatibility transport until authenticated MQTT snapshots and separate JPEGs.
# Memory only; preserve original source timestamps. No control authority.
INTERVALS = {"/api/panel-harvest":30, "/api/observed-mode":30,
             "/api/storm-advisory":15, "/api/catalog":60, "/api/live":10}
SNAPSHOTS = {}
ERRORS = {}
STARTED = False
MAX_SNAPSHOT_AGE = 90


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

def query(path, timeout=12):
    p = urllib.parse.urlsplit(path)
    if p.scheme or p.netloc or p.fragment or p.path not in ROUTES or len(p.query)>2048:
        raise ValueError("Not an analytics route")
    if p.query and p.path != "/api/archive":
        raise ValueError("Unexpected query")
    if not SLOTS.acquire(blocking=False):
        return 429, b'{"error":"Analytics busy"}'
    try:
        request=urllib.request.Request(site_network.analytics_origin()+p.path+("?" + p.query if p.query else ""),
                                       headers={"Accept":"application/json"})
        try:
            response=OPENER.open(request, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code not in (400,429,503):
                raise
            response=e
        with response as r:
            if r.headers.get_content_type()!="application/json":
                raise ValueError("Expected JSON")
            data=r.read(MAX_JSON+1)
            if len(data)>MAX_JSON:
                raise ValueError("Oversize response")
            json.loads(data.decode("utf-8"))
            return r.status,data
    finally:
        SLOTS.release()

def fetch_snapshot(path):
    request=urllib.request.Request(site_network.analytics_origin()+path,headers={"Accept":"application/json"})
    with OPENER.open(request,timeout=12) as r:
        if r.status!=200 or r.headers.get_content_type()!="application/json":
            raise ValueError("Invalid upstream snapshot")
        data=r.read(MAX_JSON+1)
    if len(data)>MAX_JSON:raise ValueError("Oversize snapshot")
    value=json.loads(data.decode("utf-8"))
    if path=="/api/catalog":
        if not isinstance(value,list) or not value:raise ValueError("Catalog unavailable")
    elif not isinstance(value,dict):raise ValueError("Expected object")
    if path=="/api/observed-mode" and not value.get("weekly"):
        # Keep last complete weekly result without inventing a newer timestamp.
        with LOCK:previous=SNAPSHOTS.get(path)
        if previous:
            weekly=json.loads(previous[1]).get("weekly")
            if weekly:value["weekly"]=weekly;data=json.dumps(value,separators=(",",":"),allow_nan=False).encode()
    if path=="/api/panel-harvest":
        if not isinstance(value.get("periods"),dict):raise ValueError("Missing periods")
        with LOCK:previous=SNAPSHOTS.get(path)
        if previous:
            old=json.loads(previous[1])
            changed=False
            for key in ("solar_outlook","cloud_imagery","energy_accounting","solar_efficiency"):
                v=value.get(key)
                if (not isinstance(v,dict) or v.get("unavailable") or v.get("stale")) and isinstance(old.get(key),dict):
                    # Preserve the prior data and its age; never relabel it as fresh.
                    value[key]={**old[key],"stale":True};changed=True
            if changed:data=json.dumps(value,separators=(",",":"),allow_nan=False).encode()
    if len(data)>MAX_JSON:raise ValueError("Merged snapshot exceeds bound")
    return data

def refresh_one(path):
    try:
        data=fetch_snapshot(path)
        with LOCK:
            SNAPSHOTS[path]=(time.monotonic(),data)
            ERRORS.pop(path,None)
        return True
    except Exception as exc:
        with LOCK:ERRORS[path]=type(exc).__name__
        return False

def worker(path,interval,delay):
    time.sleep(delay)
    while True:
        if ENABLED.is_file():refresh_one(path)
        time.sleep(interval)

def start_background():
    global STARTED
    with LOCK:
        if STARTED:return
        STARTED=True
    for i,(path,interval) in enumerate(INTERVALS.items()):
        threading.Thread(target=worker,args=(path,interval,i*.5),daemon=True,
                         name="sf-snapshot-"+path.rsplit("/",1)[-1]).start()
    # SF_MAP_FILES_V4_BRIDGE
    map_pull.start()

def available():
    # Page selection uses only local data; no synchronous availability probe.
    with LOCK:
        t=SNAPSHOTS.get("/api/catalog")
    return ENABLED.is_file() and t is not None and time.monotonic()-t[0]<=MAX_SNAPSHOT_AGE

def cached(path):
    with LOCK:entry=SNAPSHOTS.get(path)
    if entry is None:return 503,b'{"error":"Snapshot warming up"}'
    # Old source timestamps stay intact; consumers must label stale/expired data.
    return 200,entry[1]

def cache_health():
    with LOCK:
        status={p:{"age_seconds":round(time.monotonic()-v[0],1),"error":ERRORS.get(p)}
                for p,v in SNAPSHOTS.items()}
        for p in INTERVALS:
            status.setdefault(p,{"age_seconds":None,"error":ERRORS.get(p)})
    return json.dumps({"snapshots":status,"server_available":available()},allow_nan=False).encode()

def page(name):
    if name not in ("mission.html","archive.html"):
        raise ValueError("Invalid page")
    with (RELEASE/name).open("rb") as f:
        content=f.read(MAX_HTML+1)
    if not content or len(content)>MAX_HTML:
        raise ValueError("Invalid local page")
    return content

def reply(handler,status,data,kind):
    handler.send_response(status)
    handler.send_header("Content-Type",kind)
    handler.send_header("Cache-Control","no-store")
    handler.send_header("X-Content-Type-Options","nosniff")
    handler.send_header("Content-Length",str(len(data)))
    if kind.startswith("text/html"):
        handler.send_header("Content-Security-Policy","default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'; img-src 'self' data:")
    handler.end_headers()
    handler.wfile.write(data)

def handle(handler):
    """True only for routes handled here. Original /api/status and /api/history untouched."""
    try:
        p=urllib.parse.urlsplit(handler.path)
    except ValueError:
        return False
    if p.scheme or p.netloc or p.fragment or not ENABLED.is_file():
        return False
    if map_pull.handle(handler):return True
    if p.path in ("/","/index.html"):
        if not available():
            return False
        try:
            data=page("mission.html")
        except (OSError,ValueError):
            return False
        reply(handler,200,data,"text/html; charset=utf-8")
        return True
    if p.path=="/archive":
        try:
            data=page("archive.html")
        except (OSError,ValueError):
            reply(handler,503,b'{"error":"Archive UI unavailable"}',"application/json")
            return True
        reply(handler,200,data,"text/html; charset=utf-8")
        return True
    if p.path=="/api/snapshot-health" and not p.query:
        reply(handler,200,cache_health(),"application/json")
        return True
    if p.path not in ROUTES:
        return False
    if p.path in INTERVALS:
        if p.query:reply(handler,400,b'{"error":"Unexpected query"}',"application/json")
        else:
            status,data=cached(p.path)
            reply(handler,status,data,"application/json")
        return True
    # Only explicit historical archive queries retain the original bounded bridge.
    try:
        status,data=query(handler.path)
    except (OSError,ValueError):
        status,data=503,b'{"error":"Server analytics unavailable; local electrical control unaffected"}'
    reply(handler,status,data,"application/json")
    return True

# Import occurs in the independent web process, not the electrical controller.
if ENABLED.is_file() and Path(sys.argv[0]).name=="web_dashboard.py":start_background()
