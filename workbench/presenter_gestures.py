"""Articulate visible cartoon arms around their attachment and elbow on spoken accents."""
from collections import deque
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile

import numpy as np
from PIL import Image, ImageFilter


def _limb_paths(alpha, mouth):
    """Follow each arm's outer silhouette from its connection to the torso to the hand."""
    h, w = alpha.shape
    cx = round((mouth[0] + mouth[2]) / 2)
    cy = (mouth[1] + mouth[3]) / 2
    yy, xx = np.nonzero(alpha)
    figure_h = yy.max() - yy.min() + 1
    shoulder_y = round(cy + .10 * figure_h)
    low = max(0, round(cy - .13 * figure_h))
    high = min(h, round(cy + .46 * figure_h))
    left, right = [], []
    for y in range(h):
        arr = np.flatnonzero(np.diff(alpha[y], prepend=False, append=False)).reshape(-1,2)
        body = next(((a,b) for a,b in arr if a <= cx < b), (cx,cx))
        left.append(body[0])
        right.append(body[1])
    sides = []
    for side, edge in ((-1,left), (1,right)):
        edge = np.asarray(edge)
        # Remove very short spikes caused by an arm joining the torso or crossing the cheek.
        radius = max(2, round(.014 * figure_h))
        local = np.lib.stride_tricks.sliding_window_view(np.pad(edge,radius,mode='edge'),2*radius+1)
        core = np.percentile(local, 72 if side < 0 else 28, axis=-1)
        exterior = (np.arange(w)[None,:] - core[:,None]) * side > 1.0
        mask = alpha & exterior
        mask[:low] = False
        mask[high:] = False
        # Do not mistake disconnected hairline marks or ears above the face for a hand.
        mask[:round(cy-.02*figure_h)] &= (np.abs(np.arange(w)-cx)>.15*figure_h)
        ys, xs = np.nonzero(mask)
        if not len(xs):
            continue
        shoulder_x = core[min(max(shoulder_y,0),h-1)]
        unseen = {int(y*w+x) for y,x in zip(ys,xs)}
        best = None
        while unseen:
            seed = unseen.pop()
            group = [seed]
            q = deque([seed])
            while q:
                p = q.popleft()
                y,x = divmod(p,w)
                for ny in range(max(0,y-1),min(h,y+2)):
                    for nx in range(max(0,x-1),min(w,x+2)):
                        v = ny*w+nx
                        if v in unseen:
                            unseen.remove(v)
                            group.append(v)
                            q.append(v)
            if len(group) < figure_h*.22:
                continue
            gy,gx = np.divmod(group,w)
            root_i = np.argmin(((gy-shoulder_y)*.8)**2 + (gx-shoulder_x)**2)
            if abs(gy[root_i]-shoulder_y) > .13*figure_h:
                continue
            root = group[root_i]
            # A breadth-first trace follows a bent forearm without cutting across its elbow.
            zone = set(group)
            came = {root:None}
            q = deque([root])
            last=root
            while q:
                last=q.popleft()
                y,x=divmod(last,w)
                for ny in range(max(0,y-1),min(h,y+2)):
                    for nx in range(max(0,x-1),min(w,x+2)):
                        p=ny*w+nx
                        if p in zone and p not in came:
                            came[p]=last
                            q.append(p)
            trace=[]
            while last is not None:
                y,x=divmod(last,w)
                trace.append((x,y))
                last=came[last]
            trace.reverse()
            if len(trace)<max(7,figure_h*.075):
                continue
            # Prefer a connected, outstretched arm to a disconnected button or garment edge.
            extent=(np.max(gx)-np.min(gx)) + .3*(np.max(gy)-np.min(gy))
            rank=len(trace)+extent-.6*math.hypot(gx[root_i]-shoulder_x,gy[root_i]-shoulder_y)
            if best is None or rank>best[0]:
                best=(rank,group,trace)
        if best:
            _,group,trace=best
            mask=np.zeros((h,w),bool)
            mask.ravel()[group]=True
            sides.append(dict(mask=mask,shoulder=trace[0],elbow=trace[round((len(trace)-1)*.50)],
                              hand=trace[-1],side=side))
    return sides


