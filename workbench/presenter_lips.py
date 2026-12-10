"""Animate a still cartoon portrait using only its mouth and the final narration stem."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image, ImageDraw, ImageFilter


SHAPES = ('rest', 'small', 'wide', 'open', 'round')
RIG_VERSION = '1'


def _components(mask):
    """Bounding boxes of 8-connected ink, computed on a small portrait preview."""
    parents = []
    bounds = []
    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i
    previous = []
    for y, row in enumerate(mask):
        edges = np.flatnonzero(np.diff(row, prepend=False, append=False))
        current = []
        j = 0
        for left, right in edges.reshape(-1, 2):
            left, right = int(left), int(right)
            while j < len(previous) and previous[j][1] < left:
                j += 1
            i = len(parents)
            parents.append(i)
            bounds.append((left, y, right, y+1, right-left))
            for lo, hi, other in previous[j:]:
                if lo > right:
                    break
                origin = root(other)
                parents[origin] = i
            current.append((left, right, i))
        previous = current
    groups = {}
    for i, (a,b,c,d,n) in enumerate(bounds):
        k = root(i)
        if k not in groups:
            groups[k] = [a,b,c,d,n]
        else:
            box = groups[k]
            box[:] = min(a,box[0]),min(b,box[1]),max(c,box[2]),max(d,box[3]),n+box[4]
    return groups.values()


def detect_mouth(image):
    """Return the mouth's ink bounds in the prepared portrait. Reject an ambiguous face."""
    rgba = image.convert('RGBA')
    thumb = rgba.copy()
    thumb.thumbnail((500,600),Image.Resampling.LANCZOS)
    pixels = np.asarray(thumb)
    w,h = thumb.size
    visible = thumb.getchannel('A').point(lambda a: 255 if a>=128 else 0).getbbox()
    if not visible:
        raise ValueError('人物图内没有可见的脸部。')
    x0,y0,x1,y1 = visible
    silhouette_h = y1-y0
    # Isolate the facial linework without making an assumption about skin colour.
    rgb = pixels[:,:,:3].astype(float)
    luminance = rgb @ np.array([.2126,.7152,.0722])
    ink = (luminance < 85) & (pixels[:,:,3] > 180)
    ink[math.ceil(y0+.86*silhouette_h):] = False
    marks = []
    for a,b,c,d,n in _components(ink):
        ww,hh = c-a,d-b
        if n>=3 and 1<=ww<=.32*w and hh<=.17*silhouette_h and (n/(ww*hh))>.14:
            marks.append((a,b,c,d,(a+c)/2,(b+d)/2,ww,hh))
    eyes=[p for p in marks if p[5] < y0+.67*silhouette_h and .23 <= p[6]/p[7] <= 5.5]
    candidates = {}
    for left in eyes:
        la,lb,lc,ld,lx,ly,lw,lh = left
        for right in eyes:
            rx,ry,rw,rh = right[4:]
            gap = rx-lx
            if not max(6,.028*silhouette_h,1.5*max(lw,rw)) <= gap <= .54*(x1-x0):
                continue
            if abs(ry-ly)>max(2,.13*gap) or not .45 < lw/rw < 2.2 or not .44 < lh/rh < 2.3:
                continue
            mid=(lx+rx)/2
            ey=(ly+ry)/2
            for a,b,c,d,mx,my,ww,hh in marks:
                drop=(my-ey)/gap
                if not .36 < drop < 1.55 or not .21 <= ww/gap <= 1.9 or abs(mx-mid)>.32*gap or hh>gap*.97:
                    continue
                if ww/hh < .85 or my > y0+silhouette_h*.84:
                    continue
                # Neighbouring cheek pixels should agree and enclose the mouth on all sides.
                pad=max(2, round(.10*gap))
                xx=np.array([a-pad,c+pad,int(mx),int(mx)]).clip(0,w-1)
                yy=np.array([int(my),int(my),b-pad,d+pad]).clip(0,h-1)
                rim=rgb[yy,xx]
                if pixels[yy,xx,3].min()<190 or np.max(np.ptp(rim,axis=0))>74:
                    continue
                score=(abs(mx-mid)/gap*3+abs(ry-ly)/gap*3 + abs(drop-.85)*.57
                       +abs(np.log(lw/rw))*.30+abs(np.log(lh/rh))*.22
                       +abs(mid-(x1+x0)/2)/max(x1-x0,1)*.43
                       +abs(ey-y0)/silhouette_h*.16 + max(0,(lw+rw)/(2*gap)-.37)
                       + max(0,.8-ww/max(lw,rw))*.5)
                # Matching small dark eyes score above eyebrow pairs and garment strokes.
                score += max(0,(lw+rw)/(lh+rh)-2.0)*.10
                key=(a,b,c,d)
                candidates[key]=min(candidates.get(key,float('inf')),score)
    ordered=sorted(candidates,key=candidates.get)
    if not ordered or candidates[ordered[0]]>1.23 or (len(ordered)>1 and candidates[ordered[1]]-candidates[ordered[0]]<.045):
        raise ValueError('无法可靠识别嘴的位置，请在工作台的人物图上框选嘴部后重试。')
    a,b,c,d=ordered[0]
    # Extend beyond the sampled dark outline to capture anti-aliasing on light skin.
    return (max(0,math.floor((a-.7)*rgba.width/w)),max(0,math.floor((b-.7)*rgba.height/h)),
            min(rgba.width,math.ceil((c+.7)*rgba.width/w)),min(rgba.height,math.ceil((d+.7)*rgba.height/h)))


