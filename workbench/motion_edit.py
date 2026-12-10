"""Finish the series' 1080 × 1920 Shotcut timelines using reference-frame measurements."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from functools import lru_cache
import argparse
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET

from PIL import Image
from frame_guides import ACTION, PICTURE_BOTTOM, TEXT, TEXT_WIDTH
from motion_style import STILLS, padded_rect, render_motion, source_size
from shotcut import caption_measure_font, media_tool

VERSION = 1
DIAGRAM = re.compile(r'diagram|schematic|cutaway|x[-_]?ray|pressure|intercooler|avs|_rwd|_chassis|flow|callout|透视|缸压|压力|示意|中冷|流向|气流|箭头|连线|连接线|驱动力|底盘|双喷射|辅助供油|分层累加|剖面', re.I)
VEHICLE = re.compile(r'vehicle_|front.studio|front.quarter|opening_|_car_|整车|主车|车身|棚拍|原厂外观|原厂悬架高度|定制功率结果|stock bodywork', re.I)
GROUP = re.compile(r'_pair|parts_|accumul|排气歧管|两颗|双涡轮逐件|逐件|部件组|成组|并排|成套|并列|网格', re.I)


def prop(node, name, default=''):
    return node.findtext(f"property[@name='{name}']", default)


def assign(node, name, value):
    element = node.find(f"property[@name='{name}']")
    if element is None:
        element = ET.Element('property', name=name)
        node.insert(0, element)
    element.text = str(value)


def picture_role(text):
    if DIAGRAM.search(text):
        return 'diagram'
    if GROUP.search(text):
        return 'group'
    return 'car' if VEHICLE.search(text) else 'part'


def positions(value):
    rows = []
    for item in value.split(';'):
        key, sep, coords = item.rpartition('=')
        rect = [float(n) for n in coords.split()]
        if len(rect) != 5:
            raise ValueError('Unsupported Shotcut size/position: ' + value)
        rows.append((key + sep, rect))
    return rows


def encode(rows):
    return ';'.join(key + ' '.join(f'{n:.4f}'.rstrip('0').rstrip('.') for n in box) for key, box in rows)


def visible_pixels(path, start, stop):
    w,h = source_size(path)
    if path.suffix.lower() in STILLS:
        with Image.open(path) as im:
            box = im.convert('RGBA').getchannel('A').point(lambda a: 255 if a >= 25 else 0).getbbox()
        return box or (0,0,w,h)
    # Sample exposed artwork, excluding a title's initial blank/reveal frames.
    out_w = min(384,w)
    out_h = max(1,round(out_w*h/w))
    boxes = []
    for f in sorted(set((start + (stop-start)*2//3, max(start,stop-2)))):
        raw = subprocess.check_output([media_tool('ffmpeg'),'-nostdin','-loglevel','error','-ss',f'{f/30:.8f}',
            '-i',str(path),'-an','-vf',f'format=rgba,alphaextract,scale={out_w}:{out_h}:flags=area',
            '-frames:v','1','-pix_fmt','gray','-f','rawvideo','-'])
        if len(raw) == out_w*out_h:
            box = Image.frombytes('L',(out_w,out_h),raw).point(lambda a: 255 if a>=25 else 0).getbbox()
            if box:
                boxes.append(box)
    if not boxes:
        return (0,0,w,h)
    return (min(b[0] for b in boxes)*w/out_w,min(b[1] for b in boxes)*h/out_h,
            max(b[2] for b in boxes)*w/out_w,max(b[3] for b in boxes)*h/out_h)


def mapped(rect, size, box):
    x,y,w,h = rect[:4]
    return [x+box[0]*w/size[0],y+box[1]*h/size[1],x+box[2]*w/size[0],y+box[3]*h/size[1]]


@lru_cache(maxsize=128)
def title_length(path, file_size, mtime):
    raw=subprocess.check_output([media_tool('ffprobe'),'-v','error','-select_streams','v:0',
        '-show_entries','stream=nb_frames','-of','default=nw=1:nk=1',str(path)],text=True)
    return int(raw.strip())


def rewrapped_lane_rect(previous, size):
    """Fit rewrapped art in its reserved horizontal lane, retaining the editor's centre."""
    x,y,w,h,opacity=previous
    mid_y=y+h/2
    max_height=max(1,min(141,2*(mid_y-TEXT[1])))
    scale=min(1,w/size[0],max_height/size[1])
    width,height=size[0]*scale,size[1]*scale
    return [x+(w-width)/2,mid_y-height/2,width,height,opacity]


