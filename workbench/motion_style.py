"""Render short, frame-addressed effects on transparent product photography."""
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import json
import math
import os
import subprocess
import tempfile

import numpy as np
from PIL import Image, ImageChops, ImageFilter, ImageOps

from shotcut import media_tool


STILLS = {".png", ".webp", ".tif", ".tiff", ".jpg", ".jpeg"}
KINDS = {"entrance", "micro", "impact", "sway", "pulse", "sweep", "edge"}
LANCZOS = Image.Resampling.LANCZOS
# Pin the worker's loaded implementation. A running export may overlap an update
# to the installed source file while it is still processing the remaining clips.
ENGINE_BUILD = sha256(Path(__file__).read_bytes()).hexdigest()


@lru_cache(maxsize=512)
def _source_size(path, size, mtime):
    if path.suffix.lower() in STILLS:
        with Image.open(path) as im:
            return im.size
    data = subprocess.check_output([media_tool("ffprobe"), "-v", "error", "-select_streams", "v:0",
                                    "-show_entries", "stream=width,height", "-of", "json", str(path)])
    s = json.loads(data)["streams"][0]
    return s["width"], s["height"]


def source_size(source):
    path = Path(source).resolve()
    st = path.stat()
    return _source_size(path, st.st_size, st.st_mtime_ns)


def padded_rect(rect, source_size, pad):
    """Register an expanded source to the original MLT affine rectangle."""
    x, y, w, h, *rest = rect
    dx, dy = pad*w/source_size[0], pad*h/source_size[1]
    return [x-dx, y-dy, w+2*dx, h+2*dy, *rest]


def motion_plan(profile, frames, variant=0, fps=30):
    """Typical event timings; callers with word/part anchors can pass their own list."""
    if profile in ("diagram", "live") or frames < 2:
        return []
    rate = fps / 30
    def event(kind, start, length):
        start = int(round(start*rate))
        return {"kind":kind, "start":start, "duration":min(frames-start,max(2, round(length*rate)))}
    if profile == "car":
        plan = [event("entrance", 0, 11)]
        for i, start in enumerate(range(68, math.ceil(frames/rate)-4, 91)):
            plan.append(event(("micro", "sway", "pulse")[(i+variant)%3], start, 15 if i%3==0 else 20))
    else:
        plan = [event("entrance", 0, 11)]
        for i, start in enumerate(range(19, math.ceil(frames/rate)-4, 65)):
            kind = ("micro","sweep","impact","sway","edge","pulse")[(variant+i)%6]
            length = {"micro":21,"impact":13,"sweep":15,"edge":15}.get(kind,21)
            plan.append(event(kind, start, length))
    return [e for e in plan if e["duration"]>1]


@lru_cache(maxsize=256)
def _digest(path, size, mtime):
    with path.open("rb") as f:
        digest=sha256()
        for chunk in iter(lambda:f.read(1024*1024),b""):
            digest.update(chunk)
        return digest.hexdigest()


def _file_fingerprint(path):
    path = Path(path).resolve()
    st = path.stat()
    return _digest(path, st.st_size, st.st_mtime_ns)


def _asset_record(value):
    if isinstance(value, dict):
        return {k:(_file_fingerprint(v) if k=="path" else _asset_record(v)) for k,v in value.items()}
    if isinstance(value, (tuple,list)):
        return [_asset_record(v) for v in value]
    return value


def _photo(path, size=None):
    with Image.open(path) as im:
        im = im.convert("RGBA")
    if size and im.size != size:
        im = im.convert("RGBa").resize(size, LANCZOS).convert("RGBA")
    return im


def _bounds(box):
    x,y,w,h = (round(k) for k in box)
    return (x,y,x+w,y+h)


def _place(size, spec):
    x,y,w,h = (round(a) for a in spec["box"])
    canvas = Image.new("RGBA",size)
    canvas.alpha_composite(_photo(spec["path"],(w,h)),(x,y))
    return canvas


class _Layer:
    """Recover a moving foreground from an already composited transparent clip.

    Keep original artwork in opaque body pixels, including animated cutaways.
    Exposed parts of the background stay as photographed in the source frame.
    """
    def __init__(self, size, spec):
        self.car = _place(size,spec)
        self.car_alpha = self.car.getchannel("A")
        self.erase = self.car_alpha.point(lambda a:255 if a>1 else 0)
        self.core = self.car_alpha.point(lambda a:255 if a>244 else 0)
        under = spec.get("underlay")
        self.badge = _place(size,under) if under else Image.new("RGBA",size)
        self.badge_alpha = np.asarray(self.badge.getchannel("A"))
        self.samples = (self.badge_alpha>190) & (np.asarray(self.car_alpha)<2)

    def split(self, original):
        # A badge may fade away while the foreground continues to hold.
        strength = 0
        if self.samples.any():
            values = np.asarray(original.getchannel("A"))[self.samples]
            strength = float(np.clip(np.median(values/self.badge_alpha[self.samples]),0,1))
        fill = self.badge
        if strength < .999:
            fill = self.badge.copy()
            fill.putalpha(self.badge.getchannel("A").point(lambda a:round(a*strength)))
        background = Image.composite(fill,original,self.erase)
        body = Image.composite(original,self.car,self.core)
        body.putalpha(self.car_alpha)
        return background,body