def _normalized_box(size, value):
    if not isinstance(value,(list,tuple)) or len(value)!=4:
        raise ValueError('嘴部校准需提供四个归一化边界。')
    a,b,c,d=map(float,value)
    if not (0<=a<c<=1 and 0<=b<d<=1):
        raise ValueError('嘴部校准范围超出人物图。')
    return (math.floor(a*size[0]),math.floor(b*size[1]),math.ceil(c*size[0]),math.ceil(d*size[1]))


def _mouth_sprites(image, bbox, isolated=None):
    """Warp the supplied artist's actual lip artwork against a reconstructed local cheek."""
    a,b,c,d=bbox
    w,h=c-a,d-b
    if min(w,h)<2:
        raise ValueError('嘴部区域太小，无法生成可辨别的嘴型。')
    pad=max(2,round(min(w,h)*.13))
    x1,y1,x2,y2=max(0,a-pad),max(0,b-pad),min(image.width,c+pad),min(image.height,d+pad)
    if x2-x1 < 4 or y2-y1 < 4:
        raise ValueError('嘴部区域太靠近图边。')
    source=np.asarray(image.crop((x1,y1,x2,y2))).astype(float)
    H,W=source.shape[:2]
    fx=np.linspace(0,1,W)[None,:,None];fy=np.linspace(0,1,H)[:,None,None]
    horizontal=source[:,0:1,:]*(1-fx)+source[:,-1:,:]*fx
    vertical=source[:1,:,:]*(1-fy)+source[-1:,:,:]*fy
    # Weight the nearest intact pixels most, preserving gradients and the RGBA perimeter.
    dx=np.minimum(fx,1-fx)*W;dy=np.minimum(fy,1-fy)*H
    clean=(horizontal*(dy+.01)+vertical*(dx+.01))/(dx+dy+.02)
    delta=np.max(np.abs(source[:,:,:3]-clean[:,:,:3]),axis=2)
    alpha=np.clip((delta-4)/20,0,1)*source[:,:,3]/255
    cut=source.copy();cut[:,:,3]=alpha*255
    # Only replace the original mouth ink; skin and transparency outside it stay identical.
    neutral=image.copy()
    neutral.paste(Image.fromarray(np.uint8(clean.clip(0,255)), 'RGBA'),(x1,y1),Image.fromarray(np.uint8(alpha*255),'L'))
    original=(Image.fromarray(np.uint8(cut.clip(0,255)),'RGBA') if isolated is None
              else isolated.crop((x1,y1,x2,y2)))
    ink=source[:,:,:3].reshape(-1,3);luma=ink@np.array([.21,.72,.07]);line_color=tuple(np.percentile(ink[luma<=max(40,np.percentile(luma,12))],30,axis=0).astype(int))+(255,)
    cx=(a+c)/2;cy=(b+d)/2
    specs={'small':(.79,.49), 'wide':(1.03,.69), 'open':(.95,1.16), 'round':(.63,1.26)}
    if h>w*.61:
        specs.update(wide=(1.52,.86),open=(1.28,1.40),round=(.91,1.22))
    sizes={key:(max(3,round(W*sx)),max(3,round(H*sy))) for key,(sx,sy) in specs.items()}
    if h<w*.22:
        # Draw an open interior for source drawings that consist of a single closed stroke.
        sizes.update(open=(round(W*.77),max(7,round(w*.47))),round=(round(W*.49),max(6,round(w*.51))))
    variants={};activity=[x1,y1,x2,y2]
    lip_width=max(3,round(w*.81)); rest_h=max(3,round(w*.11));scale=3
    line=Image.new('RGBA',(lip_width*scale,rest_h*scale))
    lm=ImageDraw.Draw(line);lw=max(2,round(min(h*.23,w*.056)*scale));lw=min(lw,rest_h*scale-1)
    pos=[]
    for x in np.linspace(lw/2,line.width-1-lw/2,48):
        u=(x-lw/2)/max(1,line.width-1-lw)
        pos.append((x,(rest_h*scale-lw)*(.20+.55*math.sin(math.pi*u))+lw/2))
    lm.line(pos,fill=line_color,width=lw,joint='curve');line=line.resize((lip_width,rest_h),Image.Resampling.LANCZOS)
    for key in SHAPES:
        if key=='rest':
            sprite=line
        else:
            size=sizes[key]; sprite=original.resize(size,Image.Resampling.LANCZOS)
            if h<w*.22 and key in ('open','round'):
                sprite=Image.new('RGBA',(size[0]*3,size[1]*3));g=ImageDraw.Draw(sprite);g.ellipse((1,1,sprite.width-2,sprite.height-2),fill=line_color);g.ellipse((sprite.width*.22,sprite.height*.62,sprite.width*.78,sprite.height*.85),fill=(142,73,72,255));sprite=sprite.resize(size,Image.Resampling.LANCZOS)
        x=int(round(cx-sprite.width/2));y=int(round(cy-sprite.height*.47))
        dst=neutral.copy() if isolated is None else Image.new('RGBA',image.size)
        dst.alpha_composite(sprite,(x,y));variants[key]=dst
        activity=[min(activity[0],x),min(activity[1],y),max(activity[2],x+sprite.width),max(activity[3],y+sprite.height)]
    return variants,activity


