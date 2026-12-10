"""Compose clearly identified cutout parts in the series' phone-safe picture areas."""
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFont
from mobile_stage import fit, subject
from shotcut import media_tool
from frame_guides import ACTION, ACTION_CENTERED_WIDTH

# Coordinate registration of the two-tier source artwork in the Shotcut frame.
# It preserves the gap drawn into this artboard for live subtitles.
TIER_ORIGIN_Y = 280

FONT = Path(__file__).parent / 'assets/type/Roboto-Black.ttf'
VERSION = 2
# label, physical object in a shot list, unlabelled legacy cutout filename
COMPONENTS = (
    ('TUNING LAPTOP', r'电脑标定|标定界面|标定电脑|tuning laptop|calibration screen', 'laptop'),
    ('ENGINE', r'发动机|引擎|\bengine\b|(?<![a-z0-9])v[68](?![a-z0-9])', 'engine'),
    ('TRANSMISSION', r'变速[箱器]|\bgearbox\b|\btransmission\b', 'gearbox'),
    ('TURBO', r'涡轮(?:增压器)?|\bturbo(?:charger)?s?\b', 'turbo'),
    ('INTERCOOLER', r'中冷器|\bintercooler\b', 'intercooler'),
    ('EXHAUST MANIFOLD', r'排气歧管|\bexhaust manifolds?\b', 'manifold'),
    ('DOWNPIPE', r'排气前段|\bdownpipes?\b', 'downpipe'),
    ('FUEL CONTROLLER', r'供油控制器|燃油控制器|\bfuel controller\b', 'fuel_controller'),
    ('PORT INJECTOR', r'歧管喷油嘴|进气喷油嘴|\bport injectors?\b', 'injector'),
    ('CLUTCH', r'离合器|\bclutch\b', 'clutch'),
    ('DAMPER', r'减振器|避震器|\b(?:damper|coilover)s?\b', 'damper'),
    ('TYRE', r'轮胎|\bt[yi]res?\b', 'tire'),
    ('PISTON', r'活塞|\bpistons?\b', 'piston'),
)
GROUP = re.compile(r'并排|同[框屏]|一左一右|错落|两层|上下分区|上下排|四宫格|分区展[示陈]|组图|共同展示|组合展示|(?:形成|组成)一个完整画面|side.by.side|together in (?:one|the same) (?:shot|frame)|two.tier|split.layout',re.I)
TIER = re.compile(r'两层|上下分区|上下排|四宫格|two.tier|2\s*[×x]\s*2',re.I)
SEQUENTIAL = re.compile(r'不(?:要)?同[框屏]|不要并排|分别单独|禁止同屏|one at a time|never together',re.I)
IMAGE = {'.png','.webp','.tif','.tiff'}


def storyboard_group(scene):
    visual = scene.get('visual','').split('人物')[0]
    if SEQUENTIAL.search(visual):
        return None
    selected = [label for label,expr,_ in COMPONENTS if re.search(expr,visual,re.I)]
    tuning = {'TUNING LAPTOP','TRANSMISSION'}.issubset(selected)
    twin = 'TURBO' in selected and 'ENGINE' in selected and re.search(r'接入两颗|两颗涡轮|twin.turbo system',visual,re.I)
    controller_chain = {'FUEL CONTROLLER','PORT INJECTOR'}.issubset(selected) and re.search(
        r'接到|接入|控制|connect|signals?|controls?',visual,re.I)
    exhaust_exchange = {'EXHAUST MANIFOLD','DOWNPIPE','INTERCOOLER'}.issubset(selected) and bool(re.search(
        r'气流|热端|冷端|airflow|heat|cool|hot',visual,re.I))
    if not (GROUP.search(visual) or tuning or twin or controller_chain or exhaust_exchange) or len(selected)<2:
        return None
    if exhaust_exchange:
        return {'labels':['EXHAUST MANIFOLD','DOWNPIPE','INTERCOOLER'],'layout':'staggered',
                'twins':False,'exhaust_exchange':True}
    return {'labels':selected[:4], 'layout':'tiered' if TIER.search(visual) or len(selected)>2 else 'staggered',
            'twins':bool(twin)}