def _reflective_contours(patch):
    """Trace real body lines and holes, retaining a bright narrow core with a soft skirt."""
    w,h=patch.size
    radius=max(.7,min(2.5,w*.0015))
    rgb=np.asarray(patch.convert("RGB").filter(ImageFilter.GaussianBlur(radius)),dtype="float32")
    # Luma detects glazing, alloy spokes and grille slats. Opponent channels also
    # recover painted trim of roughly equal luminance without amplifying chroma noise.
    r,g,b=rgb.transpose(2,0,1)
    channels=np.stack((.213*r+.715*g+.072*b, .42*(r-g), .34*(b-g)),axis=2)
    extended=np.pad(channels,((1,1),(1,1),(0,0)),mode="edge")
    gx=(extended[1:-1,2:]-extended[1:-1,:-2])*.5
    gy=(extended[2:,1:-1]-extended[:-2,1:-1])*.5
    response=np.sqrt((gx*gx+gy*gy).sum(axis=2))*radius
    amount=np.clip((response-4.5)/20,0,1)
    amount*=amount*(3-2*amount)
    interior=Image.fromarray(np.uint8(255*amount))
    grow=max(1,min(3,round(w*.0016)))
    interior=interior.filter(ImageFilter.MaxFilter(2*grow+1))
    alpha=patch.getchannel("A")
    rim_width=max(1,min(6,round(w*.0048)))
    rim=ImageChops.subtract(alpha,alpha.filter(ImageFilter.MinFilter(2*rim_width+1)))
    core=ImageChops.lighter(interior,rim).filter(ImageFilter.GaussianBlur(max(.35,radius*.57)))
    # The broad halo follows the same optical edges. Empty body panels stay flat.
    halo=core.filter(ImageFilter.GaussianBlur(max(1.8,radius*3.5)))
    c=np.asarray(core,dtype="float32")/255
    bloom=np.asarray(halo,dtype="float32")/255
    return 1-(1-c)*(1-.63*bloom)


def _glint(im, t, edge, strength):
    bounds = im.getchannel("A").point(lambda a:255 if a>=16 else 0).getbbox()
    if not bounds:
        return im
    patch = im.crop(bounds)
    a = np.asarray(patch)
    h,w = a.shape[:2]
    yy,xx = np.ogrid[:h,:w]
    slant = .32
    width = max(3,w*(.056 if edge else .066))
    if edge:
        # Two cold highlights travel from the middle to opposite edges.
        # Ref. 9: centre at f1210, outward near f1221, dissipated by f1232.
        travel=min(1,t/.69)
        center=.54*w*travel
        distance=(np.abs(xx-w*.5+.12*(yy-h*.5))-center)/width
    else:
        center = -3*width + t*(w+slant*h+6*width)
        distance = (xx+slant*yy-center)/width
    band = np.exp(-.5*distance*distance).astype("float32")
    if edge:
        band *= _reflective_contours(patch)*min(1,(1-t)/.31)
    blend = (band*strength)[:,:,None]
    if edge:
        blend=blend*np.array([.82,1.,.965],dtype="float32")
    out = a.copy()
    out[:,:,:3] = np.clip(a[:,:,:3]+(255.-a[:,:,:3])*blend,0,255).astype(np.uint8)
    result = im.copy()
    result.paste(Image.fromarray(out),bounds[:2])
    return result


def _move(im, dx, dy, angle=0, scale=1):
    box = im.getchannel("A").getbbox()
    if not box:
        return im
    cx,cy = (box[0]+box[2])/2,(box[1]+box[3])/2
    rad = math.radians(angle)
    a,b = math.cos(rad)/scale,math.sin(rad)/scale
    coeff = (a,b,cx-a*(cx+dx)-b*(cy+dy),-b,a,cy+b*(cx+dx)-a*(cy+dy))
    return im.convert("RGBa").transform(im.size,Image.Transform.AFFINE,coeff,
                                         Image.Resampling.BICUBIC).convert("RGBA")