def place(rects, size, box, *, width, height, center=540, top=None, bottom=None):
    """Scale all original affine poses around the landing pose, preserving their entrances."""
    final = rects[-1][1]
    l,t,r,b = mapped(final,size,box)
    score = min(width/max(1,r-l),height/max(1,b-t))
    x0 = center-(r-l)*score/2
    y0 = top if top is not None else bottom-(b-t)*score
    return [(key, [x0 + (v[0]-l)*score,y0 + (v[1]-t)*score,v[2]*score,v[3]*score,v[4]])
            for key,v in rects]


def series_title_limits(label, canvas_height, ink_width, ink_height):
    from typewriter import split_lines
    stacked = len(label.split())>1 and (len(split_lines(label))>1 or canvas_height>=155 or ink_height/max(1,ink_width)>.235)
    if stacked:
        return 810,218
    length=len(re.sub(r'\s+','',label))
    if length<=4:
        return 360,100
    return (545,108) if length<=7 else (797,110)


def anchors(node):
    return (node.find("filter/property[@name='transition.rect']"), prop(node,'shotcut:caption'))


def semantic_role(node, resource, start, end, total):
    declared = prop(node,'series:motion_role')
    if declared:
        return declared
    label = prop(node,'shotcut:caption')+' '+resource.stem
    if start == 0 and VEHICLE.search(label):
        return 'opening'
    if end == total and VEHICLE.search(label):
        return 'ending'
    return picture_role(label)


def events_for(role, n, variant, keyframed, protected, *, direction='left'):
    def event(kind, at, length, **options):
        return dict(kind=kind,start=at,duration=min(length,n-at),**options)
    if role in ('diagram','live') or n < 4:
        return []
    car = role in ('car','opening','ending')
    events = []
    if role != 'ending':
        events.append(event('entrance',0,10,translate=not keyframed and role!='opening',direction=direction))
    if car:
        # Deliberate settling movements every ~3s. On a continuous exterior shot
        # they must be geometric (a glint alone does not change the held pose).
        for j,t in enumerate(range(57 if role=='ending' else 65, n-5, 90)):
            events.append(event(('micro','sway','micro')[(j+variant)%3],t,20))
        if role=='car' and n >= 33 and not any(e['start']>0 for e in events):
            events.append(event('micro',min(23,n-13),13))
    else:
        palette=('micro','impact','sweep','sway','edge','pulse')
        for j,t in enumerate(range(18, n-5, 60)):
            kind=palette[(variant+j)%len(palette)]
            events.append(event(kind,t,{'micro':20,'impact':15,'sway':22,'pulse':23,'edge':21}.get(kind,15)))
    # Preserve a schematic's physical registration while its explanatory lines are present.
    return [e for e in events if e['duration']>=3 and not any(
                e['start']<right and e['start']+e['duration']>left for left,right in protected)]


def read_timeline(root, track):
    pl = root.find(f"playlist[@id='track{track}_0']")
    if pl is None: return []
    rows=[]
    cursor=0
    for el in pl:
        if el.tag=='blank':
            cursor+=int(el.attrib['length'])
        elif el.tag=='entry':
            first,last=int(el.attrib['in']),int(el.attrib['out'])
            rows.append((cursor,cursor+last-first+1,el,first))
            cursor+=last-first+1
    return rows


def atomic_write(path, data):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        tmp=f.name
        f.write(data)
    os.replace(tmp,path)