def performance_plates(portrait, rig, frame_box):
    """Copy lips and teeth, never the still portrait's nose, cheeks, or jaw, onto a moving face."""
    image=Image.open(portrait).convert('RGBA')
    a,b,c,d=rig['bbox']
    crop=image.crop((a,b,c,d))
    arr=np.asarray(crop)
    lum=arr[:,:,:3]@np.array([.21,.72,.07])
    visible=arr[:,:,3]>150
    if not visible.any():
        raise ValueError('校准嘴框内没有可见的口唇。')
    threshold=np.percentile(lum[visible],72)*.76
    ink=(lum<threshold)&visible
    w,h=crop.size
    marks=[m for m in _components(ink) if m[2]-m[0]>=.22*w and m[4]>=3]
    if not marks:
        raise ValueError('校准嘴框内没有辨识到口唇轮廓，请重新框住两侧嘴角。')
    def score(mark):
        l,t,r,bt,n=mark
        return n/(1+2*abs((l+r)/w-1)+abs((t+bt)/h-1))
    l,t,r,bt,_=max(marks,key=score)
    # Fill between both sides of the lip outline to preserve the artist's teeth and tongue.
    selected=ink[t:bt,l:r].copy()
    for column in selected.T:
        points=np.flatnonzero(column)
        if len(points):
            column[points[0]:points[-1]+1]=True
    mask=Image.new('L',image.size)
    mask.paste(Image.fromarray(selected.astype('uint8')*255),(a+l,b+t))
    mask=mask.filter(ImageFilter.GaussianBlur(.5))
    isolated=image.copy()
    isolated.putalpha(Image.fromarray(np.minimum(np.asarray(mask),np.asarray(image.getchannel('A')))))
    bbox=(a+l,b+t,a+r,b+bt)
    variants,_=_mouth_sprites(image,bbox,isolated=isolated)
    # Recenter this smaller, ink-only artwork on the lip center tracked in each action frame.
    x0,y0,x1,y1=rig['activity']
    plate_size=(frame_box[2]-frame_box[0],frame_box[3]-frame_box[1])
    cx,cy=(bbox[0]+bbox[2])/2,(bbox[1]+bbox[3])/2
    x,y=round(cx-(x1-x0)/2),round(cy-(y1-y0)/2)
    plates={k:v.crop((x,y,x+x1-x0,y+y1-y0)).resize(plate_size,Image.Resampling.LANCZOS) for k,v in variants.items()}
    union=np.maximum.reduce([np.asarray(v.getchannel('A')) for v in plates.values()])
    envelope=Image.fromarray((union>20).astype('uint8')*255).getbbox()
    return plates,envelope