def _entrance(im, t, e, sx, sy):
    dirs = {"left":(-1,0),"right":(1,0),"top":(0,-1),"bottom":(0,1)}
    nx,ny = dirs.get(e.get("direction","left"),(-1,0))
    # First ~2 frames retain full exposure. Mid-entrance detail resolves rapidly.
    remain = (1-max(0,(t-.15)/.85))**2.5
    shift = e.get("distance",35)*remain if e.get("translate",True) else 0
    span = float(e.get("blur",76))*remain
    if "scale_from" in e:
        im = _move(im,0,0,scale=1+(float(e["scale_from"])-1)*remain)
    if span < .6:
        return _move(im,nx*shift*sx,ny*shift*sy) if shift>.1 else im
    # Exposure samples in premultiplied alpha eliminate dark fringes on white paint.
    taps = 7
    premul = im.convert("RGBa")
    exposure = None
    total = 0
    for i in range(taps):
        u = i/(taps-1)
        d = shift+span*u
        sample = premul.transform(im.size,Image.Transform.AFFINE,(1,0,-nx*d*sx,0,1,-ny*d*sy),
                                  Image.Resampling.BILINEAR)
        weight = 1.0-.78*u
        total += weight
        exposure = sample if exposure is None else Image.blend(exposure,sample,weight/total)
    return exposure.convert("RGBA")


def _effect(im, e, index, sx, sy, fps):
    t = index / max(1,e["duration"]-1)
    kind = e["kind"]
    if kind in ("sweep","edge"):
        return _glint(im,t,kind=="edge",e.get("strength",.94 if kind=="edge" else .52))
    if kind=="entrance":
        return _entrance(im,t,e,sx,sy)
    if index in (0,e["duration"]-1):
        return im
    if kind=="micro":
        # Reference 8: mounted engine, frames 455–475; peak-to-peak 7 px X,
        # 5 px Y, 2.8 degrees, horizontal period approximately ten 30-fps frames.
        f=index*30/fps
        envelope=min(1,f/2,(e["duration"]-1-index)*30/(fps*2))
        phase=2*math.pi*f/e.get("period",10)
        dx=e.get("amplitude",3.2)*envelope*math.sin(phase)
        dy=e.get("vertical",2.45)*envelope*math.sin(phase+.7)
        angle=e.get("degrees",1.4)*envelope*math.sin(phase-.3)
        return _move(im,dx*sx,dy*sy,angle)
    if kind=="impact":
        f=index*30/fps
        phase=2*math.pi*f/e.get("period",5.8)
        envelope=min(1,(1-t)/.4)
        dx=e.get("amplitude",6)*envelope*math.sin(phase)
        dy=e.get("vertical",4.5)*envelope*math.sin(phase+.7)
        angle=e.get("degrees",.7)*envelope*math.sin(phase-.3)
        return _move(im,dx*sx,dy*sy,angle)
    if kind=="sway":
        wave = math.sin(2*math.pi*t)*math.sin(math.pi*t)/.77
        return _move(im,e.get("amplitude",1.4)*sx*wave,e.get("vertical",.85)*sy*wave,
                     e.get("degrees",.47)*wave)
    # Double beat: rest, first peak, full release, smaller peak, rest.
    times=(0,.23,.46,.65,1)
    levels=(0,1,0,.6,0)
    beat=next(i for i in range(4) if t<=times[i+1])
    u=(t-times[beat])/(times[beat+1]-times[beat])
    ease=u*u*(3-2*u)
    scale=1+float(e.get("amount",.05))*(levels[beat]+(levels[beat+1]-levels[beat])*ease)
    return _move(im,0,0,scale=scale)


def _normalize(events, frames):
    result = []
    for raw in events:
        e = dict(raw)
        if e["kind"] not in KINDS:
            raise ValueError(f"Unknown motion kind: {e['kind']}")
        e["start"] = int(e.get("start",0))
        e["duration"] = int(e.get("duration",e.get("length",1)))
        if e["start"]<0 or e["duration"]<=0:
            raise ValueError("Motion event timing must be non-negative with a positive duration")
        e["duration"] = min(e["duration"],frames-e["start"])
        if e["duration"]>0:
            result.append(e)
    return result


