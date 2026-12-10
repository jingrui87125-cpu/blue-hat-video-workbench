"""Keep a technical explanation in one composition and reveal the named parts on speech."""
from pathlib import Path
from functools import lru_cache
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
from PIL import Image, ImageDraw
from mobile_stage import subject, fit, label, DARK, WARM, COOL, WHITE
from frame_guides import ACTION, ACTION_CENTERED_WIDTH
from parts_layout import (TIER_ORIGIN_Y, IMAGE, COMPONENTS, SEQUENTIAL, boxes, draw_part, draw_label,
                          draw_route, storyboard_group)
from shotcut import media_tool
from motion_style import _entrance

VERSION = 2
PART_ARRIVAL_FRAMES = 10
STAGE = (920,420)
DETAIL = re.compile(r'特写|微距|全屏实景|明确切至|macro shot|close[ -]?up|full[ -]?screen|one at a time', re.I)
WORDS = {
    'TUNING LAPTOP': ('ecu','calibration','tuning'),
    'ENGINE': ('engine','v6','v8','motor'),
    'TRANSMISSION': ('transmission','gearbox','automatic'),
    'TWIN TURBOS': ('two','twin turbo','turbochargers'),
    'FUEL CONTROLLER': ('separate','fuel controller','controller'),
    'PORT INJECTOR': ('port injectors','port injector','injectors'),
}


def phrase_at(phrases, words):
    seq=[]
    for w in words:
        seq.extend((s,round(w['start']*30)) for s in re.findall(r'[a-z0-9]+',w.get('spoken',w.get('word','')).lower()))
    for phrase in phrases:
        parts=re.findall(r'[a-z0-9]+',phrase.lower())
        if not parts:continue
        for i in range(len(seq)-len(parts)+1):
            if [s for s,_ in seq[i:i+len(parts)]]==parts:
                return seq[i][1]
    return None


def scene_mode(scene):
    visual=scene.get('visual','').split('人物')[0]
    text=visual+' '+scene.get('narration','')
    if re.search(r'活塞|\bpistons?\b',text,re.I) and re.search(r'缸压|(?:燃烧|气缸|向下)压力|cylinder pressure',text,re.I):
        return 'pressure'
    if re.search(r'\bAVS\b|自适应悬架|adaptive (?:variable )?suspension',text,re.I) and re.search(r'舒适|comfort',text,re.I) and re.search(r'运动|sport|more to work with',text,re.I):
        return 'avs'
    return None


def legacy_cutout(directory,cues,filename):
    # Packaged indexes sometimes reference an external media directory by absolute path.
    roots=[directory,*((directory/c['path']).resolve().parent for c in cues if c.get('path'))]
    return next((p for root in dict.fromkeys(roots) if (p:=root/'部件'/filename).is_file()),None)


def state_input(mode,cues,directory):
    defined=next((c['technical_hold'] for c in cues if c.get('technical_hold')),None)
    if defined:
        if defined.get('mode')!=mode or not defined.get('subject'):return None
        path=(directory/defined['subject']).resolve()
    else:
        path=legacy_cutout(directory,cues,'piston.png' if mode=='pressure' else 'damper.png')
    return path if path and path.suffix.lower() in IMAGE and path.is_file() else None


def stage_rect(title_bottom):
    s=min(ACTION_CENTERED_WIDTH/920,(838-max(ACTION[1],title_bottom or ACTION[1]))/420)
    if s<=0:return None
    return [(1080-920*s)/2,838-420*s,920*s,420*s]


def stamp(path):
    st=path.stat()
    return str(path),st.st_size,st.st_mtime_ns


def write_motion(cache,signature,nframes,frame):
    dest=cache/('hold_'+hashlib.sha256(json.dumps([VERSION,signature,nframes],sort_keys=True).encode()).hexdigest()[:24]+'.mov')
    if dest.is_file():return dest
    cache.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        path=Path(tmp)/dest.name
        first=frame(0)
        args=[media_tool('ffmpeg'),'-nostdin','-v','error','-y','-f','rawvideo','-pix_fmt','rgba','-s',
              f'{first.width}x{first.height}','-r','30','-i','pipe:0','-an','-c:v','qtrle','-pix_fmt','argb','-threads','1',str(path)]
        with subprocess.Popen(args,stdin=subprocess.PIPE) as proc:
            for t in range(nframes):
                proc.stdin.write((first if t==0 else frame(t)).tobytes())
            proc.stdin.close()
            if proc.wait():raise RuntimeError('无法导出技术图动画')
        os.replace(path,dest)
    return dest


