"""Retarget the narration onto a three-beat full-body performance, retaining real gestures."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from presenter_lips import _components, detect_mouth
from presenter_chroma import MATTE_VERSION, clean_alpha_contour, key_green
from shotcut import media_tool, alpha_decoder

CANVAS=(820,910)
FEET=(410,905)
KEYS=('neutral','confident_open','guide')
# A 90-frame native action plays in 85 output frames (~1.06x).
NATIVE_BEAT = 85

# Full-body cuts approved against the factory Torqlyncars green-screen master.
# Keys and values are source frames at 30 fps, before stance alignment or
# timeline acceleration. A different upload never inherits another actor's edit.
REVIEWED_SOURCE_FRAMES = {
    '23f8deefe8273a544cd18dea3ce9d8b00a7244126bcecb59c1f5dcd8a325b202': {
        309:308, 310:311, 317:316, 318:319,
    },
    # Additional red-cap pointing take: the rounded lip smears into the smile
    # on frames 36 and 37. Use the intact full-body exposure on each side.
    'be8bb954199ad5527364a3f3796df4b5d3a333bb30bd5d605064b88bbb389f73': {
        36:35, 37:38,
    },
}

def _reviewed_edits(sources, hashes, fps):
    result={}
    for beat,(_,path,offset) in enumerate(sources):
        start=round(offset*fps)
        for source,target in REVIEWED_SOURCE_FRAMES.get(hashes[path].hex(),{}).items():
            if start<=source<start+90 and start<=target<start+90:
                result[beat*90+source-start]=beat*90+target-start
    return result


def _sources(spec):
    if not math.isclose(float(spec.get('beat_seconds',3)),3):
        raise ValueError('动作库需要三个各 3 秒的全身动作。')
    if spec.get('clips'):
        by_key={a['key']:Path(a['path']).resolve(strict=True) for a in spec['clips']}
        if set(KEYS)-by_key.keys():
            raise ValueError('动作库缺少自然垂手、点头摊手或单手上指片段。')
        result=[(key,by_key[key],0) for key in KEYS]
    else:
        path=Path(spec['path']).resolve(strict=True)
        result=[(key,path,3*i) for i,key in enumerate(KEYS)]
    existing=set(KEYS)
    for item in spec.get('additional_clips',[]):
        key=str(item['key'])
        if key in existing:
            raise ValueError('动作库名称重复：'+key)
        existing.add(key)
        result.append((key,Path(item['path']).resolve(strict=True),float(item.get('offset',0))))
    return result


def _frames(path,offset,fps):
    stream=json.loads(subprocess.check_output([media_tool('ffprobe'),'-v','error','-select_streams','v:0',
             '-show_entries','stream=width,height,codec_name:stream_tags=alpha_mode','-of','json',str(path)]))['streams'][0]
    factor=min(740/stream['width'],980/stream['height'],1)
    w,h=[max(2,round(stream[key]*factor/2)*2) for key in ('width','height')]
    # Resample in premultiplied alpha. Scaling transparent RGB as if it were
    # an ordinary image introduces bright seams along thin, high-contrast ink.
    filters=f'fps={fps},format=gbrap,premultiply=inplace=1,scale={w}:{h}:flags=lanczos,unpremultiply=inplace=1,format=rgba'
    cmd=[media_tool('ffmpeg'),'-nostdin','-v','error','-ss',str(offset),*alpha_decoder(stream),'-i',str(path),'-frames:v',str(round(3*fps)),
         '-map','0:v:0','-an','-vf',filters,
         '-threads','1','-pix_fmt','rgba','-f','rawvideo','pipe:1']
    proc=subprocess.Popen(cmd,stdout=subprocess.PIPE)
    try:
        while True:
            data=proc.stdout.read(w*h*4)
            if not data:
                break
            if len(data)!=w*h*4:
                raise ValueError('动作视频包含不完整的帧。')
            yield Image.frombytes('RGBA',(w,h),data)
    finally:
        proc.stdout.close()
        if proc.poll() is None:
            proc.wait()


def _foreground(image):
    pix=np.asarray(image)
    if (pix[:,:,3]<128).mean()>.08:
        return clean_alpha_contour(image, inset=False)
    return key_green(pix[:,:,:3],finish=False)


def _stance(image):
    m=np.asarray(image)[:,:,3]>118
    ys,xs=np.nonzero(m)
    if len(xs)<image.width*image.height*.015:
        raise ValueError('绿幕后未识别到完整人物。')
    y0,y1=np.quantile(ys,[.0003,.9999])
    x0,x1=np.quantile(xs,[.0003,.9997])
    bottom=ys>y0+.88*(y1-y0)
    foot=(np.min(xs[bottom])+np.max(xs[bottom]))/2
    return list(map(float,(x0,y0,x1,y1,foot)))


def _place(image,scale,footx,bottom):
    shape=(round(image.width*scale),round(image.height*scale))
    norm=Image.new('RGBA',CANVAS)
    norm.alpha_composite(image.resize(shape,Image.Resampling.LANCZOS),
                         (round(FEET[0]-footx*scale),round(FEET[1]-bottom*scale)))
    return norm


def _mouth_ink(marked, bounds):
    """Select the isolated stroke matching the detector, including its enclosed teeth."""
    x0,y0,x1,y1=bounds
    area=(x1-x0)*(y1-y0)
    candidates=[]
    for l,t,r,b,count in _components(marked):
        # A jaw, nose or silhouette can cross the mouth box and continue outside
        # the cheek sample. Such a stroke must survive, even inside the box.
        if l==0 or t==0 or r==marked.shape[1] or b==marked.shape[0]:
            continue
        overlap=max(0,min(r,x1)-max(l,x0))*max(0,min(b,y1)-max(t,y0))
        agreement=overlap/(area+(r-l)*(b-t)-overlap)
        if agreement>=.38:
            candidates.append((agreement,l,t,r,b,count))
    if not candidates:
        return None
    _,l,t,r,b,count=max(candidates)
    # At the top edge of this component there can also be pixels of another
    # stroke. Recover exactly the connected component that supplied its bounds.
    region=marked[t-1:b+1,l-1:r+1]
    starts=np.flatnonzero(region[1,1:-1] & ~region[1,:-2])+1
    for start in starts:
        pixels=np.zeros_like(region)
        pixels[1,start]=True
        while True:
            across=pixels.copy()
            across[:,1:] |= pixels[:,:-1]
            across[:,:-1] |= pixels[:,1:]
            grown=across.copy()
            grown[1:] |= across[:-1]
            grown[:-1] |= across[1:]
            grown &= region
            if np.array_equal(grown,pixels):
                break
            pixels=grown
        if pixels.sum()!=count or pixels[0].any() or pixels[-1].any() or pixels[:,[0,-1]].any():
            continue
        # Fill each column between the actual lip edges so a bright tooth or a
        # tongue whose colour matches the cheek will also be removed.
        result=np.zeros_like(marked)
        core=pixels[1:-1,1:-1]
        result[t:b,l:r]=np.maximum.accumulate(core,axis=0) & np.maximum.accumulate(core[::-1],axis=0)[::-1]
        return result
    return None


def erase_lips(frame, box):
    """Inpaint just the enclosed lip outline with a cheek-colour plane from its neighbourhood."""
    a,b,c,d=box
    pad=max(5,round((c-a)*.20))
    l,t,r,bt=max(0,a-pad),max(0,b-pad),min(frame.width,c+pad),min(frame.height,d+pad)
    src=np.asarray(frame.crop((l,t,r,bt))).astype(float)
    x,y=np.meshgrid(np.arange(l,r)-a,np.arange(t,bt)-b)
    ring=((x<0)|(y<0)|(x>=c-a)|(y>=d-b))&(src[:,:,3]>215)
    if not np.any(ring):
        return False
    skin=np.median(src[:,:,:3][ring],axis=0)
    ring &= np.abs(src[:,:,:3]-skin).max(axis=2)<32
    if ring.sum()<3:
        return False
    coords=np.stack((np.ones(x.shape),x,y),axis=2)
    coeff=np.linalg.lstsq(coords[ring],src[:,:,:3][ring],rcond=None)[0]
    fill=np.clip(coords@coeff,skin-30,skin+30)
    delta=np.max(np.abs(src[:,:,:3]-fill),axis=2)
    marked=(delta>30)&(src[:,:,3]>170)
    lip=_mouth_ink(marked,(a-l,b-t,c-l,d-t))
    if lip is None:
        return False
    mask=Image.fromarray(lip.astype('uint8')*255).filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.GaussianBlur(.65))
    # Feather onto skin only. Even a one-pixel gap between the lip and jaw is
    # enough to keep the original jaw ink and exterior alpha intact.
    weight=np.asarray(mask).copy()
    weight[(marked & ~lip) | (src[:,:,3]<215)]=0
    src[:,:,:3]=fill
    frame.paste(Image.fromarray(np.uint8(np.rint(np.clip(src,0,255)))), (l,t),Image.fromarray(weight))
    return True


def _local_mouth(image,predicted,reference_width):
    # Track dark facial ink locally between periodic full-face detections.
    cx,cy=predicted
    sx=max(25,reference_width*.95);sy=max(21,reference_width*.66)
    x0=max(0,round(cx-sx));y0=max(0,round(cy-sy))
    x1=min(image.width,math.ceil(cx+sx));y1=min(image.height,math.ceil(cy+sy))
    rgb=np.asarray(image.crop((x0,y0,x1,y1))).astype('int16')
    luma=rgb[:,:,:3]@np.array([.21,.72,.07])
    best=None
    for a,b,c,d,n in _components((luma<92)&(rgb[:,:,3]>200)):
        if a<1 or b<1 or c>=x1-x0-1 or d>=y1-y0-1:
            continue
        w,h=c-a,d-b
        if not .16*reference_width<w<1.88*reference_width or h>reference_width*.98 or n<5:
            continue
        x=(a+c)/2+x0;y=(b+d)/2+y0
        pad=3
        xx=np.array([a-pad,c+pad,(a+c)//2,(a+c)//2]).clip(0,rgb.shape[1]-1)
        yy=np.array([(b+d)//2,(b+d)//2,b-pad,d+pad]).clip(0,rgb.shape[0]-1)
        ring=rgb[yy,xx]
        if ring[:,3].min()<180 or np.max(np.ptp(ring[:,:3],axis=0))>93 or ring[:,:3].mean()<98:
            continue
        rank=math.hypot((x-cx)*1.5,y-cy)/max(reference_width,1)+.10*abs(math.log(w/reference_width))
        if best is None or rank<best[0]:
            best=(rank,(a+x0,b+y0,c+x0,d+y0))
    return best[1] if best and best[0]<.85 else None


def _detect(frame,previous,reference_width,index):
    # Fast local tracking normally suffices, but an open vowel or a moving
    # cheek can exceed its search window long before the next periodic face check.
    local=None
    if previous is not None:
        local=_local_mouth(frame,previous,reference_width)
        if local is not None and index%7:
            return local
    try:
        thumb=frame.resize((410,455),Image.Resampling.LANCZOS)
        found=tuple(n*2 for n in detect_mouth(thumb))
        x=(found[0]+found[2])/2;y=(found[1]+found[3])/2
        sensible=(CANVAS[0]*.29<x<CANVAS[0]*.71 and CANVAS[1]*.14<y<CANVAS[1]*.54)
        if sensible and (previous is None or math.hypot(x-previous[0],y-previous[1])<reference_width*.92):
            return found
    except ValueError:
        pass
    return local


def _face_regions(image, colour):
    # Compare on the upper part of the stabilized body. Skin on a moving hand can
    # match this colour too, so callers also verify face geometry and lip ink.
    upper=image.crop((0,0,image.width,round(image.height*.6)))
    upper.thumbnail((410,273),Image.Resampling.BOX)
    pixels=np.asarray(upper).astype('int16')
    mask=(np.abs(pixels[:,:,:3]-colour).max(axis=2)<44)&(pixels[:,:,3]>180)
    factor=image.width/upper.width
    return [tuple(round(v*factor) for v in (a,b,c,d))
            for a,b,c,d,n in _components(mask) if n>70 and c-a>8 and d-b>8]


def _face_reference(static, activity, scale, foot, bottom, anchor):
    # Estimate the cheek colour from opaque pixels touching the calibrated lips.
    patch=np.asarray(static.crop(tuple(activity)))
    samples=patch[:,:,:3][patch[:,:,3]>200]
    if not len(samples):
        return None
    colour=np.median(samples,axis=0).astype('int16')
    reference=_place(static,scale,foot,bottom)
    x,y=anchor
    containing=[(a,b,c,d) for a,b,c,d in _face_regions(reference,colour)
                if a<x<c and b<y<d and .36<(y-b)/(d-b)<.92]
    if not containing:
        return None
    a,b,c,d=max(containing,key=lambda r:(r[2]-r[0])*(r[3]-r[1]))
    return colour, (c-a,d-b), ((x-a)/(c-a),(y-b)/(d-b))


def _reacquire_mouth(frame, reference, width):
    if reference is None:
        return None
    colour,(ref_w,ref_h),(u,v)=reference
    candidates=set()
    for a,b,c,d in _face_regions(frame,colour):
        w,h=c-a,d-b
        if not (.57<w/ref_w<1.65 and .57<h/ref_h<1.65 and .67<(w/h)/(ref_w/ref_h)<1.55):
            continue
        # Three-quarter views in the generated performance may turn to either side.
        # Both predictions must be corroborated by an actual, isolated ink stroke.
        for fraction in (u,1-u):
            x=a+w*fraction
            y=b+h*v
            found=_local_mouth(frame,(x,y),width*w/ref_w)
            if found is None:
                continue
            l,t,r,bt=found
            if (abs((l+r)/2-x)<.14*w and abs((t+bt)/2-y)<.12*h
                    and .40*width*w/ref_w < r-l < 1.55*width*w/ref_w):
                candidates.add(found)
    # A turned head may match both projected points, but must yield just one mouth.
    return candidates.pop() if len(candidates)==1 else None


def _hand_boxes(frame,lipbox):
    from presenter_gestures import prepare_arms
    size=(273,303)
    thumb=frame.resize(size,Image.Resampling.LANCZOS)
    _,arms=prepare_arms(thumb,[v/3 for v in lipbox])
    return [[max(0,n*3) for n in item['box']] for item in arms]


def prepare_library(spec,folder,fps):
    if fps!=30:
        raise ValueError('当前逐帧表情库按 30 fps 输出。')
    sources=_sources(spec)
    digest=hashlib.sha256(('native-full-frame-v1-'+MATTE_VERSION).encode())
    hash_by_path={}
    for clip_key,path,off in sources:
        if path not in hash_by_path:
            hash_by_path[path]=hashlib.sha256(path.read_bytes()).digest()
        digest.update(hash_by_path[path]+str(off).encode()+clip_key.encode())
    cache_root=(Path(spec['cache_root']) if spec.get('cache_root') else folder)/'native-performance'
    work=cache_root/digest.hexdigest()[:16]
    receipt=work/'library.json'
    edits=_reviewed_edits(sources,hash_by_path,fps)
    if receipt.is_file():
        return work,{**json.loads(receipt.read_text()),'reviewed_frames':edits}
    work.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='build-',dir=work.parent))
    try:
        samples=[[_stance(_foreground(fr)) for fr in _frames(p,o,4)] for _,p,o in sources]
        if any(len(arr)<11 for arr in samples):
            raise ValueError('至少需要三个 3 秒的全身动作；当前素材不足 9 秒。')
        rows=[];hands=[];joins=[]
        for beat,((clip_key,path,offset),sample) in enumerate(zip(sources,samples)):
            profile=(MATTE_VERSION+'-native-full-frame-v1'+('-scale' if clip_key not in KEYS else '-anchor')).encode()
            clip_hash=hashlib.sha256(profile+hash_by_path[path]+str(offset).encode()).hexdigest()[:18]
            beat_cache=cache_root/'beats'/clip_hash
            cached=beat_cache/'geometry.json'
            if cached.exists():
                block=json.loads(cached.read_text())
                for j in range(90):
                    src=beat_cache/f'{j:02d}.png';dest=stage/f'{beat*90+j:03d}.png'
                    try: os.link(src,dest)
                    except OSError: shutil.copyfile(src,dest)
                rows.extend(block['frames']);hands.append(block['hands']);joins.append(block['join'])
                continue
            boxes=np.asarray(sample);heights=boxes[:,3]-boxes[:,1]
            scale=min(895/float(np.median(heights)), (CANVAS[0]-12)/(2*np.max(np.maximum(boxes[:,4]-boxes[:,0],boxes[:,2]-boxes[:,4]))))
            # A clip uses one body scale; the feet anchor is allowed to follow natural camera drift.
            previous=None;sample_hands=[];join={}
            rawcount=0
            for index,raw in enumerate(_frames(path,offset,fps)):
                if index>=90:
                    break
                rawcount+=1
                cut=_foreground(raw)
                left,top,right,bottom,foot=_stance(cut)
                zoom=scale
                if clip_key not in KEYS:
                    # Archive clips may cut between camera scales inside one performance beat.
                    # Stabilise those reframes but keep the small change in height of a real nod.
                    body_h=max(1,bottom-top)
                    relative=body_h/float(np.median(heights))-1
                    natural=1+.006*math.tanh(relative/.006)
                    zoom=min(895*natural/body_h,(CANVAS[0]-10)/(2*max(1,foot-left,right-foot)))
                frame=_place(cut,zoom,foot,bottom)
                # These coordinates serve only as a review crop. The native face stays untouched
                # even when its style, profile or headwear prevents a confident mouth detection.
                if index%5==0:
                    found=_detect(frame,previous,54,index)
                    if found:
                        previous=((found[0]+found[2])/2,(found[1]+found[3])/2)
                    else:
                        # Estimate the lower face on the upper silhouette, not the entire body.
                        upper=frame.getchannel('A').crop((0,0,frame.width,round(frame.height*.33)))
                        bounds=upper.point(lambda a:255 if a>160 else 0).getbbox()
                        cx=(bounds[0]+bounds[2])/2 if bounds else FEET[0]
                        top_y=bounds[1] if bounds else 0
                        cy=(top_y+.22*(FEET[1]-top_y))
                        if previous and math.hypot(previous[0]-cx,previous[1]-cy)<110:
                            cx,cy=previous
                        found=(round(cx-33),round(cy-16),round(cx+33),round(cy+16))
                    box=list(found)
                if index in (0,1,2,87,88,89):
                    # A tiny neutral-background body thumbnail is sufficient to match cuts
                    # without blending two poses or altering the native facial artwork.
                    thumb=Image.new('L',CANVAS,128)
                    thumb.paste(frame.convert('L'),(0,0),frame.getchannel('A'))
                    join[str(index)]=thumb.resize((22,24),Image.Resampling.BOX).tobytes().hex()
                if index in (0,30,60):
                    sample_hands.extend(_hand_boxes(frame,box))
                frame.save(stage/f'{beat*90+index:03d}.png',compress_level=1)
                rows.append({'mouth':box})
            if rawcount!=90:
                raise ValueError(f'{clip_key} 动作片实际只有 {rawcount} 帧，需要 90 帧。')
            # Track the envelopes of the two hands; the director sees actual movement in the final MP4.
            groups=[[r for r in sample_hands if (r[0]+r[2])/2<FEET[0]],
                    [r for r in sample_hands if (r[0]+r[2])/2>=FEET[0]]]
            hands.append([[min(r[0] for r in group),min(r[1] for r in group),max(r[2] for r in group),
                           max(r[3] for r in group)] for group in groups if group])
            joins.append(join)
            beat_cache.parent.mkdir(parents=True,exist_ok=True)
            cached_stage=Path(tempfile.mkdtemp(prefix='one-beat-',dir=beat_cache.parent))
            try:
                for j in range(90):
                    src=stage/f'{beat*90+j:03d}.png';dest=cached_stage/f'{j:02d}.png'
                    try: os.link(src,dest)
                    except OSError: shutil.copyfile(src,dest)
                (cached_stage/'geometry.json').write_text(json.dumps({'frames':rows[-90:],'hands':hands[-1],'join':join}))
                if not cached.exists():
                    try: cached_stage.rename(beat_cache)
                    except OSError:
                        if not cached.is_file(): raise
            finally:
                if cached_stage.exists():shutil.rmtree(cached_stage)
        consecutive=[[a[0],b[0]] for a in sources for b in sources if a[1]==b[1] and abs(b[2]-a[2]-3)<.001]
        data={'frames':rows,'hands':hands,'keys':[item[0] for item in sources],
              'native_joins':joins,'consecutive':consecutive,'size':list(CANVAS)}
        (stage/'library.json').write_text(json.dumps(data,separators=(',',':')))
        try:
            stage.rename(work)
        except OSError:
            if not receipt.exists():
                raise
        return work,{**data,'reviewed_frames':edits}
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def beat_map(spec,words,length):
    chosen=[]
    keys=[*KEYS,*[item['key'] for item in spec.get('additional_clips',[])]]
    requested={int(row['start_frame'])//90:row['key'] for row in spec.get('beat_plan',[]) if row.get('key') in keys}
    for index in range(math.ceil(length/NATIVE_BEAT)):
        if index<3:
            key=KEYS[index]
        elif index in requested:
            key=requested[index]
        else:
            text=' '.join(str(w.get('word') or w.get('spoken') or w.get('text','')) for w in words if index*NATIVE_BEAT/30<=w['start']<(index+1)*NATIVE_BEAT/30).lower()
            if re.search(r'\b(upgrade|add|boost|more|first|next|start|increase|top|step|tires?)\b',text):
                key='guide'
            elif re.search(r'\b(you|would|can|want|choose|power|why|much|better)\b',text):
                key='confident_open'
            else:
                key=KEYS[index%3]
            if chosen and key==chosen[-1]:
                key=KEYS[(KEYS.index(key)+1)%3]
        chosen.append(key)
    return chosen


def native_frame_map(library, beats, length):
    indexes=[library['keys'].index(key) for key in beats]
    starts=[0]*len(beats);ends=[89]*len(beats)
    # Keep genuine adjacent footage continuous. On cuts between independent takes,
    # choose the closest of three incoming/outgoing whole frames at each boundary.
    for i in range(1,len(beats)):
        if [beats[i-1],beats[i]] in library['consecutive']:
            continue
        outgoing=library['native_joins'][indexes[i-1]]
        incoming=library['native_joins'][indexes[i]]
        def thumb(data,key):
            return np.frombuffer(bytes.fromhex(data[str(key)]),dtype=np.uint8).astype('int16')
        def distance(pair):
            tail,head=pair
            return np.abs(thumb(outgoing,tail)-thumb(incoming,head)).mean()+.08*(89-tail+head)
        ends[i-1],starts[i]=min(((t,h) for t in range(87,90) for h in range(3)),key=distance)
    frames=[]
    for slot,beat in enumerate(indexes):
        first,last=starts[slot],ends[slot]
        frames.extend(beat*90+round(first+(last-first)*n/(NATIVE_BEAT-1)) for n in range(NATIVE_BEAT))
    edits=library.get('reviewed_frames',{})
    return [edits.get(f,f) for f in frames[:length]]


def render_take(lib,frame_ids,scale):
    target=lib/'takes'
    target.mkdir(exist_ok=True)
    digest=hashlib.sha256(json.dumps(['native-full-frame-v1',frame_ids,scale,MATTE_VERSION]).encode())
    key=digest.hexdigest()[:18]
    movie=target/(key+'.mov')
    if not movie.exists():
        w=max(2,round(CANVAS[0]*scale));h=max(2,round(CANVAS[1]*scale))
        with tempfile.NamedTemporaryFile(suffix='.mov',dir=target,delete=False) as temp:
            path=Path(temp.name)
        cmd=[media_tool('ffmpeg'),'-y','-nostdin','-v','error','-f','rawvideo','-pix_fmt','rgba','-video_size',
             f'{w}x{h}','-framerate','30','-i','pipe:0','-an','-c:v','qtrle','-pix_fmt','argb','-threads','1',str(path)]
        proc=subprocess.Popen(cmd,stdin=subprocess.PIPE)
        try:
            for i in frame_ids:
                with Image.open(lib/f'{i:03d}.png') as img:
                    layer=img.convert('RGBA')
                if scale!=1:
                    layer=layer.resize((w,h),Image.Resampling.LANCZOS)
                # The registration and inset resamplers can mix neighboring
                # low-coverage RGB back into the outside of the black outline.
                # Finish the matte at its actual on-screen pixel dimensions.
                layer=clean_alpha_contour(layer)
                proc.stdin.write(layer.tobytes())
            proc.stdin.close()
            if proc.wait():
                raise ValueError('透明口型动作轨编码失败。')
            os.replace(path,movie)
        finally:
            if proc.poll() is None:
                proc.kill();proc.wait()
            path.unlink(missing_ok=True)
    return movie
