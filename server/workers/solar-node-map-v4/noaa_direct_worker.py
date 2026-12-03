#!/usr/bin/env python3
"""Direct NOAA GeoTIFF producer for the existing V4 JPEG contract."""
import argparse, datetime as dt, fcntl, hashlib, io, json, re, time
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import rasterio
from rasterio.io import MemoryFile
from rasterio.windows import Window
import centered_map_worker as old
import geocolor_fresh as legacy
import map_assets as a

BASE="https://cdn.star.nesdis.noaa.gov/GOES19/ABI/CONUS/GEOCOLOR/"
PAT=re.compile(rb'href=["\x27](\d{11}_GOES19-ABI-CONUS-GEOCOLOR-5000x3000\.tif)["\x27]',re.I)
RENDERER="noaa-direct-geotiff-v1"
STATE="noaa-direct-candidate.json"
W,H=960,720

def catalog(now):
    raw=legacy.request(BASE,12*1024*1024,timeout=25)
    rows={}
    for m in PAT.finditer(raw):
        name=m[1].decode("ascii")
        t=int(dt.datetime.strptime(name[:11],"%Y%j%H%M").replace(tzinfo=dt.timezone.utc).timestamp())
        if 0<=now-t<=a.MAX_AGE:rows[t]=name
    return sorted(rows.items(),reverse=True)