def render_motion(source, cache, frames, events, *, fps=30, source_in=0, pad=0,
                  region=None, foreground=None, display_size=None):
    """Return a frame-exact alpha MOV, with optional overscan and a static underlay.

    Event 'region' is a source-pixel [x,y,w,h]. A photographed isolated foreground
    accepts {'path', 'box', 'underlay': {'path','box'}}. Event overrides win.
    For original affine slide-ins set translate=False on the entrance event.
    """
    source,cache = Path(source).resolve(),Path(cache)
    frames, pad, source_in = int(frames),int(pad),int(source_in)
    if frames<1 or fps<=0 or pad<0 or source_in<0:
        raise ValueError("Invalid frame count, frame rate, input trim or padding")
    events = _normalize(events,frames)
    if not events and pad==0:
        return source
    size = source_size(source)
    disp = display_size or size
    sx,sy = size[0]/disp[0],size[1]/disp[1]
    outsize = size[0]+2*pad,size[1]+2*pad
    signature = ["studio-motion-3",ENGINE_BUILD,_file_fingerprint(source),frames,fps,
                 source_in,pad,region,_asset_record(foreground),_asset_record(events),disp]
    key=sha256(json.dumps(signature,sort_keys=True,default=str).encode()).hexdigest()[:24]
    cache.mkdir(parents=True,exist_ok=True)
    target=cache/f"motion_{key}.mov"
    if target.is_file() and target.stat().st_size>0:
        return target
    active=[[] for _ in range(frames)]
    for e in events:
        for i in range(e["start"],e["start"]+e["duration"]):
            active[i].append(e)
    layers={}
    def apply(original, e, index):
        reg=e.get("region",region)
        fg=e.get("foreground",foreground)
        background=None
        if fg:
            tag=json.dumps(fg,sort_keys=True,default=str)
            if tag not in layers:
                layers[tag]=_Layer(size,fg)
            background,layer=layers[tag].split(original)
        elif reg:
            x,y,r,b=_bounds(reg)
            layer=Image.new("RGBA",size)
            layer.paste(original.crop((x,y,r,b)),(x,y))
            background=original.copy()
            background.paste((0,0,0,0),(x,y,r,b))
        else:
            layer=original
        if pad:
            layer=ImageOps.expand(layer,pad)
        layer=_effect(layer,e,index,sx,sy,fps)
        if background is None:
            return layer
        if pad:
            background=ImageOps.expand(background,pad)
        background.alpha_composite(layer)
        return background
    static=_photo(source) if source.suffix.lower() in STILLS else None
    frozen=ImageOps.expand(static,pad).tobytes() if static is not None else None
    ff=media_tool("ffmpeg")
    with tempfile.TemporaryDirectory(dir=cache,prefix=".motion-") as tmp:
        path=Path(tmp)/"render.mov"
        with (Path(tmp)/"ffmpeg.log").open("w+b") as log:
            enc=subprocess.Popen([ff,"-nostdin","-y","-v","error","-f","rawvideo","-pix_fmt","rgba","-s",
                                  f"{outsize[0]}x{outsize[1]}","-r",str(fps),"-i","pipe:0","-an",
                                  "-c:v","qtrle","-g","120","-pix_fmt","argb","-threads","1",str(path)],
                                 stdin=subprocess.PIPE,stderr=log)
            dec=None
            previous=None
            try:
                if static is None:
                    vf=f"fps={fps},trim=start_frame={source_in}:end_frame={source_in+frames}"
                    dec=subprocess.Popen([ff,"-nostdin","-v","error","-threads","1","-i",str(source),
                                          "-vf",vf,"-an","-f","rawvideo","-pix_fmt","rgba","-threads","1","pipe:1"],
                                         stdout=subprocess.PIPE,stderr=log)
                for i,actions in enumerate(active):
                    if dec:
                        raw=dec.stdout.read(size[0]*size[1]*4)
                        if raw:
                            if len(raw)!=size[0]*size[1]*4:
                                raise RuntimeError("Incomplete RGBA frame")
                            previous=raw
                        if previous is None:
                            raise ValueError(f"Source has no frames after {source_in}: {source}")
                    if not actions and (not pad or static):
                        enc.stdin.write(frozen if static else previous)
                        continue
                    original=static or Image.frombytes("RGBA",size,previous)
                    im=apply(original,actions[0],i-actions[0]["start"]) if actions else ImageOps.expand(original,pad)
                    for e in actions[1:]:
                        # Optical and geometric accents can coincide on a whole subject.
                        if e.get("region",region) or e.get("foreground",foreground):
                            raise ValueError("Overlapping isolated-layer motion events must have separate frame ranges")
                        im=_effect(im,e,i-e["start"],sx,sy,fps)
                    enc.stdin.write(im.tobytes())
                enc.stdin.close()
                if enc.wait() or (dec and dec.wait()):
                    log.seek(0)
                    raise RuntimeError(log.read().decode(errors="replace"))
            finally:
                for proc in (dec,enc):
                    if proc and proc.poll() is None:
                        proc.kill()
                        proc.wait()
        os.replace(path,target)
    return target