def group_index(cues):
    """Introduce the spread when a second component can be put into context."""
    stages = [i for i,c in enumerate(cues) if (c['kind'] if isinstance(c,dict) else c[2])=='stage']
    return stages[min(1,len(stages)-1)] if stages else None


def requested_groups(scenes, visual_cues):
    """At most one automatic spread in a scene, with a conventional scene between spreads."""
    results = {}
    previous = -2
    for i,sc in enumerate(scenes):
        group = storyboard_group(sc)
        if group is None or (i-previous<2 and not group.get('exhaust_exchange') and not TIER.search(sc.get('visual',''))):
            continue
        cues = visual_cues(sc)
        ix = group_index(cues)
        if ix is None:
            continue
        results[(int(sc['id']),ix+1)] = group
        previous = i
    return results


def author_parts(group, get_clean_image):
    """get_clean_image(label) returns a prepared, keyed still, relative to the manifest."""
    result=[]
    for label in group['labels']:
        item={'path':str(get_clean_image(label)), 'label':label}
        if label=='TURBO' and group.get('twins'):
            item.update(label='TWIN TURBOS',quantity=2)
        result.append(item)
    return result


def part_route(flow,labels):
    if not flow or flow.get('mode')!='transfer':
        return None
    roles={'COMMAND':'TUNING LAPTOP','GEARBOX':'TRANSMISSION',
           'CONTROLLER':'FUEL CONTROLLER','INJECTOR':'PORT INJECTOR'}
    a,b=(roles.get(flow[k],flow[k]) for k in ('source','target'))
    if a in labels and b in labels and a!=b:
        return {'from':labels.index(a),'to':labels.index(b)}
    return None


def plan_parts_layouts(scene, cues, asset_dir, allow_tiered=True):
    """Return stage cue index → render specification. Unannotated finished artwork remains authored."""
    directory=Path(asset_dir)
    plan={}
    index=group_index(cues)
    group=storyboard_group(scene) if index is not None else None
    for i,c in enumerate(cues):
        if c.get('kind')!='stage' or c.get('mobile_ready') or c.get('brand') or c.get('callouts') or c.get('flow'):
            continue
        declared=c.get('parts')
        mode=c.get('layout')
        if declared is None and i==index and group:
            if Path(c['path']).suffix.lower() not in IMAGE:
                continue
            legacy=directory/'部件'
            names={key:stem for key,_,stem in COMPONENTS}
            paths=[legacy/(names[label]+'.png') for label in group['labels']]
            if not all(p.is_file() for p in paths):
                continue
            lookup=dict(zip(group['labels'],paths))
            declared=author_parts(group,lambda label:lookup[label].resolve())
            mode=group['layout']
        if declared is None:
            continue
        if not isinstance(declared,list) or not 2<=len(declared)<=4:
            raise ValueError('部件展陈需要 2–4 个带独立抠图和短标签的零件。')
        mode=mode or ('tiered' if len(declared)>2 else 'staggered')
        if mode not in ('tiered','staggered'):
            raise ValueError('未知部件展陈方式：'+str(mode))
        if len(declared)>2:
            mode='tiered'
        if mode=='tiered' and not allow_tiered:
            if len(declared)>2:
                continue
            mode='staggered'
        parts=[]
        for item in declared:
            path=(directory/Path(item['path'])).resolve(strict=True)
            label=' '.join(item['label'].split()).upper()
            if path.suffix.lower() not in IMAGE or not label:
                raise ValueError('部件展陈需使用单个零件抠图和短英文标签：'+str(path))
            number=item.get('quantity',1)
            if number not in (1,2):
                raise ValueError('每个部件位置可展示一个单件或一对实物。')
            parts.append((path,label,number))
        route=c.get('parts_flow')
        if route is not None:
            a,b=int(route['from']),int(route['to'])
            if not (0<=a<len(parts) and 0<=b<len(parts) and a!=b):
                raise ValueError('部件流向的起点和终点必须是清单中两个不同零件的序号。')
            route=(a,b)
        plan[i]={'parts':parts,'layout':mode,'route':route}
    return plan