def render(name,epoch,lines):
    checksum=legacy.request(BASE+name+".sha256",1024,timeout=10).decode("ascii").split()[0].lower()
    if not re.fullmatch(r"[a-f0-9]{64}",checksum):raise ValueError("Invalid NOAA checksum")
    raw=legacy.request(BASE+name,64*1024*1024,timeout=30)
    if hashlib.sha256(raw).hexdigest()!=checksum:raise ValueError("NOAA checksum mismatch")
    with rasterio.Env(GDAL_CACHEMAX=64*1024*1024), MemoryFile(raw) as mem, mem.open() as ds:
        if ds.crs is None or ds.crs.to_epsg()!=4326:raise ValueError("Unexpected CRS")
        if not (0<ds.width<=12000 and 0<ds.height<=12000 and ds.width*ds.height<=60000000):raise ValueError("Unexpected dimensions")
        if ds.transform.b!=0 or ds.transform.d!=0 or ds.transform.a<=0 or ds.transform.e>=0:raise ValueError("Unexpected affine")
        ci=[c.name for c in ds.colorinterp]
        if not all(c in ci for c in ("red","green","blue","alpha")):raise ValueError("Missing RGBA")
        west,south,east,north=a.BBOX
        # Preserve the existing geographic view and sample pixel centers.
        inv=~ds.transform
        x=inv.a*(west+(np.arange(W)+.5)*(east-west)/W)+inv.c-.5
        y=inv.e*(north-(np.arange(H)+.5)*(north-south)/H)+inv.f-.5
        l,t=int(np.floor(x.min())),int(np.floor(y.min()))
        r,b=int(np.floor(x.max()))+2,int(np.floor(y.max()))+2
        if not 0<=l<r<=ds.width or not 0<=t<b<=ds.height:raise ValueError("Region outside raster")
        win=Window(l,t,r-l,b-t)
        # Alpha is authoritative: nodata metadata can shadow alpha and
        # misclassify valid black RGB pixels. Reject incomplete source coverage.
        bands=ds.read([ci.index(c)+1 for c in ("red","green","blue","alpha")],window=win,masked=False)
        if bands.dtype!=np.uint8 or not np.all(bands[3]==255):raise ValueError("Incomplete or non-byte raster")
        crop=np.moveaxis(bands[:3],0,2)
    del raw
    x=x-l;y=y-t
    ix=np.floor(x).astype(int);iy=np.floor(y).astype(int)
    fx=(x-ix).astype(np.float32)[None,:];fy=(y-iy).astype(np.float32)[:,None]
    output=np.empty((H,W,3),dtype=np.uint8)
    for c in range(3):
        p=crop[:,:,c]
        top=p[iy[:,None],ix[None,:]]*(1-fx)+p[iy[:,None],ix[None,:]+1]*fx
        bot=p[iy[:,None]+1,ix[None,:]]*(1-fx)+p[iy[:,None]+1,ix[None,:]+1]*fx
        output[:,:,c]=np.clip(top*(1-fy)+bot*fy,0,255).astype(np.uint8)
    im=Image.fromarray(output)
    if max(hi-lo for lo,hi in im.getextrema())<20:raise ValueError("Blank raster")
    im=old.draw_overlay(im,lines,"east")
    draw=ImageDraw.Draw(im)
    stamp=dt.datetime.fromtimestamp(epoch,dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    draw.rectangle((0,0,460,22),fill=(15,22,33))
    draw.text((8,3),"NOAA / CIRA GeoColor | "+stamp,font=ImageFont.load_default(size=13),fill=(224,233,243))
    for q in (98,96,94,92,90,85):
        buf=io.BytesIO()
        im.save(buf,"JPEG",quality=q,subsampling=0,optimize=True)
        data=buf.getvalue()
        if 1024<=len(data)<=a.MAX_JPEG:
            print("DIRECT_FRAME",epoch,"crop",r-l,b-t,"quality",q,"bytes",len(data),flush=True)
            return data
    raise ValueError("JPEG exceeds existing asset budget")

def manifest(frames):
    d=old.manifest("east",frames)
    d["renderer"]=RENDERER
    return d

def existing(root):
    try:
        d=a.validate(json.loads(a.bounded(root/STATE,a.MAX_MANIFEST)))
        if d.get("renderer")!=RENDERER or d["source"]!="east":return {}
    except (OSError,ValueError,KeyError,TypeError):return {}
    frames={}
    for f in d["frames"]:
        try:a.read_frame(root,f);frames[f["epoch"]]=f
        except (OSError,ValueError):pass
    return frames

def collect(root,prewarm=False):
    if root.is_symlink() or not root.is_dir():raise RuntimeError("Invalid cache root")
    with (root/"noaa-direct.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        now=time.time();rows=catalog(now)
        if len(rows)<a.FRAME_COUNT or now-rows[0][0]>900:
            print("BLOCKED: NOAA catalog incomplete or stale",flush=True);return 75
        try:prior=a.read_manifest(root)
        except (OSError,ValueError,TypeError,KeyError):prior=None
        target=rows[:a.FRAME_COUNT]
        if prior and target[0][0]<prior["frames"][-1]["epoch"]:
            print("BLOCKED: NOAA newest is older than published loop",flush=True);return 75
        frames={t:f for t,f in existing(root).items() if t in {e for e,_ in target}}
        missing=[(t,k) for t,k in target if t not in frames]
        lines=legacy.boundaries() if missing else None
        for t,key in (missing if prewarm else missing[:3]):
            frames[t]=old.frame_entry(root,render(key,t,lines),t)
            a.atomic(root/STATE,a.canonical(manifest(frames)))
        d=manifest(frames)
        if len(d["frames"])!=a.FRAME_COUNT or time.time()-d["frames"][-1]["epoch"]>900:
            print("BLOCKED: direct loop not complete and fresh",flush=True);return 75
        for f in d["frames"]:a.read_frame(root,f)
        a.atomic(root/STATE,a.canonical(d))
        if not prewarm:
            a.atomic(root/"manifest.json",a.canonical(d))
            a.prune(root,{f["sha256"] for f in d["frames"]})
        print("DIRECT_READY",json.dumps({"renderer":RENDERER,"frames":len(d["frames"]),"latest_age_minutes":round((time.time()-d["frames"][-1]["epoch"])/60,2),"published":not prewarm}),flush=True)
        return 0

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=("prewarm","collect"))
    p.add_argument("--root",type=Path,default=a.ROOT)
    args=p.parse_args()
    raise SystemExit(collect(args.root,args.action=="prewarm"))