def resting_region(plate, envelope):
    """Resting lip, including both corners and room for them to open, in the stabilized mouth ROI."""
    a,b,c,d=plate.getchannel('A').point(lambda alpha: 255 if alpha>20 else 0).getbbox()
    margin=max(2,round((c-a)*.1))
    x,y,r,bt=envelope
    return [max(0,(a-margin-x)/(r-x)),max(0,(b-margin-y)/(bt-y)),
            min(1,(c+margin-x)/(r-x)),min(1,(d+margin-y)/(bt-y))]


def rig_portrait(path, target, normalized=None):
    from presenter_chroma import MATTE_VERSION, clean_alpha_contour
    path=Path(path)
    digest=hashlib.sha256(path.read_bytes()+json.dumps([RIG_VERSION,MATTE_VERSION,normalized],sort_keys=True).encode()).hexdigest()[:20]
    folder=Path(target)/digest;info=folder/'rig.json'
    if info.is_file() and all((folder/(s+'.png')).is_file() for s in SHAPES):
        return folder,json.loads(info.read_text(encoding='utf8'))
    with Image.open(path) as original:
        image=clean_alpha_contour(original,inset=False)
    try:
        bounds=_normalized_box(image.size,normalized) if normalized is not None else detect_mouth(image)
    except ValueError as exc:
        raise ValueError(f'{path.name}：{exc}') from exc
    imgs,activity=_mouth_sprites(image,bounds)
    folder.mkdir(exist_ok=True,parents=True)
    for name,im in imgs.items():
        with tempfile.NamedTemporaryFile(dir=folder,delete=False) as temp:
            im.save(temp,'PNG');tempname=temp.name
        os.replace(tempname,folder/(name+'.png'))
    data={'size':list(image.size),'bbox':list(bounds),'activity':activity}
    with tempfile.NamedTemporaryFile('w',dir=folder,delete=False,encoding='utf8') as temp:
        json.dump(data,temp);tempname=temp.name
    os.replace(tempname,info)
    return folder,data