@lru_cache(maxsize=80)
def font(size):
    return ImageFont.truetype(str(FONT),size)


def draw_label(canvas,label,box):
    x,y,r,b=box
    tokens=label.split()
    lines=[[label]]+[ [' '.join(tokens[:i]),' '.join(tokens[i:])] for i in range(1,len(tokens))]
    for size in range(62,31,-1):
        face=font(size)
        for split in lines:
            bounds=[face.getbbox(s,anchor='ls') for s in split]
            if max(q[2]-q[0] for q in bounds)+12>r-x:
                continue
            h=sum(q[3]-q[1] for q in bounds)+(len(split)-1)*5
            if h+10>b-y:
                continue
            top=y+(b-y-h)/2
            dr=ImageDraw.Draw(canvas)
            for s,q in zip(split,bounds):
                xx=(x+r-q[0]-q[2])/2;yy=top-q[1]
                dr.text((xx+1,yy+2),s,font=face,anchor='ls',fill='#096CCE',stroke_width=5,stroke_fill='#253243')
                dr.text((xx,yy),s,font=face,anchor='ls',fill='#096CCE',stroke_width=3,stroke_fill='#FFFFFF')
                top+=q[3]-q[1]+5
            return
    raise ValueError('请为部件使用更短的标签：'+label)


