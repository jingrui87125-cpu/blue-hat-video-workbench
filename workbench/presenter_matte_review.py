"""Check the exported presenter silhouette on the real film and two neutral backgrounds."""
import json
import subprocess
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
from PIL import Image, ImageDraw

from motion_edit import atomic_write
from presenter_chroma import MATTE_VERSION, rim_samples
from shotcut import media_tool


def _decode(path, frame0, offsets, fps, rect, *, track):
    x,y,w,h = rect
    select = '+'.join(f'eq(n\\,{i})' for i in offsets)
    region = f'format=rgba,scale={w}:{h}:flags=lanczos' if track else f'format=rgb24,crop={w}:{h}:{x}:{y}:exact=1'
    cmd = [media_tool('ffmpeg'),'-nostdin','-v','error','-ss',f'{frame0/fps:.9f}','-i',str(path),
           '-map','0:v:0','-an','-vf',f'select={select},{region}','-fps_mode','passthrough',
           '-frames:v',str(len(offsets)),'-threads','1','-pix_fmt','rgba' if track else 'rgb24',
           '-f','rawvideo','pipe:1']
    n = w*h*(4 if track else 3)
    with subprocess.Popen(cmd,stdout=subprocess.PIPE) as proc:
        try:
            for i in offsets:
                data = proc.stdout.read(n)
                if len(data) != n:
                    raise ValueError(f'边缘检测缺帧 {path.name} @ {(frame0+i)/fps:.3f}s')
                yield Image.frombytes('RGBA' if track else 'RGB',(w,h),data)
            if proc.wait():
                raise ValueError('边缘检测解码失败。')
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def _anatomy(rgba):
    a = rgba[:,:,3]
    ys,xs = np.nonzero(a>160)
    if not len(ys):
        raise ValueError('透明人物轨为空。')
    t,b = int(ys.min()),int(ys.max()+1)
    h = b-t
    # Locate the head along its central axis. An emphatic raised hand can
    # extend past the hair without moving the head itself.
    mid = xs[(ys>t+.17*h)&(ys<t+.30*h)]
    cx = int(np.median(mid)) if mid.size else int(np.median(xs))
    inside = (xs>=cx-.12*h)&(xs<=cx+.12*h)
    t = int(ys[inside].min()) if inside.any() else t
    return cx,t,max(1,b-t)


def _crown(rgba, cx, top, h):
    y, x = np.ogrid[:rgba.shape[0],:rgba.shape[1]]
    mask=(y>=top)&(y<top+.07*h)&(np.abs(x-cx)<.105*h)&(rgba[:,:,3]>202)
    rgb=rgba[:,:,:3]
    white=mask&(rgb.min(axis=2)>187)&((rgb.max(axis=2)-rgb.min(axis=2))<36)
    return float(white.sum()/max(1,mask.sum())), int(white.sum())


def _zones(ys,xs,cx,t,h):
    head=ys<t+.36*h
    side=(np.abs(xs-cx)<.122*h)&(~head)
    return (head,side,~(head|side))