def _speech_phones(raw, words, *, model_dir=None):
    """Acoustic word/phone alignment in short chunks, independently of caption spelling."""
    from align_words import decoder_and_pronunciations
    if not words:
        return []
    if os.name == 'nt' and model_dir is None:
        try:
            from pocketsphinx import get_model_path
        except ImportError:
            return []
        model_path = Path(get_model_path())
        if not str(model_path).isascii():
            # One worker per narration keeps models readable by the native Windows
            # library without changing the workbench's cwd for concurrent jobs.
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), '--relative-phones'],
                cwd=model_path, input=json.dumps(words).encode('ascii')+b'\n'+raw,
                stdout=subprocess.PIPE, check=True)
            return [tuple(phone) for phone in json.loads(result.stdout)]
    phones=[]; index=0
    while index<len(words):
        end=index+1
        while (end<len(words) and words[end].get('scene')==words[index].get('scene') and
               words[end]['end']-words[index]['start']<12.0):
            end+=1
        section=words[index:end];index=end
        if not all('spoken' in item for item in section):
            section=[{**item,'spoken':item.get('spoken') or item.get('word') or item['text']} for item in section]
        lo=max(0,math.floor((section[0]['start']-.045)*16000));hi=min(len(raw)//2,math.ceil((section[-1]['end']+.045)*16000));clip=raw[lo*2:hi*2]
        if not clip:
            continue
        try:
            decoder,aliases,_=decoder_and_pronunciations(section,model_dir)
            decoder.set_align_text(' '.join(aliases))
            decoder.start_utt();decoder.process_raw(clip,False,True);decoder.end_utt()
            hypothesis=[re.sub(r'\(\d+\)$','',seg.word) for seg in (decoder.seg() or ()) if seg.word.startswith('w')]
            if hypothesis!=aliases:
                continue
            decoder.set_alignment()
            decoder.start_utt();decoder.process_raw(clip,False,True);decoder.end_utt()
            alignment=decoder.get_alignment()
            # Entries wrap C iterators and must be consumed while the parent is live.
            for entry in alignment:
                for phone in entry:
                    if phone.duration:
                        phones.append((lo/16000+phone.start/100,lo/16000+(phone.start+phone.duration)/100,phone.name))
        except (RuntimeError,ValueError,ImportError):
            # On a host without the optional English acoustic model, or for an
            # unfamiliar pronunciation, use the actual waveform and word bounds.
            continue
    return phones


def mouth_timing(narration, words, length, fps):
    from shotcut import media_tool
    raw=subprocess.check_output([media_tool('ffmpeg'),'-nostdin','-v','error','-i',str(narration),'-map','0:a:0','-ac','1','-ar','16000','-f','s16le','pipe:1'])
    pcm=np.frombuffer(raw,'<i2').astype(float)/32768
    rms=[]; brightness=[]
    for i in range(length):
        center=round((i+.5)*16000/fps);clip=pcm[max(0,center-200):center+200]
        if len(clip)<20:
            rms.append(0.0);brightness.append(0.0);continue
        rms.append(np.sqrt(np.mean(clip*clip)))
        spectral=np.abs(np.fft.rfft(clip*np.hanning(len(clip)),n=512))**2
        brightness.append(spectral[38:115].sum()/max(1.e-12,spectral[4:115].sum()))
    db=20*np.log10(np.maximum(rms,1.e-7));floor=max(-54.0,min(-34.,float(np.percentile(db,85))-32.))
    inside=np.zeros(length,dtype=bool)
    for word in words:
        lo=max(0,round(word['start']*fps));hi=min(length,round(word['end']*fps))
        inside[lo:hi]=True
    voiced=(db>floor)&inside
    phones=_speech_phones(raw,words)
    pframe=['']*length
    for begin,end,phone in phones:
        for frame in range(max(0,round(begin*fps)),min(length,round(end*fps))):
            pframe[frame]=phone
    # Use articulation to distinguish bilabial closures from rounded/wide vowels.
    states=[]; ref=float(np.percentile(db[voiced],70)) if np.any(voiced) else -18.
    for i,(sound,ph) in enumerate(zip(voiced,pframe)):
        if not sound or ph in ('SIL','M','P','B'):
            state='rest'
        elif ph in ('OW','OY','UH','UW','W','R','ER'):
            state='round'
        elif ph in ('IY','IH','EY','EH','Y','S','Z'):
            state='wide'
        elif ph in ('AA','AO','AW','AE','AY','AH'):
            state='open' if db[i]>ref-10 else 'small'
        elif ph or db[i]<ref-11:
            state='small'
        elif brightness[i]>.42:
            state='wide'
        elif brightness[i]<.13 and db[i]>ref-4:
            state='round'
        else:
            state='open'
        states.append(state)
    # A one-frame flurry between two equal mouth shapes reads as a rendering glitch.
    original=states.copy()
    for i in range(1,length-1):
        if voiced[i] and original[i]!='rest' and original[i-1]==original[i+1]:
            states[i]=original[i-1]
    return states,voiced.tolist(),len(phones)


def build_presenter(base, presentation, narration, words, length, fps, scenes, timed, file_node, affine, rows):
    """Populate the editable host track, recording its rendered mouth bounds for final QA."""
    from workbench_layers import portrait_rect
    from presenter_gestures import gestures,render_gesture_clip
    speech=[{**word,'start':word['start_frame']/fps if 'start_frame' in word else word['start'],
             'end':word['end_frame']/fps if 'end_frame' in word else word['end']}
            for word in words if str(word.get('spoken') or word.get('word') or word.get('text') or '').strip()]
    target=base/'媒体'/'人物口型'
    portraits=presentation['portraits'];boxes=presentation.get('mouth_boxes') or []
    rigs={};segments=[];pose_index=0;previous_visual=None
    performance=presentation.get('performance')
    if performance:
        from presenter_performance import prepare_library,beat_map,native_frame_map,render_take,CANVAS,NATIVE_BEAT
        lib,library=prepare_library(performance,target,fps)
        beats=beat_map(performance,speech,length)
        timeline=native_frame_map(library,beats,length)
    else:
        states,voiced,phone_count=mouth_timing(narration,speech,length,fps)
    for sc in sorted(scenes,key=lambda s:timed(s,'start')):
        if sc.get('fullscreen') and not sc.get('presenter_inset'):
            continue
        first=max(0,timed(sc,'start'));stop=min(length,timed(sc,'end'))
        if stop<=first:
            continue
        placement='inset' if sc.get('fullscreen') else 'parts' if sc.get('parts_inset') else 'main'
        visual=sc.get('visual','')
        if previous_visual is not None and visual!=previous_visual:
            pose_index+=1
        previous_visual=visual;i=pose_index%len(portraits)
        if performance:
            i=0
            scale=1 if placement=='main' else .53
            rw,rh=(round(v*scale) for v in CANVAS)
            x=(760 if placement=='parts' else 540)-rw//2
            y=(1900 if placement=='main' else 1878)-rh
            rect=(x,y,rw,rh)
            frame_ids=timeline[first:stop]
            movie=render_take(lib,frame_ids,scale)
            def position(box):
                a,b,c,d=box
                return [math.floor(x+a*scale),math.floor(y+b*scale),math.ceil(x+c*scale),math.ceil(y+d*scale)]
            boxes_here=[position(library['frames'][f]['mouth']) for f in frame_ids]
            hs=[position(box) for beat in sorted({f//90 for f in frame_ids}) for box in library['hands'][beat]]
            hand_events=[]
            for n in range(first//NATIVE_BEAT,(stop-1)//NATIVE_BEAT+1):
                beat_id=library['keys'].index(beats[n])
                st,en=max(first,n*NATIVE_BEAT),min(stop,(n+1)*NATIVE_BEAT)
                # The hand audit compares the emitted native alpha and the actual output
                # at these exact time pairs, including trimmed or accelerated source frames.
                motion=[dict(start=f,end=min(f+9,en-1)) for f in range(st,en-1,9)]
                hand_events.append(dict(start=st,peak=(st+en-1)//2,end=en,key=beats[n],beat_index=n,
                    rects=[position(r) for r in library['hands'][beat_id]],motion_samples=motion))
            bounds=[min(v[0] for v in boxes_here),min(v[1] for v in boxes_here),
                    max(v[2] for v in boxes_here),max(v[3] for v in boxes_here)]
            segments.append(dict(start=first,end=stop,pose=i,placement=placement,rect=bounds,
                                 mouth_rects=boxes_here,hand_rects=hs,hand_events=hand_events,
                                 performance=True,source_frames=frame_ids))
        else:
            if i not in rigs:
                rigs[i]=rig_portrait(portraits[i],target,boxes[i] if i<len(boxes) else None)
            folder,meta=rigs[i];width,height=meta['size']
            rect=portrait_rect((width,height),placement);x,y,rw,rh=rect;a,b,c,d=meta['activity']
            segments.append({'start':first,'end':stop,'pose':i,'placement':placement,'rect':[
                math.floor(x+a*rw/width),math.floor(y+b*rh/height),math.ceil(x+c*rw/width),math.ceil(y+d*rh/height)]})
            levels,events=gestures(speech,first,stop,fps)
            movie,hand_boxes=render_gesture_clip(folder,meta,states[first:stop],levels,fps,(rw,rh))
            segments[-1]['hand_rects']=[[int(x+l),int(y+t),int(x+r),int(y+b)] for l,t,r,b in hand_boxes]
            segments[-1]['hand_events']=events if hand_boxes else []
            segments[-1]['hand_levels']=levels if hand_boxes else [0]*(stop-first)
        segments[-1]['matte_track']=os.path.relpath(movie,base)
        segments[-1]['matte_rect']=list(map(round,rect))
        segments[-1]['portrait_reference']=os.path.relpath(portraits[i],base)
        code=f'ip_{i:03d}_{placement}_{first}'
        track_name='原画口型与表演' if performance else '随声口型与手势'
        node=file_node(code,movie,stop-first,'video',f'{Path(portraits[i]).stem} · {track_name}')
        affine(node,'affine',{'shotcut:filter':'affineSizePosition','transition.rect':' '.join(map(str,(*rect,1))),
               'transition.fill':1,'transition.distort':1,'transition.halign':'center','transition.valign':'middle'},0,stop-first-1)
        rows[1 if placement=='main' else 14].append((first,stop,code,0))
    report={'version':2,'fps':fps,'frame_count':length,'segments':segments}
    if performance:
        report.update(mouth_mode='native',action_speed=90/NATIVE_BEAT)
    else:
        report.update(mouth_mode='voice_driven',states=states,voiced=voiced,phone_count=phone_count)
    work=base/'work';work.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile('w',dir=work,encoding='utf8',delete=False) as temp:
        json.dump(report,temp,separators=(',',':'));name=temp.name
    os.replace(name,work/'presenter_lips.json')

if __name__ == '__main__' and sys.argv[1:] == ['--relative-phones']:
    source = sys.stdin.buffer
    words = json.loads(source.readline())
    print(json.dumps(_speech_phones(source.read(), words, model_dir='.')))