def draw_part(canvas,path,box,quantity):
    with Image.open(path) as source:
        cut=source.convert('RGBA')
    if cut.getchannel('A').getextrema()[0]==255:
        raise ValueError('部件清单内需要独立透明抠图，避免把整幅信息图再次缩小：'+str(path))
    x,y,r,b=box
    cut=subject(cut)
    if quantity==2:
        pair=Image.new('RGBA',(r-x,b-y))
        unit=fit(cut,round(pair.width*.61),round(pair.height*.78))
        pair.alpha_composite(unit,(pair.width-unit.width,0))
        pair.alpha_composite(unit,(0,pair.height-unit.height))
        cut=subject(pair)
    scaled=fit(cut,r-x,b-y)
    xx=x+(r-x-scaled.width)//2;yy=y+(b-y-scaled.height)//2
    canvas.alpha_composite(scaled,(xx,yy))
    # Locate each side at the actual silhouette, so a directed link reaches the part.
    line=scaled.getchannel('A').crop((0,scaled.height//2,scaled.width,scaled.height//2+1))
    bb=line.point(lambda a:255 if a>32 else 0).getbbox() or (0,0,scaled.width,1)
    return ((xx+bb[0],yy+scaled.height//2),(xx+bb[2]-1,yy+scaled.height//2))


def boxes(count,tier,top):
    if not tier:
        return [((7,5,450,317),(8,318,450,410)),((471,97,912,415),(469,6,912,90))]
    # Coordinates in a 1080×1160 transparent canvas placed at y=280.
    a=max(12,round(top)-TIER_ORIGIN_Y+9)
    top_row=1 if count==2 else 2
    result=[]
    for row,(number,begin,end) in enumerate(((top_row,a,562),(count-top_row,710,1122))):
        if number==1:
            box=(64,begin,676,end) if row==0 else (162,begin+87,979,end)
            label=(688,begin+30,1002,end-30) if row==0 else (68,begin,832,begin+82)
            result.append((box,label))
        else:
            for col,(x,r) in enumerate(((64,519),(557,1012))):
                result.append(((x,begin+93,r,end-2),(x,begin,r,begin+87)))
    return result


def draw_route(ends,route,tier):
    # Across a row connect opposing surfaces. Between tiers use the outside gutter
    # to preserve the central caption band in every animation frame.
    i,j=route
    left,right=ends[i];target_left,target_right=ends[j]
    if tier and abs(left[1]-target_left[1])>440:
        if len(ends)==4 and (left[0]>535)!=(target_left[0]>535):
            a,edge=(right,1034) if left[0]>535 else (left,46)
            b,other=(target_right,1034) if target_left[0]>535 else (target_left,46)
            return [a,(edge,a[1]),(edge,696),(other,696),(other,b[1]),b]
        if left[0]>535:
            return [right,(1034,right[1]),(1034,target_right[1]),target_right]
        return [left,(46,left[1]),(46,target_left[1]),target_left]
    if left[0]<target_left[0]:
        return [right,target_left]
    return [left,target_right]


def render_parts_layout(spec,cache,frames,title_bottom=ACTION[1]):
    tier=spec['layout']=='tiered'
    rect=[0,TIER_ORIGIN_Y,1080,1160] if tier else None
    if not tier:
        scale=min(ACTION_CENTERED_WIDTH/920,(838-max(ACTION[1],title_bottom))/420)
        w,h=920*scale,420*scale
        rect=[(1080-w)/2,838-h,w,h]
    payload=[(str(p),p.stat().st_size,p.stat().st_mtime_ns,label,n) for p,label,n in spec['parts']]
    stamp=hashlib.sha256(json.dumps([VERSION,payload,spec['layout'],spec['route'],int(title_bottom),
                                      frames if spec['route'] else None],sort_keys=True).encode()).hexdigest()[:20]
    cache=Path(cache);cache.mkdir(parents=True,exist_ok=True)
    dest=cache/('parts_'+stamp+('.mov' if spec['route'] else '.png'))
    if dest.is_file():
        return dest,rect,tier
    canvas=Image.new('RGBA',(1080,1160) if tier else (920,420))
    ends=[]
    for (path,label,n),(pb,lb) in zip(spec['parts'],boxes(len(spec['parts']),tier,title_bottom)):
        ends.append(draw_part(canvas,path,pb,n))
        draw_label(canvas,label,lb)
    with tempfile.TemporaryDirectory(dir=cache) as tmpdir:
        tmp=Path(tmpdir)/dest.name
        if not spec['route']:
            canvas.save(tmp)
        else:
            from math import dist
            route=draw_route(ends,spec['route'],tier)
            route=[pt for k,pt in enumerate(route) if k==0 or pt!=route[k-1]]
            lengths=[dist(a,b) for a,b in zip(route,route[1:])]
            if not lengths:
                raise ValueError('标注的两个部件之间没有可用的流向路径')
            args=[media_tool('ffmpeg'),'-nostdin','-v','error','-y','-f','rawvideo','-pix_fmt','rgba','-s',
                  f'{canvas.width}x{canvas.height}','-r','30','-i','pipe:0','-an','-c:v','qtrle','-pix_fmt','argb','-threads','1',str(tmp)]
            with subprocess.Popen(args,stdin=subprocess.PIPE) as proc:
                for f in range(frames):
                    img=canvas.copy();dr=ImageDraw.Draw(img)
                    dr.line(route,fill='#16374A',width=10,joint='curve')
                    dr.line(route,fill='#62D8EF',width=5,joint='curve')
                    # Advance along the whole polyline, including corners, rather than flashing each segment.
                    remaining=sum(lengths)*min(.999,(f%min(28,frames))/max(1,min(28,frames)-1))
                    for k,length in enumerate(lengths):
                        if remaining<=length or k==len(lengths)-1:break
                        remaining-=length
                    a,b=route[k],route[k+1]
                    unit=((b[0]-a[0])/length,(b[1]-a[1])/length)
                    pos=(a[0]+unit[0]*remaining,a[1]+unit[1]*remaining)
                    for point,direction,colour,size in [(route[-1],((route[-1][0]-route[-2][0])/lengths[-1],(route[-1][1]-route[-2][1])/lengths[-1]),'#027EAF',20),(pos,unit,'#FFFFFF',16)]:
                        x,y=point;dx,dy=direction
                        dr.polygon([(x,y),(x-size*dx-size*.55*dy,y-size*dy+size*.55*dx),
                                    (x-size*dx+size*.55*dy,y-size*dy-size*.55*dx)],fill=colour,outline='#17465B',width=2)
                    proc.stdin.write(img.tobytes())
                proc.stdin.close()
                if proc.wait():
                    raise RuntimeError('部件展陈流向动画编码失败')
        os.replace(tmp,dest)
    return dest,rect,tier