def _inspect_frame(matte, final, ref_crown):
    rgba=np.asarray(matte); a=rgba[:,:,3]; rgb=rgba[:,:,:3]
    cx,t,h=_anatomy(rgba)
    ys,xs,ink,amin=rim_samples(matte)
    # Check how large the excess near-white contribution remains after real
    # source alpha is composited. Arithmetic is in straight sRGB, as in the edit.
    alpha=a[ys,xs]/255
    lum=rgb[ys,xs].mean(axis=1)
    excess=alpha*(lum-ink)
    zones=_zones(ys,xs,cx,t,h)
    counts=[int(np.count_nonzero(z&(excess>24))) for z in zones]
    bound=(a>=32)&(amin<74)&(a>amin)
    edge_n=int(bound.sum())
    green=(rgb[:,:,1].astype('int16')-np.maximum(rgb[:,:,0],rgb[:,:,2])>37)&bound
    # On the exported film, inspect only an ink edge with measured, nearby
    # actual backdrop. Compression is allowed; a brighter-than-background
    # neutral stroke outside dark ink calls for checking the composite.
    ey,ex=np.nonzero(bound&((rgb.max(axis=2)<114)|((rgb.min(axis=2)>130)&(rgb.max(axis=2)-rgb.min(axis=2)<36))))
    actual=np.asarray(final)
    bg=np.zeros(len(ey)); n=np.zeros(len(ey))
    for dist in (3,5):
        for dx,dy in ((0,1),(0,-1),(1,0),(-1,0)):
            xx=np.clip(ex+dx*dist,0,matte.width-1);yy=np.clip(ey+dy*dist,0,matte.height-1)
            clear=a[yy,xx]<=4
            bg+=np.where(clear,actual[yy,xx].mean(axis=1),0)
            n+=clear
    bg/=np.maximum(n,1)
    actual_l=actual[ey,ex].mean(axis=1); alpha=a[ey,ex]/255
    predicted=alpha*rgb[ey,ex].mean(axis=1)+(1-alpha)*bg
    visible=(n>=2)&(actual_l-bg>13)&(actual_l-predicted>32)&(rgb[ey,ex].max(axis=1)<114)
    final_counts=[int(np.count_nonzero(z&visible)) for z in _zones(ey,ex,cx,t,h)]
    crown,crown_pixels=_crown(rgba,cx,t,h)
    foreign=bool(ref_crown is not None and ref_crown<.018 and crown>ref_crown+.027 and crown_pixels>max(15,.00009*h*h))
    # Adaptive to the rendered host size, including small insets. One isolated
    # bright pixel cannot fail an antialiased image on an H.264 timeline.
    source_fail=sum(counts)>max(12,edge_n*.012)
    green_fail=green.sum()>max(20,edge_n*.018)
    encoded_fail=sum(final_counts)>max(16,edge_n*.016)
    result=dict(perimeter_pixels=edge_n,pale_ink_pixels=counts,green_spill_pixels=int(green.sum()),
                film_highlight_pixels=final_counts,crown_white_fraction=round(crown,4),
                crown_debris=foreign,source_fringe=bool(source_fail),encoded_fringe=bool(encoded_fail),
                green_fringe=bool(green_fail))
    # Cues for 1:1 crops. For the fingers use the extreme visible hand pixel in
    # the middle of the body; this follows both arms-down and pointing poses.
    py,px=np.nonzero((a>100)&(np.arange(matte.height)[:,None]>t+.20*h)&(np.arange(matte.height)[:,None]<t+.82*h))
    outer=np.argmax(np.abs(px-cx)) if px.size else 0
    yy=min(matte.height-1,round(t+.67*h));tx=np.flatnonzero(a[yy]>100)
    near=tx[(tx<cx)&(tx>cx-.12*h)]
    shirt=int(near[0]) if near.size else int(np.clip(cx-.08*h,0,matte.width-1))
    points=[(cx,round(t+.035*h)),(shirt,yy),(int(px[outer]),int(py[outer])) if px.size else (cx,yy)]
    return result,points