def apply_motion(project):
    project=Path(project).resolve()
    folder=project.parent
    root=ET.parse(project).getroot()
    profile=root.find('profile')
    if profile is None or tuple(profile.get(k) for k in ('width','height','frame_rate_num','frame_rate_den'))!=('1080','1920','30','1'):
        raise ValueError('Reference edit requires the series 1080×1920/30 fps profile.')
    total=int(root.find('tractor').get('out'))+1
    cache=folder/'媒体/参考动效'
    cache.mkdir(parents=True,exist_ok=True)
    nodes={n.get('id'):n for n in root if n.get('id')}
    uses={}
    jobs=[]
    for track in (6,4):
        for i,(start,end,entry,first) in enumerate(read_timeline(root,track)):
            node=nodes[entry.get('producer')]
            # A shared producer may need different beats on different timeline entries.
            if node.get('id') in uses:
                clone=deepcopy(node)
                clone.set('id',f'{node.get("id")}_motion_{track}_{i}')
                root.insert(list(root).index(node)+1,clone)
                entry.set('producer',clone.get('id'))
                node=clone
            uses[node.get('id')]=True
            affine,label=anchors(node)
            if affine is None:
                continue
            res=prop(node,'series:source',prop(node,'resource'))
            path=(folder/res).resolve()
            if not path.is_file():
                raise FileNotFoundError(path)
            value=prop(node,'series:rect',affine.text)
            assign(node,'series:source',res)
            assign(node,'series:rect',value)
            info_file=path.with_suffix('.motion.json')
            info=json.loads(info_file.read_text(encoding='utf-8-sig')) if track==4 and info_file.is_file() else {}
            role='title' if track==6 else info.get('role') or semantic_role(node,path,start,end,total)
            jobs.append(dict(track=track,node=node,affine=affine,path=path,start=start,end=end,first=first,
                             n=end-start,role=role,label=label,rects=positions(value),index=i,info=info))
    # Measure frozen/readable alpha footprints, not the padded MOV/PNG dimensions.
    def measure(job):
        path=job['path']
        job['size']=source_size(path)
        job['box']=visible_pixels(path,job['first'],job['first']+job['n'])
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(measure,jobs))
    titles=[j for j in jobs if j['role']=='title']
    for j in titles:
        rects=j['rects']
        old=rects[-1][1]
        l,t,r,b=mapped(old,j['size'],j['box'])
        if prop(j['node'],'series:custom_title'):
            j['ink']=[l,t,r,b]
            continue  # Native typewriter geometry already fits the chosen face and safe width.
        name=j['label'].partition('·')[-1].strip()
        style=j['label'].partition('·')[0].strip()
        if (r-l)/max(1,b-t)>9.7 and len(name.split())>=2 and '↔' not in name and style in ('B','C'):
            from typewriter import title_movie
            st=j['path'].stat()
            p,_=title_movie(cache,name,style,title_length(j['path'],st.st_size,st.st_mtime_ns),wrap=True)
            j['path']=p
            assign(j['node'],'resource',p.relative_to(folder).as_posix())
            measure(j)
            sw,sh=j['size']
            old=(rewrapped_lane_rect(old,(sw,sh)) if prop(j['node'],'series:title_lane') else
                 [(1080-sw)/2,TEXT[1],sw,sh,1])
            rects=[('',old)]
        if prop(j['node'],'series:title_lane'):
            # The brand layout has already fitted this caption beside its emblem.
            pass
        elif old[0]<150 and old[2]<530 and j['end']>total-100:
            # Keep the editor's dedicated side-by-side CTA zone and enforce the inner guide.
            l,t,r,b=mapped(old,j['size'],j['box'])
            if l<TEXT[0] or r>550 or t<TEXT[1]:
                room=432
                rects=place(rects,j['size'],j['box'],width=room,height=130,center=TEXT[0]+room/2,top=max(TEXT[1],t))
        else:
            l,t,r,b=mapped(old,j['size'],j['box'])
            max_w,max_h=series_title_limits(name,old[3],r-l,b-t)
            rects=place(rects,j['size'],j['box'],width=max_w,height=max_h,top=TEXT[1]+4)
        j['rects']=rects
        j['ink']=mapped(rects[-1][1],j['size'],j['box'])
    variant=0
    ordinary_car=0
    for j in jobs:
        role=j['role']; n=j['n']; rects=j['rects']; size=j['size'];box=j['box']
        if role=='title':
            j['events']=[]
            continue
        if role in ('part','group','diagram') and not prop(j['node'],'series:approved_placement'):
            relevant=[t['ink'][3] for t in titles if t['start']<j['end'] and t['end']>j['start']]
            ceiling=max(relevant,default=TEXT[1])+18
            tall=rects[-1][1][3]>730
            if not tall:
                part_width = 812 if (box[2]-box[0]) > 1.7*(box[3]-box[1]) else 677
                capw={'part':part_width,'group':909,'diagram':TEXT_WIDTH-12}[role]
                minh=max(1,PICTURE_BOTTOM-ceiling)
                # Use apparent height on upright objects; reserve a small visual gap above the subtitle.
                caph=minh if role!='part' else min(536,minh)
                rects=place(rects,size,box,width=capw,height=caph,bottom=PICTURE_BOTTOM-4)
            else:
                # A two-tier layout has a transparent central lane for the subtitle.
                # Preserve the y registration of both tiers; horizontal guides apply to their ink.
                l,t,r,b=mapped(rects[-1][1],size,box)
                factor=min(1,(TEXT_WIDTH-4)/max(1,r-l))
                rects=place(rects,size,box,width=(r-l)*factor,height=(b-t)*factor,top=t+(b-t)*(1-factor)/2)
        j['rects']=rects
        if role not in ('car','opening','ending','diagram'):
            seq=variant;variant+=1
        else:
            seq=j['index']
        protected=list(j['info'].get('protected') or json.loads(prop(j['node'],'series:protected','[]')))
        if role=='ending' and re.search('透视',j['label']+' '+j['path'].stem) and not protected:
            # The legacy Shotcut cut names the hood reveal in its sound cue log.
            info=folder/'work/edit.json'
            if info.is_file():
                sounds=json.loads(info.read_text(encoding='utf-8-sig')).get('transition_sounds',[])
                for s in sounds:
                    if '透视' in s.get('visual','') and j['start']<=s['frame']<j['end']:
                        f=s['frame']-j['start']
                        protected.append((f,min(n,f+45)))
        entrance=rects[0][1][0]-rects[-1][1][0]
        direction='right' if entrance>0 else 'left'
        if abs(entrance)<2 and role in ('part','group'):
            direction='bottom' if seq%2 else 'left'
        if role=='part' and seq%4==1 and n>=14:
            # A vertical drop resolves at the original spoken landing. Source blur
            # follows the same axis as this affine path rather than the old side slide.
            x,y,w,h,opacity=rects[-1][1]
            direction='top'
            rects=[(f'{beat}=',[x,y+dy,w,h,opacity]) for beat,dy in
                   ((0,-.49*h),(2,-.28*h),(4,-.045*h),(6,.012*h),(8,0))]
            j['rects']=rects
        j['events']=events_for(role,n,seq,len(rects)>1,protected,direction=direction)
        arrivals=j['info'].get('interior_arrivals',[])
        if arrivals:
            span=j['info'].get('arrival_frames',10)
            j['events']=[e for e in j['events'] if not any(e['start']<a+span and e['start']+e['duration']>a for a in arrivals)]
        if role=='car':
            label=j['label']+' '+j['path'].stem
            if n>=52:
                if re.search(r'功率|动力结果|输出|output|power|horsepower',label,re.I) or ordinary_car%3==0:
                    title_starts=[t['start']-j['start']+6 for t in titles if j['start']+15<=t['start']<j['end']-24]
                    onset=title_starts[0] if title_starts else min(n-21,42)
                    j['events'].append(dict(kind='sweep',start=onset,duration=19))
                elif re.search(r'原厂外观|车身身份|exterior|stock look',label,re.I) or ordinary_car%3==2:
                    j['events'].append(dict(kind='edge',start=min(n-23,34),duration=22))
            ordinary_car+=1
        j['protected']=protected
        if role in ('opening','ending','car') and n>120:
            geometric=[(e['start'],e['start']+e['duration']) for e in j['events'] if e['kind'] in ('micro','impact','pulse','sway')]
            active=sorted(geometric+protected)
            quiet_start=0
            for lo,hi in active+[(n,n)]:
                if lo-quiet_start>120:
                    # Add a settle inside an otherwise unbroken four-second hold.
                    at=quiet_start+65
                    j['events'].append(dict(kind='micro',start=at,duration=20))
                quiet_start=max(quiet_start,hi)
            j['events'].sort(key=lambda e:e['start'])
    def transform(j):
        rects,events=j['rects'],j['events']
        if events:
            sw,sh=j['size']; display_size=rects[-1][1][2:4]
            pad=0 if j['role'] in ('opening','ending') else math.ceil(min(max(sw,sh)*.065,92))
            es=[dict(e,start=e['start']+j['first']) for e in events]
            sidecar=j['path'].with_suffix('.layers.json')
            if sidecar.is_file() and j['role'] in ('opening','ending'):
                fg=json.loads(sidecar.read_text(encoding='utf-8-sig'))
                for spec in (fg,fg.get('underlay')):
                    if spec:
                        spec['path']=str((sidecar.parent/spec['path']).resolve(strict=True))
                es=[dict(e,foreground=fg) if e['kind']!='entrance' else e for e in es]
            asset=render_motion(j['path'],cache,j['first']+j['n'],es,pad=pad,display_size=display_size)
            j['node'].tag='chain'
            assign(j['node'],'mlt_service','avformat')
            assign(j['node'],'resource',asset.relative_to(folder).as_posix())
            for name in ('eof','aspect_ratio','length'):
                el=j['node'].find(f"property[@name='{name}']")
                if el is not None:
                    j['node'].remove(el)
            rects=[(k,padded_rect(v,j['size'],pad)) for k,v in rects]
        j['affine'].text=encode(rects)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(transform,jobs))
    resized=[]
    for node in root.findall('producer'):
        if not node.get('id','').startswith('caption_'): continue
        effect=node.find('filter'); size_node=effect.find("property[@name='size']")
        if size_node is None: continue  # Pixel-rendered custom subtitles already fit the safe area.
        name=prop(node,'shotcut:caption')
        original=int(prop(node,'series:subtitle_size',size_node.text))
        max_size=int((TEXT_WIDTH-16)*100/(1.135*max(1,caption_measure_font().getlength(name))))
        if max_size<original:
            assign(node,'series:subtitle_size',original)
            size_node.text=str(max_size)
            assign(effect,'shotcut:pointSize',round(max_size*.75))
            resized.append(name)
    from io import BytesIO
    xml=BytesIO()
    ET.ElementTree(root).write(xml,encoding='utf-8',xml_declaration=True)
    atomic_write(project,xml.getvalue())
    report={'version':VERSION,'frames':total,'action_safe':ACTION,'text_safe':TEXT,'subtitle_fits':resized,
            'clips':[dict(role=j['role'],source=str(j['path'].relative_to(folder)) if j['path'].is_relative_to(folder) else str(j['path']),start=j['start'],end=j['end'],label=j['label'],
                          events=j['events'],protected=j.get('protected',[]),component_arrivals=j['info'].get('interior_arrivals',[]),
                          settled_ink=[round(v) for v in mapped(j['rects'][-1][1],j['size'],j['box'])])
                     for j in jobs]}
    atomic_write(folder/'work/参考动效.json',(json.dumps(report,indent=2,ensure_ascii=False)+'\n').encode())
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project',type=Path)
    result=apply_motion(parser.parse_args().project)
    print(f"已处理 {len(result['clips'])} 段画面，工程共 {result['frames']} 帧。")