def event(frame,kind,gain):
    return {'frame':frame,'kind':kind,'gain_db':gain}


def technical_subject(path):
    with Image.open(path) as im:
        cut=im.convert('RGBA')
        if cut.getchannel('A').getextrema()[0]==255:return None
        return subject(cut)


def state_renderer(mode,cut,words,start,end):
    n=end-start
    def anchor(phrases,default):
        f=phrase_at(phrases,words)
        return min(n-1,max(0,f-start if f is not None else default))
    canvas=Image.new('RGBA',STAGE)
    dr=ImageDraw.Draw(canvas)
    dr.rounded_rectangle((3,3,916,416),24,fill=DARK,outline='#405866',width=3)
    if mode=='avs':
        if cut.width < cut.height*.7:
            cut=subject(cut.rotate(-35,Image.Resampling.BICUBIC,expand=True))
        obj=fit(cut,360,348);canvas.alpha_composite(obj,((397-obj.width)//2,(420-obj.height)//2))
        changes=[]
        for name,aliases in [('SPORT',('sport mode','sport setting','more to work with')),('COMFORT',('comfortable ride','comfort','comfortable'))]:
            at=phrase_at(aliases,words)
            if at is None and name=='SPORT':
                # Trim names like "F Sport" do not select a damper mode.
                clean=[re.sub(r'[^a-z]','',w.get('word','').lower()) for w in words]
                at=next((round(words[k]['start']*30) for k,token in enumerate(clean) if token=='sport' and (k==0 or clean[k-1] not in ('f','m','rs'))),None)
            if at is not None:changes.append((max(0,min(n-1,at-start)),name))
        changes.sort()
        def draw(t):
            selected=next((name for beat,name in reversed(changes) if beat<=t),None)
            im=canvas.copy();d=ImageDraw.Draw(im)
            for ix,name in enumerate(('SPORT','COMFORT')):
                y=67+ix*151;active=selected==name
                d.rounded_rectangle((392,y,880,y+129),17,fill='#1F4551' if active else '#1C303C',outline=COOL if active else '#617686',width=5 if active else 3)
                d.ellipse((413,y+56,431,y+74),fill=COOL if active else '#8396A3')
                label(im,name,(450,y+6,863,y+123),COOL if active else WHITE)
            return im
        return draw, changes, [event(start+f,'click',-22) for f,_ in changes]
    at=anchor(('cylinder pressure','combustion pressure','extra pressure','pressure'),max(0,round(n*.52)))
    ramp=min(11,max(1,(n-at)//3));impact=min(n-1,at+ramp)
    if cut.width < cut.height*.7:
        cut=subject(cut.rotate(-18,Image.Resampling.BICUBIC,expand=True))
    obj=fit(cut,365,326)
    x=(446-obj.width)//2;y=77
    alpha=obj.getchannel('A')
    contacts=[]
    for frac in (.56,.70,.83):
        col=round((obj.width-1)*frac);box=alpha.crop((col,0,col+1,obj.height)).point(lambda a:255 if a>140 else 0).getbbox()
        if box:contacts.append((x+col,y+box[1]+3))
    def draw(t):
        im=canvas.copy();d=ImageDraw.Draw(im)
        dx,dy={0:(0,3),1:(1,-3),2:(-1,2),3:(0,-1)}.get(t-impact,(0,0)) if t>=impact and n-at>=6 else (0,0)
        im.alpha_composite(obj,(x+dx,y+dy))
        if t<at:
            label(im,'PISTON',(462,63,898,173),WHITE)
            if re.search(r'\brods?\b',' '.join(w.get('word','') for w in words),re.I):
                label(im,'CONNECTING ROD',(461,232,900,361),COOL)
        else:
            label(im,'CYLINDER',(465,102,900,208),WHITE);label(im,'PRESSURE',(464,210,900,320),WARM)
            progress=min(1,(t-at+1)/ramp)
            for xx,contact in contacts:
                tip=round(19+(contact-19)*progress);head=min(16,max(3,(tip-19)*.5))
                if tip-head>19:d.line((xx,19,xx,tip-head+2),fill=WARM,width=10)
                d.polygon([(xx,tip),(xx-head*.72,tip-head),(xx+head*.72,tip-head)],fill=WARM)
        return im
    return draw, [at,impact,any('rod' in w.get('word','').lower() for w in words)], [event(start+impact,'hit',-24)]


def schematic_part(label_text,cache):
    """Neutral pictograms for legacy indexes missing individual electronics cutouts."""
    makers={'TUNING LAPTOP','PORT INJECTOR','FUEL CONTROLLER'}
    if label_text not in makers:return None
    cache.mkdir(parents=True,exist_ok=True)
    dest=cache/('schematic_v1_'+label_text.lower().replace(' ','_')+'.png')
    if dest.is_file():return dest
    im=Image.new('RGBA',(420,275));d=ImageDraw.Draw(im)
    if label_text=='TUNING LAPTOP':
        d.rounded_rectangle((39,8,382,222),15,fill='#1B2F3A',outline='#8A9EAA',width=7)
        for yy,xx in [(76,233),(115,136),(153,272)]:
            d.line((80,yy,340,yy),fill='#58727B',width=8)
            d.line((80,yy,xx,yy),fill=COOL,width=8);d.ellipse((xx-8,yy-8,xx+8,yy+8),fill=WHITE)
        d.polygon([(39,224),(382,224),(411,252),(397,263),(22,263),(10,251)],fill='#B5C5CD',outline=DARK,width=4)
    elif label_text=='FUEL CONTROLLER':
        d.rounded_rectangle((37,62,333,220),12,fill='#273C4C',outline='#8199A6',width=8)
        d.rounded_rectangle((320,98,384,174),5,fill='#566E7D',outline=DARK,width=5)
        for xx in (72,133,194,255):
            d.line((xx,97,xx,183),fill='#7C96A2',width=9)
        d.line((337,116,375,116),fill=WHITE,width=4)
    else:
        d.polygon([(119,30),(185,10),(237,83),(165,128)],fill='#3E5361',outline=DARK,width=7)
        d.polygon([(171,123),(239,84),(280,152),(205,196)],fill='#9AB2BE',outline=DARK,width=6)
        d.polygon([(209,196),(280,155),(304,198),(244,237)],fill='#E6EBEA',outline=DARK,width=5)
        d.polygon([(243,237),(303,199),(315,222),(271,255)],fill='#C77A3D',outline=DARK,width=5)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        p=Path(tmp)/dest.name;im.save(p);os.replace(p,dest)
    return dest


def group_assets(scene,cues,directory,cache):
    declared=[c for c in cues if c.get('parts')]
    group=storyboard_group(scene)
    if declared:
        c=declared[0]
        if len(declared)>1 and any(x['parts']!=c['parts'] for x in declared[1:]):return None
        # Multi-shot custom rows retain other artwork unless a single common system is named.
        if len(cues)>len(declared) and not group:return None
        items=c['parts'];mode=c.get('layout');route=c.get('parts_flow')
    elif group:
        names={label:stem for label,_,stem in COMPONENTS}
        items=[]
        for label_name in group['labels']:
            p=legacy_cutout(directory,cues,names[label_name]+'.png')
            if not p:p=schematic_part(label_name,cache)
            if not p:return None
            pair=label_name=='TURBO' and group.get('twins')
            items.append(dict(path=str(p),label='TWIN TURBOS' if pair else label_name,quantity=2 if pair else 1))
        mode=group['layout'];route=None
    else:return None
    if not 2<=len(items)<=4:return None
    parts=[]
    for item in items:
        p=(directory/item['path']).resolve()
        if not p.is_file() or p.suffix.lower() not in IMAGE or item.get('quantity',1) not in (1,2):return None
        name=' '.join(item['label'].split()).upper()
        if not name:return None
        parts.append((p,name,item.get('quantity',1),item.get('anchor')))
    if route is None:
        labels=[v[1] for v in parts]
        if 'TUNING LAPTOP' in labels and 'TRANSMISSION' in labels:
            route={'from':labels.index('TUNING LAPTOP'),'to':labels.index('TRANSMISSION')}
        elif 'FUEL CONTROLLER' in labels and 'PORT INJECTOR' in labels:
            route={'from':labels.index('FUEL CONTROLLER'),'to':labels.index('PORT INJECTOR')}
    route=(int(route['from']),int(route['to'])) if route else None
    if route and (route[0]==route[1] or min(route)<0 or max(route)>=len(parts)):return None
    if mode and mode not in ('tiered','staggered'):return None
    return parts,mode,route


def match_beats(parts,words,start,end):
    n=end-start
    tuning=parts[0][1]=='TUNING LAPTOP'
    beats=[];events=[]
    for i,(_,name,num,phrase) in enumerate(parts):
        options=[phrase] if phrase else [*WORDS.get(name,()),name]
        if num==2 and not phrase:options=['two','a pair',*options]
        at=phrase_at(options,words)
        if i==0:time=0
        elif at is None and tuning and name=='ENGINE':
            command=phrase_at(('ecu','calibration','tune'),words)
            time=max(0,command-start) if command is not None else 0
        elif at is None:time=round(n*i/(len(parts)+1))
        else:time=at-start
        time=max(0,min(n-1,time))
        if n<24:time=0
        times=[time]
        if num==2:
            after=[round(w['start']*30)-start for w in words if time+4<=round(w['start']*30)-start<=time+15]
            times.append(min(n-1,after[0] if after else time+(7 if n-time>=21 else 0)))
        beats.append(times)
        for t in times:
            if t and not any(e['frame']==start+t for e in events):
                events.append(event(start+t,'short',-16 if num==2 and t==times[-1] else -14))
    return beats,sorted(events,key=lambda e:e['frame'])


def composite_arriving_part(canvas, art, xy, elapsed, direction):
    """Integrate shutter samples for the new part before compositing the settled layers."""
    if elapsed>=PART_ARRIVAL_FRAMES-1:
        canvas.alpha_composite(art,xy)
        return
    moving=Image.new('RGBA',canvas.size)
    moving.alpha_composite(art,xy)
    exposure=_entrance(moving,max(0,elapsed)/(PART_ARRIVAL_FRAMES-1),
                       {'direction':direction,'translate':False,'blur':67},1,1)
    canvas.alpha_composite(exposure)


def motion_metadata(path,role,protected,arrivals):
    sidecar=path.with_suffix('.motion.json')
    contents=json.dumps({'role':role,'protected':protected,'interior_arrivals':sorted(set(arrivals)),
                         'arrival_frames':PART_ARRIVAL_FRAMES},sort_keys=True)
    if sidecar.exists() and sidecar.read_text(encoding='utf-8-sig')==contents:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent,mode='w',encoding='utf-8',delete=False) as f:
        f.write(contents)
    os.replace(f.name,sidecar)


def accumulating(parts,mode,route,words,start,end,title_bottom,cache):
    tier=mode=='tiered' or len(parts)>2
    size=(1080,1160) if tier else STAGE
    rect=[0,TIER_ORIGIN_Y,*size] if tier else stage_rect(title_bottom)
    areas=boxes(len(parts),tier,title_bottom or ACTION[1])
    beats,events=match_beats(parts,words,start,end)
    layers=[];ends=[]
    for (path,name,n,_),(pb,lb),times in zip(parts,areas,beats):
        x,y,r,b=pb
        pairboxes=[(x,y,r,b)]
        if n==2:
            w,h=r-x,b-y
            pairboxes=[(x+int(.24*w),y,r,y+int(.73*h)),(x,y+int(.26*h),x+int(.72*w),b)]
        point=None
        for j,(box,beat) in enumerate(zip(pairboxes,times)):
            layer=Image.new('RGBA',size)
            point=draw_part(layer,path,box,1)
            text_layer=None
            if j==0:
                text_layer=Image.new('RGBA',size)
                draw_label(text_layer,name,lb)
            layers.append((beat,layer,text_layer))
        ends.append(point)
    line=draw_route(ends,route,tier) if route else None
    if line:
        line=[pt for i,pt in enumerate(line) if not i or pt!=line[i-1]]
    onset=max(beats[route[0]][-1],beats[route[1]][-1])+6 if route else None
    latest=max(beat for beat,_,_ in layers)
    def paint(t):
        im=Image.new('RGBA',size)
        for beat,layer,text_layer in layers:
            if t<beat:continue
            q=1 if beat==0 else min(1,(t-beat+1)/7)
            xy=(0,round((1-q)*10))
            for art in (layer,text_layer):
                if art is None:continue
                paint_layer=art
                if q<1:
                    paint_layer=art.copy()
                    paint_layer.putalpha(art.getchannel('A').point(lambda a:round(a*q)))
                if art is layer and beat and not line:
                    composite_arriving_part(im,paint_layer,xy,t-beat,'bottom')
                else:
                    im.alpha_composite(paint_layer,xy)
        if line and len(line)>1 and t>=onset:
            d=ImageDraw.Draw(im);d.line(line,fill=DARK,width=9,joint='curve');d.line(line,fill=COOL,width=4,joint='curve')
            segments=[(a,b,math.dist(a,b)) for a,b in zip(line,line[1:])]
            def arrow(p,unit,col,width):
                x,y=p;dx,dy=unit
                d.polygon([(x,y),(x-width*dx-width*.53*dy,y-width*dy+width*.53*dx),(x-width*dx+width*.53*dy,y-width*dy-width*.53*dx)],fill=col,outline=DARK,width=2)
            a,b,length=segments[-1];arrow(b,((b[0]-a[0])/length,(b[1]-a[1])/length),COOL,22)
            if t-onset<56:
                remaining=sum(v[2] for v in segments)*((t-onset)%28)/28
                for a,b,length in segments:
                    if remaining<=length:break
                    remaining-=length
                unit=((b[0]-a[0])/length,(b[1]-a[1])/length)
                arrow((a[0]+unit[0]*remaining,a[1]+unit[1]*remaining),unit,WHITE,19)
        return im
    signature=['parts','isolated-arrivals-v1',[(stamp(p),label,n) for p,label,n,_ in parts],beats,mode,route,title_bottom]
    final=latest+PART_ARRIVAL_FRAMES if not line else max(latest+7,onset+56)
    last=lru_cache(maxsize=1)(lambda:paint(final))
    path=write_motion(cache,signature,end-start,lambda t:last() if t>=final else paint(t))
    motion_metadata(path,'diagram' if line else 'group',[[0,end-start]] if line else [],
                    [] if line else [beat for beat,_,_ in layers if beat])
    return path,rect,tier,events


def exhaust_sequence(parts,words,start,end,title_bottom,cache):
    assets={name:path for path,name,_,_ in parts}
    first=technical_subject(assets['EXHAUST MANIFOLD'])
    second=technical_subject(assets['DOWNPIPE'])
    core=technical_subject(assets['INTERCOOLER'])
    if first is None or second is None or core is None:return None
    n=end-start
    def at(phrases,fraction):
        value=phrase_at(phrases,words)
        return max(0,min(n-1,value-start if value is not None else round(n*fraction)))
    middle=at(('downpipes','downpipe','front pipes'),.24)
    switch=at(('front mount intercooler','intercooler','charge cooler'),.48)
    flow=at(('airflow','air flow','heat','hot air'),.74)
    if switch<=middle or n<24:return None
    flow=max(switch,flow)
    first=fit(first,421,374);second=fit(second,415,374);core=fit(core,732,273)
    backdrop=Image.new('RGBA',STAGE);pd=ImageDraw.Draw(backdrop)
    pd.rounded_rectangle((3,3,916,416),22,fill=DARK,outline='#405866',width=3)
    cy=105+(273-core.height)//2
    backdrop.alpha_composite(core,((920-core.width)//2,cy));axis=cy+core.height//2
    def render(t):
        if t<switch:
            im=Image.new('RGBA',STAGE)
            spread=min(1,max(0,(t-middle+4)/8))
            middle_x=460-round(215*spread)
            im.alpha_composite(first,(middle_x-first.width//2,(420-first.height)//2))
            if t>=middle:
                q=min(1,(t-middle+1)/6);part=second
                if q<1:
                    part=second.copy();part.putalpha(part.getchannel('A').point(lambda a:round(a*q)))
                composite_arriving_part(im,part,(690-second.width//2+round((1-q)*34),(420-second.height)//2),
                                        t-middle,'right')
            return im
        im=backdrop.copy()
        if t<flow:return im
        label(im,'HOT IN',(32,8,347,97),WARM);label(im,'COOL OUT',(564,8,889,97),COOL)
        d=ImageDraw.Draw(im)
        extent=round(31+min(1,(t-flow+1)/11)*853)
        d.line((30,axis,extent,axis),fill=DARK,width=19)
        for x in range(31,extent+1):
            q=min(1,max(0,(x-270)/385))
            color=tuple(round(a*(1-q)+b*q) for a,b in zip((255,149,78),(75,226,242)))
            d.line((x,axis-4,x,axis+4),fill=color)
        if extent>63:
            d.polygon([(extent,axis),(extent-21,axis-13),(extent-21,axis+13)],fill=COOL if extent>620 else WARM)
        if t-flow>=11:
            for offset in (0,.5):
                x=round(102+((t-flow-11)/29+offset)%1*699)
                d.polygon([(x,axis),(x-18,axis-11),(x-18,axis+11)],fill=WHITE,outline=DARK)
        return im
    signature=['exhaust exchange','isolated-arrivals-v1', [stamp(assets[k]) for k in ('EXHAUST MANIFOLD','DOWNPIPE','INTERCOOLER')],middle,switch,flow]
    source=write_motion(cache,signature,n,render)
    motion_metadata(source,'group',[[switch,n]],[middle])
    return source,stage_rect(title_bottom),False,[event(start+middle,'short',-14),event(start+switch,'short',-16)]


def dual_injection_table(visual):
    """A common cylinder section lets both spray locations accumulate at their spoken names."""
    return bool(re.search(r'剖面|剖视|cutaway|cross.section',visual,re.I)
                and re.search(r'缸内喷射|缸内直喷|direct inject',visual,re.I)
                and re.search(r'歧管喷射|进气道喷射|port inject',visual,re.I))


def dual_injection(words,start,end,title_bottom,cache):
    n=end-start
    def beat(terms,default):
        t=phrase_at(terms,words)
        return max(0,min(n-1,t-start if t is not None else round(default*n)))
    direct=beat(('direct','direct fuel injection'),.40)
    port=beat(('port injection','port'),.64)
    if n<24:direct=port=0
    base=Image.new('RGBA',STAGE);d=ImageDraw.Draw(base)
    d.rounded_rectangle((3,3,916,416),24,fill=DARK,outline='#405866',width=3)
    rail='#A3B7BA'
    d.polygon([(41,94),(173,94),(232,113),(295,151),(271,190),(215,154),(162,138),(41,138)],fill='#36535D')
    d.line([(41,94),(173,94),(232,113),(295,151)],fill=rail,width=7)
    d.line([(41,138),(162,138),(215,154),(271,190)],fill=rail,width=7)
    d.polygon([(197,203),(284,151),(368,149),(471,198),(471,359),(197,359)],fill='#28404C')
    d.line([(197,359),(197,203),(259,165)],fill=rail,width=8)
    d.line([(296,146),(368,149),(471,198),(471,359)],fill=rail,width=8)
    d.rounded_rectangle((206,290,462,342),radius=9,fill='#92A6A9',outline='#DFE4E3',width=4)
    for y in (308,321):d.line((211,y,458,y),fill='#47606C',width=4)
    d.line((330,341,320,392),fill=rail,width=16)
    for a,b,c,e in [(264,113,288,168),(385,125,362,173)]:
        d.line((a,b,c,e),fill='#D3DCDA',width=8);d.line((c-16,e+7,c+16,e-7),fill=WHITE,width=8)
    d.line((124,52,163,109),fill=COOL,width=19);d.line((151,88,163,109),fill=WHITE,width=11)
    d.line((475,151,433,201),fill=WARM,width=19);d.line((450,180,433,201),fill=WHITE,width=11)
    def draw(f):
        im=base.copy();dr=ImageDraw.Draw(im)
        for at,name,color,p,q,box in [
            (direct,'DIRECT',WARM,(430,205),(332,263),(523,54,894,157)),
            (port,'PORT',COOL,(166,112),(259,156),(523,224,894,326))]:
            if f<at:continue
            label(im,name,box,color)
            _,y,_,_=box
            label(im,'INJECTION',(547,y+90,872,y+149),WHITE)
            dx,dy=q[0]-p[0],q[1]-p[1];length=math.hypot(dx,dy);ux,uy=dx/length,dy/length
            dr.line((p,q),fill=color,width=8)
            for progress,size in [(1,24),(.10+.7*((f-at)%27)/27,17)]:
                x=p[0]+progress*dx;y=p[1]+progress*dy
                dr.polygon([(x,y),(x-size*ux-size*.50*uy,y-size*uy+size*.50*ux),
                            (x-size*ux+size*.50*uy,y-size*uy-size*.50*ux)],fill=color if progress==1 else WHITE,outline=DARK)
        return im
    dest=write_motion(cache,['dual injection',direct,port],n,draw)
    return dest,stage_rect(title_bottom),False,[]


def render_technical_hold(scene,cues,asset_dir,cache,start,end,words,title_bottom,allow_tiered):
    """Return a whole-row picture, its placement, presenter size and synchronized cues."""
    directory=Path(asset_dir);cache=Path(cache)
    visual=scene.get('visual','').split('人物')[0]
    if scene.get('fullscreen') or not cues or end<=start or any(c.get('kind')!='stage' or c.get('brand') or c.get('mobile_ready') for c in cues):
        return None
    if DETAIL.search(visual) or SEQUENTIAL.search(visual) or not stage_rect(title_bottom):
        return None
    metadata=[c['technical_hold'] for c in cues if c.get('technical_hold')]
    if metadata and (not isinstance(metadata[0],dict) or any(m!=metadata[0] for m in metadata)):return None
    mode=metadata[0].get('mode') if metadata else scene_mode(scene)
    if mode=='dual_injection' or (not mode and dual_injection_table(visual)):
        if any(c.get('parts') or c.get('callouts') or (c.get('flow') or {}).get('mode') not in (None,'transfer') for c in cues):return None
        return dual_injection(words,start,end,title_bottom,cache)
    if mode and mode not in ('pressure','avs'):return None
    if mode:
        path=state_input(mode,cues,directory)
        if not path:return None
        if any(c.get('parts') or c.get('callouts') or (c.get('flow') and c['flow'].get('mode')!='pressure') for c in cues):return None
        cut=technical_subject(path)
        if cut is None:return None
        render,timing,events=state_renderer(mode,cut,words,start,end)
        signature=[mode,stamp(path),timing]
        source=write_motion(cache,signature,end-start,render)
        return source,stage_rect(title_bottom),False,events
    if any(c.get('flow') or c.get('callouts') for c in cues):return None
    result=group_assets(scene,cues,directory,cache)
    if not result:return None
    parts,layout,route=result
    names={p[1] for p in parts}
    if names=={'EXHAUST MANIFOLD','DOWNPIPE','INTERCOOLER'} and (any(c.get('exhaust_exchange') for c in cues) or re.search(r'气流|热端|冷端|airflow|heat|cool|hot',visual,re.I)):
        return exhaust_sequence(parts,words,start,end,title_bottom,cache)
    if (layout=='tiered' or len(parts)>2) and not allow_tiered:
        if len(parts)>2:
            if not any(c.get('parts') for c in cues):return None
        else:layout='staggered'
    return accumulating(parts,layout,route,words,start,end,title_bottom,cache)