def _proof(matte,final,points):
    proof=[]
    for x,y in points:
        side=min(124,matte.width,matte.height);left=int(np.clip(x-side//2,0,matte.width-side));top=int(np.clip(y-side//2,0,matte.height-side))
        box=(left,top,left+side,top+side); cut=matte.crop(box)
        row=[final.crop(box)]
        for bg in ('#242424','#dedede'):
            tile=Image.new('RGB',(side,side),bg)
            tile.paste(cut,mask=cut.getchannel('A'));row.append(tile)
        proof.append(row)
    return proof


def resolve_matte_tracks(work,parts):
    # Older projects saved placement only in the editable timeline.
    if any('matte_track' not in p or 'matte_rect' not in p for p in parts):
        for mlt in sorted(work.parent.glob('*.mlt'),key=lambda p:len(p.name)):
            nodes={e.get('id'):e for e in ElementTree.parse(mlt).getroot()}
            for part in parts:
                key="ip_{pose:03d}_{placement}_{start}".format(**part); node=nodes.get(key)
                if node is None or 'matte_track' in part:
                    continue
                track=node.findtext("property[@name='resource']")
                geom=node.findtext("filter/property[@name='transition.rect']")
                if track and geom and (work.parent/track).is_file():
                    part.update(matte_track=track,matte_rect=[round(float(v)) for v in geom.split()[:4]])


def inspect_matte(movie,work):
    work=Path(work); plan=json.loads((work/'presenter_lips.json').read_text(encoding='utf8'))
    parts=plan['segments']; fps=plan['fps']; refs={}; samples=[]; issues=[]; examples={}
    resolve_matte_tracks(work,parts)
    for k,part in enumerate(parts):
        if 'matte_track' not in part or 'matte_rect' not in part:
            raise ValueError('人物工程缺少对应的透明轨坐标。请从时间线重新构建，再做边缘验收。')
        start,end=part['start'],part['end']
        offsets=sorted({0,end-start-1,*range(fps//2,end-start,fps)})
        ref_path=part.get('portrait_reference')
        if ref_path and ref_path not in refs:
            with Image.open(work.parent/ref_path) as portrait:
                rgba=np.asarray(portrait.convert('RGBA'));refs[ref_path]=_crown(rgba,*_anatomy(rgba))[0]
        rect=part['matte_rect']
        source=_decode(work.parent/part['matte_track'],0,offsets,fps,rect,track=True)
        film=_decode(movie,start,offsets,fps,rect,track=False)
        shot_flags=set()
        try:
            for offset,matte,final in zip(offsets,source,film):
                row,points=_inspect_frame(matte,final,refs.get(ref_path))
                row['frame']=start+offset;row['time_s']=round(row['frame']/fps,3);row['segment']=k
                samples.append(row)
                for key,label in [('source_fringe','透明轨深色轮廓邻近连续亮边'),('crown_debris','帽顶出现原人设中没有的成片白块'),
                                  ('green_fringe','透明轨外缘可见绿幕溢色'),('encoded_fringe','成片外轮廓出现高于实测底色的亮边')]:
                    if row[key] and key not in shot_flags:
                        shot_flags.add(key)
                        issues.append(dict(time_s=row['time_s'],observation=label,action='对照头顶、衣侧和手指的实片及双色底边缘证据，复查源动画和抠像后重出。'))
                third=min(2,int(3*row['frame']/max(1,plan['frame_count'])))
                score=(1000*sum(row[key] for key in ('source_fringe','green_fringe','crown_debris','encoded_fringe'))+
                       sum(row['pale_ink_pixels'])+sum(row['film_highlight_pixels'])+row['crown_white_fraction'])
                target=(0,plan['frame_count']//2,plan['frame_count']-1)[third]
                rank=(score,-abs(row['frame']-target))
                if third not in examples or rank>examples[third][0]:
                    examples[third]=(rank,row['time_s'],_proof(matte,final,points))
        finally:
            source.close();film.close()
    report=dict(verdict='revise' if issues else 'pass',matte_version=MATTE_VERSION,checked_frames=len(samples),
                segments=len(parts),regions=['head','shirt side','hands/outer silhouette'],
                cadence='first/last plus one settled frame per second of each visible presenter shot',
                backgrounds=['encoded final','dark #242424','light #dedede'],issues=issues,samples=samples)
    atomic_write(work/'presenter_edge_review.json',json.dumps(report,indent=2,ensure_ascii=False).encode())
    if examples:
        page=Image.new('RGB',(3*397,456),'#1f242a');draw=ImageDraw.Draw(page)
        for i,(_,ts,proof) in enumerate(v for _,v in sorted(examples.items())):
            x=i*397;draw.text((x+6,2),f'{ts:.2f}s    encoded  |  dark gray  |  light gray',fill='white')
            for k,row in enumerate(proof):
                y=22+k*143;draw.text((x+5,y),['Hair / hat','Shirt side','Hand / fingers'][k],fill='white')
                for j,tile in enumerate(row):page.paste(tile,(x+5+j*128,y+13))
        page.save(work/'presenter_edge_review.jpg',quality=95)
    return report
