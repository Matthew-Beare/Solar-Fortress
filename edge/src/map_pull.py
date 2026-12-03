"""Pi background mirror of immutable VM102 map frames; never fetch in HTTP handler."""
import json,threading,time,urllib.request
from pathlib import Path
import map_assets as a
import site_network
ROOT=Path("/data/solar-fortress/state/cloud-map-v4")
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None
OPENER=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
def get(path,limit,kind):
    with OPENER.open(site_network.analytics_origin()+path,timeout=8) as r:
        if r.status!=200 or r.headers.get_content_type()!=kind:raise ValueError("Invalid map response")
        raw=r.read(limit+1)
    if len(raw)>limit:raise ValueError("Oversize map response")
    return raw
def refresh(root=ROOT):
    raw=get(a.MANIFEST,a.MAX_MANIFEST,"application/json")
    d=a.validate(json.loads(raw))
    try:old=a.read_manifest(root)
    except (OSError,ValueError,KeyError,TypeError):old=None
    if old and d["frames"][-1]["epoch"]<old["frames"][-1]["epoch"]:return False
    if old and len(old["frames"])==12 and len(d["frames"])<12:return False
    # Download only missing immutable JPEGs, newest first; publish manifest
    # after every referenced asset is available and checksum-verified locally.
    for f in reversed(d["frames"]):
        try:a.read_frame(root,f)
        except (OSError,ValueError):
            data=get(a.PREFIX+f["sha256"]+".jpg",a.MAX_JPEG,"image/jpeg")
            a.verify_jpeg(data,f);a.atomic(root/(f["sha256"]+".jpg"),data)
    if not old or d["frames"]!=old["frames"] or d["source"]!=old["source"]:
        a.atomic(root/"manifest.json",a.canonical(d))
    a.prune(root,{f["sha256"] for f in d["frames"]})
    return True
def loop():
    while True:
        try:refresh()
        except Exception as exc:print("Map mirror refresh failed:",type(exc).__name__,flush=True)
        time.sleep(20)
def start():
    threading.Thread(target=loop,name="sf-map-assets",daemon=True).start()
def handle(handler):return a.handle(handler,ROOT)