def _skin_arms(image, mouth):
    """Find exposed, outlined hands and forearms even when touching a shirt or hip."""
    rgb=np.asarray(image)[:,:,:3].astype('int16')
    alpha=np.asarray(image)[:,:,3]>100
    h,w=alpha.shape
    yy,_=np.nonzero(alpha)
    figure_h=yy.max()-yy.min()+1
    a,b,c,d=mouth
    cx,cy=(a+c)/2,(b+d)/2
    if yy.max()-cy<.37*figure_h:
        return []
    lipw=max(5,c-a)
    cheeks=[]
    for px,py in [(a-.15*lipw,cy),(c+.15*lipw,cy),(cx,b-.18*lipw),(cx,d+.18*lipw)]:
        x=max(1,min(w-2,round(px)))
        y=max(1,min(h-2,round(py)))
        cheeks.append(np.median(rgb[y-1:y+2,x-1:x+2].reshape(-1,3),axis=0))
    skin_rgb=np.median(cheeks,axis=0)
    dist=np.abs(rgb-skin_rgb)
    mask=(dist.max(axis=2)<45)&(dist.mean(axis=2)<26)&alpha
    mask[:max(0,round(cy-.22*figure_h))]=False
    mask[min(h,round(cy+.48*figure_h)):]=False
    unseen=set(np.flatnonzero(mask))
    arms={}
    while unseen:
        seed=unseen.pop()
        group=[seed];q=deque([seed])
        while q:
            node=q.popleft();y,x=divmod(node,w)
            for ny,nx in ((y-1,x),(y+1,x),(y,x-1),(y,x+1)):
                point=ny*w+nx
                if 0<=nx<w and 0<=ny<h and point in unseen:
                    unseen.remove(point);group.append(point);q.append(point)
        if not figure_h**2*.0015<len(group)<figure_h**2*.09:
            continue
        ys,xs=np.divmod(group,w)
        mx,my=np.median(xs),np.median(ys)
        if (abs(mx-cx)<.073*figure_h or my<cy-.02*figure_h or my>cy+.39*figure_h
                or (ys.min()<cy<ys.max() and xs.min()<cx<xs.max())):
            continue
        side=1 if mx>cx else -1
        # The proximal end is at the sleeve, near the estimated shoulder.
        shoulder_guess=(cx+side*.105*figure_h,cy+.145*figure_h)
        root_i=np.argmin(((ys-shoulder_guess[1])*.94)**2+(xs-shoulder_guess[0])**2)
        root=group[root_i]
        zone=set(group);parent={root:None};q=deque([root]);last=root
        while q:
            last=q.popleft();y,x=divmod(last,w)
            for ny in range(max(0,y-1),min(h,y+2)):
                for nx in range(max(0,x-1),min(w,x+2)):
                    node=ny*w+nx
                    if node in zone and node not in parent:
                        parent[node]=last;q.append(node)
        trace=[]
        while last is not None:
            y,x=divmod(last,w);trace.append((x,y));last=parent[last]
        trace.reverse()
        if len(trace)<.055*figure_h:
            continue
        hand=trace[-1]; distal=trace[len(trace)*3//4]
        if abs(hand[0]-cx)<.065*figure_h:
            continue
        # Hands on hips can fold back toward the centre. Include their outer elbow.
        elbow=trace[len(trace)//2]
        key=len(group)
        if side not in arms or key>arms[side][0]:
            rad=max(4,math.sqrt(len(group))/2.0)
            arms[side]=(key,dict(shoulder=trace[0],elbow=elbow,hand=hand,side=side,
                                distal=distal,skin_radius=rad))
    return [data for _,data in arms.values()]


def _deform_skin(image, arm, angle, mouth):
    """Compact continuous warp leaves shirt, face and arm boundary attached."""
    x0,y0,x1,y1=arm['bounds']
    crop=image.crop((x0,y0,x1,y1))
    shoulder,elbow,hand=arm['canvas_points']
    radius=arm['radius']
    mw=max(4,mouth[2]-mouth[0]);mh=max(4,mouth[3]-mouth[1]);face_x=(mouth[0]+mouth[2])/2;face_y=(mouth[1]+mouth[3])/2
    def segment_distance(x,y,start,end):
        dx=end[0]-start[0];dy=end[1]-start[1]
        u=max(0,min(1,((x-start[0])*dx+(y-start[1])*dy)/max(1,dx*dx+dy*dy)))
        return math.hypot(x-start[0]-u*dx,y-start[1]-u*dy)
    def map_point(lx,ly):
        x,y=lx+x0,ly+y0
        distance=min(segment_distance(x,y,shoulder,elbow),segment_distance(x,y,elbow,hand))
        t=max(0,min(1,1-(distance-.48*radius)/(1.65*radius)))
        # Pin face pixels near the chin, even if the raised hand lies beside the face.
        if abs(x-face_x)<mw*.77 and y<face_y+max(mh*.75,mw*.66):
            t=0
        weight=t*t*(3-2*t)
        point=_rotate((x,y),shoulder,-angle*.70*weight)
        vx,vy=hand[0]-elbow[0],hand[1]-elbow[1]
        u=((point[0]-elbow[0])*vx+(point[1]-elbow[1])*vy)/max(4,vx*vx+vy*vy)
        u=max(0,min(1,(u+.17)/.68))
        px,py=_rotate(point,elbow,-angle*.70*u*u*(3-2*u)*weight)
        return px-x0,py-y0
    w,h=crop.size
    step=max(4,min(13,round(radius*.30)))
    mesh=[]
    for y in range(0,h,step):
        ey=min(h,y+step)
        for x in range(0,w,step):
            ex=min(w,x+step)
            pts=(map_point(x,y),map_point(x,ey),map_point(ex,ey),map_point(ex,y))
            mesh.append(((x,y,ex,ey),tuple(v for pair in pts for v in pair)))
    warped=crop.transform(crop.size,Image.Transform.MESH,mesh,Image.Resampling.BICUBIC)
    image.paste(warped,(x0,y0))


def _rotate(p, origin, angle):
    dx,dy=p[0]-origin[0],p[1]-origin[1]
    cs,sn=math.cos(angle),math.sin(angle)
    return origin[0]+cs*dx-sn*dy, origin[1]+sn*dx+cs*dy


def _warp_arm(source, shoulder, elbow, hand, angle):
    """Inverse mesh skinning with simultaneous shoulder lift and forearm flex."""
    w,h=source.size
    vx,vy=hand[0]-elbow[0],hand[1]-elbow[1]
    norm=max(2, vx*vx+vy*vy)
    mesh=[]
    step=max(6,round(min(w,h)/14))
    def inv(x,y):
        point=_rotate((x,y),shoulder,-angle*.59)
        u=((point[0]-elbow[0])*vx+(point[1]-elbow[1])*vy)/norm
        u=max(0.,min(1.,(u+.20)/.60))
        bend=u*u*(3-2*u)
        return _rotate(point,elbow,-angle*.79*bend)
    for y in range(0,h,step):
        ey=min(h,y+step)
        for x in range(0,w,step):
            ex=min(w,x+step)
            corners=(inv(x,y),inv(x,ey),inv(ex,ey),inv(ex,y))
            mesh.append(((x,y,ex,ey),tuple(v for pair in corners for v in pair)))
    return source.transform(source.size,Image.Transform.MESH,mesh,Image.Resampling.BICUBIC)


def prepare_arms(image, mouth):
    """Build local arm layers and shoulder/elbow/hand geometry at output pixel density."""
    w,h=image.size
    thumb=image.getchannel('A').copy()
    thumb.thumbnail((310,370), Image.Resampling.LANCZOS)
    sw,sh=thumb.size
    sx,sy=w/sw,h/sh
    local=[mouth[0]/sx,mouth[1]/sy,mouth[2]/sx,mouth[3]/sy]
    skin=_skin_arms(image.resize(thumb.size,Image.Resampling.LANCZOS),local)
    if skin:
        arms=[]
        for source in skin:
            points=[(source[k][0]*sx,source[k][1]*sy) for k in ('shoulder','elbow','hand')]
            rr=max(8,source['skin_radius']*sx*1.48)
            hx,hy=points[-1]
            pad=2.35*rr
            x0=max(0,math.floor(min(pt[0] for pt in points)-pad))
            x1=min(w,math.ceil(max(pt[0] for pt in points)+pad))
            y0=max(0,math.floor(min(pt[1] for pt in points)-pad))
            y1=min(h,math.ceil(max(pt[1] for pt in points)+pad))
            ar=dict(skin=True,side=source['side'],canvas_points=points,radius=rr,bounds=(x0,y0,x1,y1),
                    at=(x0,y0),points=[(x-x0,y-y0) for x,y in points],mouth=mouth,
                    box=[max(0,round(hx-1.5*rr)),max(0,round(hy-1.5*rr)),min(w,round(hx+1.5*rr)),min(h,round(hy+1.5*rr))])
            arms.append(ar)
        lead=min(arms,key=lambda ar:ar['canvas_points'][-1][1])
        for arm in arms:
            arm['strength']=.75 if arm is lead else .56
        return image,arms
    limbs=_limb_paths(np.asarray(thumb)>75,local)
    base=np.asarray(image).copy()
    orig=base.copy()
    arms=[]
    for arm in limbs:
        raw=Image.fromarray(arm['mask'].astype('uint8')*255)
        # Dilation recovers the anti-aliased rim lost when thresholding the small silhouette.
        cover=np.asarray(raw.filter(ImageFilter.MaxFilter(3)).resize((w,h),Image.Resampling.NEAREST))>0
        # Never detach face artwork if raised fingers approach the head.
        pixels=orig[:,:,3]
        actual=cover & (pixels>2)
        if not np.any(actual):
            continue
        yv,xv=np.nonzero(actual)
        travel=max(8,round(.08*h))
        x0=max(0,xv.min()-travel);y0=max(0,yv.min()-travel)
        x1=min(w,xv.max()+travel+1);y1=min(h,yv.max()+travel+1)
        cut=orig[y0:y1,x0:x1].copy()
        cut[:,:,3]=np.where(cover[y0:y1,x0:x1],cut[:,:,3],0)
        base[:,:,3][cover]=0
        points=[(arm[k][0]*sx-x0,arm[k][1]*sy-y0) for k in ('shoulder','elbow','hand')]
        handx,handy=points[-1][0]+x0,points[-1][1]+y0
        # Distal hand window for pixel QA, completely away from the mouth.
        rr=max(9,round(.09*h))
        handbox=[max(0,round(handx-rr)),max(0,round(handy-rr)),min(w,round(handx+rr)),min(h,round(handy+rr))]
        arms.append(dict(source=Image.fromarray(cut),at=(x0,y0),points=points,side=arm['side'],box=handbox))
    if not arms:
        return image, []
    # For a single hand gesture, make the opposite relaxed arm move more subtly.
    best=min(arms,key=lambda a:a['at'][1]+a['points'][-1][1])
    for arm in arms:
        arm['strength']=1 if arm is best else .67
    return Image.fromarray(base),arms


def _poses(base, arms, levels):
    snapshots={}
    for level in levels:
        im=base.copy()
        for arm in arms:
            if arm.get('skin'):
                if level:
                    angle=math.radians(-arm['side']*arm['strength']*level*2.9)
                    _deform_skin(im,arm,angle,arm['mouth'])
                continue
            if level:
                angle=math.radians(-arm['side']*arm['strength']*level*2.9)
                layer=_warp_arm(arm['source'],*arm['points'],angle)
            else:
                layer=arm['source']
            im.alpha_composite(layer,arm['at'])
        snapshots[level]=im
    return snapshots


def gestures(words, start, end, fps):
    """Select spaced content words and make one preparatory lift, hold, and release."""
    events=[];levels=np.zeros(end-start,dtype='int8')
    candidates=[w for w in words if start<=round(w['start']*fps)<end]
    group=start
    while group<end-8:
        near=[w for w in candidates if group<=round(w['start']*fps)<min(end,group+round(1.55*fps))]
        if not near:
            group+=round(.6*fps)
            continue
        def strength(w):
            token=str(w.get('spoken') or w.get('word') or w.get('text','')).lower()
            weak=token in {'a','the','an','if','of','on','in','to','is','it','and','you','your','this','that','so','but','for','at','was','with','some'}
            return (0 if weak else 1,min(.45,w['end']-w['start']) + min(8,len(token))*.028)
        accent=max(near,key=strength)
        peak=round((accent['start']*.75+accent['end']*.25)*fps)
        a=max(group,peak-round(.26*fps));b=min(end,peak+round(.65*fps))
        peak=min(max(peak,a+3),b-3)
        if b-a>=9 and peak>a:
            event=dict(start=a,peak=peak,end=b,word=accent.get('word',accent.get('spoken','')))
            events.append(event)
            span=b-peak
            xx=[a-1,a+(peak-a)*.18,peak,peak+span*.34,b-1]
            vals=[0,-1,6,5,0]
            for k in range(a,b):
                levels[k-start]=round(float(np.interp(k,xx,vals)))
        group=max(group+round(1.45*fps),b+round(.85*fps))
    return levels.tolist(),events


def render_gesture_clip(folder, meta, states, levels, fps, size):
    """Combine local lip plates with articulated arms as a lossless editable alpha take."""
    from shotcut import media_tool
    from presenter_chroma import clean_alpha_contour
    work=folder/'gesture'
    work.mkdir(exist_ok=True)
    digest=hashlib.sha256(json.dumps(['10-final-ink',states,levels,fps,size]).encode()).hexdigest()[:18]
    movie=work/(digest+'.mov')
    info=movie.with_suffix('.json')
    if movie.is_file() and info.is_file():
        return movie,json.loads(info.read_text())
    w,h=size
    width,height=meta['size']
    resize=lambda r:[math.floor(r[0]*w/width),math.floor(r[1]*h/height),math.ceil(r[2]*w/width),math.ceil(r[3]*h/height)]
    mouth=resize(meta['activity'])
    used=set(states)
    layers={}
    for state in used|{'rest'}:
        with Image.open(folder/(state+'.png')) as portrait:
            im=portrait.convert('RGBA').resize(size,Image.Resampling.LANCZOS)
            layers[state]=im.crop(tuple(mouth))
            if state=='rest':
                rest=im
    base,arms=prepare_arms(rest,mouth)
    plates={level:clean_alpha_contour(im) for level,im in _poses(base,arms,set(levels)).items()}
    with tempfile.NamedTemporaryFile(suffix='.mov',dir=work,delete=False) as tmp:
        name=tmp.name
    # qtrle encodes transparency and delta frames for a lightweight portable layer.
    args=[media_tool('ffmpeg'),'-y','-nostdin','-v','error','-f','rawvideo','-pix_fmt','rgba',
          '-video_size',f'{w}x{h}','-framerate',str(fps),'-i','pipe:0','-an','-c:v','qtrle',
          '-pix_fmt','argb','-threads','1',name]
    proc=subprocess.Popen(args,stdin=subprocess.PIPE,stderr=subprocess.PIPE)
    last=None
    try:
        for state,level in zip(states,levels):
            if last!=(state,level):
                im=plates[level].copy()
                im.paste(layers[state],tuple(mouth[:2]))
                buf=im.tobytes()
                last=(state,level)
            proc.stdin.write(buf)
        proc.stdin.close()
        errors=proc.stderr.read().decode(errors='replace')
        if proc.wait():
            raise RuntimeError('生成透明人物动作片段失败。'+errors[-400:])
        os.replace(name,movie)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        Path(name).unlink(missing_ok=True)
    boxes=[a['box'] for a in arms]
    with tempfile.NamedTemporaryFile('w',dir=work,delete=False,encoding='utf8') as tmp:
        json.dump(boxes,tmp)
        name=tmp.name
    os.replace(name,info)
    return movie,boxes
