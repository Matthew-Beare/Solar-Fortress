#!/usr/bin/env python3
"""Quota-bounded centered GeoColor renderer for the existing V4 map cache."""
import argparse,datetime as dt,fcntl,io,json,math,time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request
import numpy as np
from PIL import Image,ImageDraw,ImageFont
import centered_map_worker as old
import geocolor_fresh as legacy
import map_assets as a

RENDERER="ssec-xyz-z7-v1"
ZOOM=7
TILE=256
W,H=960,720
LIMIT_PIXELS=360_000_000
BASE="https://wms.ssec.wisc.edu/tiles/G19-ABI-CONUS-geo-color/"
STATE="quality-candidate.json"
LEDGER="quality-pixels.json"

def plan():
    west,south,east,north=a.BBOX
    scale=TILE*2**ZOOM
    lon=west+(np.arange(W)+.5)*(east-west)/W
    lat=north-(np.arange(H)+.5)*(north-south)/H
    x=(lon+180)/360*scale-.5
    y=(1-np.arcsinh(np.tan(np.radians(lat)))/np.pi)/2*scale-.5
    left,right=int(x.min()//TILE),int((x.max()+1)//TILE)
    top,bottom=int(y.min()//TILE),int((y.max()+1)//TILE)
    coords=[(i,j) for j in range(top,bottom+1) for i in range(left,right+1)]
    width,height=(right-left+1)*TILE,(bottom-top+1)*TILE
    if not coords or width>1024 or height>1024:raise ValueError("Tile extent exceeds anonymous size limit")
    return coords,left,top,width,height,x-left*TILE,y-top*TILE

def reserve(root,amount,now=None):
    now=time.time() if now is None else now
    path=root/LEDGER
    try:
        rows=json.loads(a.bounded(path,65536))
        if not isinstance(rows,list) or any(not isinstance(r,list) or len(r)!=2 or type(r[0]) not in (int,float) or type(r[1]) is not int or r[1]<=0 or r[0]>now+5 for r in rows):raise ValueError("Invalid quota ledger")
    except FileNotFoundError:rows=[]
    rows=[r for r in rows if r[0]>now-86400]
    used=sum(r[1] for r in rows)
    if used+amount>LIMIT_PIXELS:raise RuntimeError("24-hour tile budget exhausted")
    rows.append([now,amount])
    a.atomic(path,a.canonical(rows),0o600)
    print("PIXELS",used+amount,"of",LIMIT_PIXELS,flush=True)

def tile(epoch,coord):
    x,y=coord
    stamp=dt.datetime.fromtimestamp(epoch,dt.timezone.utc)
    url=BASE+stamp.strftime("%Y%m%d/%H%M%S")+f"/{ZOOM}/{x}/{y}.png"
    req=Request(url,headers={"User-Agent":"Solar-Fortress/1.2 (local weather display)"})
    with legacy.OPENER.open(req,timeout=12) as response:
        if response.status!=200:raise ValueError("Tile HTTP status")
        # Do not attempt to circumvent any watermark or service restriction.
        for header,value in response.headers.items():
            if "watermark" in header.lower() or "watemark" in header.lower():
                if value.strip():raise RuntimeError("Provider watermark restriction: "+value[:100])
        raw=response.read(1024*1024+1)
    if len(raw)>1024*1024:raise ValueError("Oversize tile")
    with Image.open(io.BytesIO(raw)) as im:
        if im.format!="PNG" or im.size!=(TILE,TILE):raise ValueError("Invalid tile")
        if "A" in im.getbands() and im.getchannel("A").getextrema()[0]!=255:raise ValueError("Incomplete tile")
        return im.convert("RGB")

def resample(mosaic,x,y):
    # Preserve the current geographic extent, not the native Mercator aspect.
    # Separable resampling avoids the memory cost of a full RGB float mosaic.
    p=np.asarray(mosaic,dtype=np.uint8)
    ix=np.floor(x).astype(int);iy=np.floor(y).astype(int)
    if ix.min()<0 or iy.min()<0 or ix.max()+1>=p.shape[1] or iy.max()+1>=p.shape[0]:raise ValueError("Mosaic bounds")
    fx=(x-ix).astype(np.float32)[None,:,None]
    fy=(y-iy).astype(np.float32)[:,None,None]
    out=np.empty((H,W,3),dtype=np.uint8)
    for c in range(3):
        first=p[iy[:,None],ix[None,:],c].astype(np.float32)*(1-fx[:,:,0])+p[iy[:,None],ix[None,:]+1,c]*fx[:,:,0]
        second=p[iy[:,None]+1,ix[None,:],c].astype(np.float32)*(1-fx[:,:,0])+p[iy[:,None]+1,ix[None,:]+1,c]*fx[:,:,0]
        out[:,:,c]=np.clip(first*(1-fy[:,:,0])+second*fy[:,:,0],0,255).astype(np.uint8)
    return Image.fromarray(out)

def render(root,epoch,lines):
    coords,left,top,width,height,x,y=plan()
    reserve(root,len(coords)*TILE*TILE)
    mosaic=Image.new("RGB",(width,height))
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs=[(coord,pool.submit(tile,epoch,coord)) for coord in coords]
        for (i,j),job in jobs:mosaic.paste(job.result(),((i-left)*TILE,(j-top)*TILE))
    image=resample(mosaic,x,y)
    if max(b-a for a,b in image.getextrema())<20:raise ValueError("Blank imagery")
    image=old.draw_overlay(image,lines,"ssec")
    draw=ImageDraw.Draw(image)
    draw.rectangle((0,0,460,22),fill=(15,22,33))
    stamp=dt.datetime.fromtimestamp(epoch,dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    draw.text((8,3),"Source: SSEC RealEarth, UW-Madison | "+stamp,font=ImageFont.load_default(size=13),fill=(224,233,243))
    for q in (95,92,90,85):
        out=io.BytesIO()
        image.save(out,"JPEG",quality=q,subsampling=0,optimize=True)
        raw=out.getvalue()
        if 1024<=len(raw)<=a.MAX_JPEG:return raw
    raise ValueError("High-quality JPEG exceeds budget")

def read_quality(root):
    try:
        d=a.validate(json.loads(a.bounded(root/STATE,a.MAX_MANIFEST)))
        if d.get("renderer")!=RENDERER or d["source"]!="ssec":raise ValueError("Wrong renderer")
        return {f["epoch"]:f for f in d["frames"] if a.read_frame(root,f)}
    except (OSError,ValueError,TypeError,KeyError):return {}

def collect(root,prewarm=False):
    with (root/"quality.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        now=time.time()
        rows=old.catalog("ssec",now)
        print("CATALOG",len(rows),"latest_age_seconds",round(now-rows[0][0]) if rows else None,flush=True)
        if not rows or len(rows)<12 or now-rows[0][0]>900:
            print("BLOCKED: source lacks 12 frames or is delayed",flush=True)
            return 75
        try:prior=a.read_manifest(root)
        except (OSError,ValueError,KeyError,TypeError):prior=None
        if prior and rows[0][0]<prior["frames"][-1]["epoch"]:return 75
        target=rows[:12]
        frames=read_quality(root)
        frames={t:f for t,f in frames.items() if t in {t for t,_ in target}}
        lines=legacy.boundaries()
        # Fetch newest first; do not publish a partial animation.
        for t,key in target:
            if t in frames:continue
            frames[t]=old.frame_entry(root,render(root,t,lines),t)
            candidate=old.manifest("ssec",frames)
            candidate["renderer"]=RENDERER
            a.atomic(root/STATE,a.canonical(candidate))
        result=old.manifest("ssec",frames);result["renderer"]=RENDERER
        if len(result["frames"])!=12 or time.time()-result["frames"][-1]["epoch"]>900:
            print("BLOCKED: complete loop not fresh",flush=True);return 75
        for f in result["frames"]:a.read_frame(root,f)
        a.atomic(root/STATE,a.canonical(result))
        if not prewarm:
            a.atomic(root/"manifest.json",a.canonical(result))
            a.prune(root,{f["sha256"] for f in result["frames"]})
        print("QUALITY_READY",json.dumps({"renderer":RENDERER,"frames":12,"latest_epoch":result["frames"][-1]["epoch"],"age_minutes":round((time.time()-result["frames"][-1]["epoch"])/60,2),"bytes":sum(f["bytes"] for f in result["frames"]),"published":not prewarm}),flush=True)
        return 0

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("action",choices=("prewarm","collect"));p.add_argument("--root",type=Path,default=a.ROOT);args=p.parse_args()
    raise SystemExit(collect(args.root,args.action=="prewarm"))
