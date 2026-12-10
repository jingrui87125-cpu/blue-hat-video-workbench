"""Torqlyncars dyno results: literal source measurements, ordered by the narrator.

An original graphic derived from the account's chrome figures and scarlet trim.
No historical HP/STOCK plate or implied factory data are drawn into wheel results.
"""
import functools,hashlib,json,re
from pathlib import Path
import numpy as np
from PIL import Image,ImageDraw,ImageFont,ImageFilter

VERSION='red-dyno-3-exact-pairs'
HERE=Path(__file__).resolve().parent
FONT=HERE/'assets/type/POPPINS-BLACKITALIC.TTF'
SMALL=HERE/'assets/template/RobotoCondensed-Black.ttf'
NUMBER=r'\d+(?:,\d{3})*(?:\.\d+)?'
SEPARATOR=r'(?:\s+at\s+|\s*[·•/|,:：–—@-]\s*|\s+)'
PAIR=re.compile(rf'(?<![\d,.])(?:(?P<pressure>{NUMBER})\s*PSI{SEPARATOR}(?P<power>{NUMBER})\s*WHP'
                rf'|(?P<reverse_power>{NUMBER})\s*WHP{SEPARATOR}(?P<reverse_pressure>{NUMBER})\s*PSI)\b',re.I)


def measure_pairs(labels):
    return tuple(
        (match['pressure'] or match['reverse_pressure'],match['power'] or match['reverse_power'])
        for label in labels for match in PAIR.finditer(label)
    )


def number_anchor(value, narration):
    key=value.replace(',','')
    return next((m[0] for m in re.finditer(rf'(?<![\d,.]){NUMBER}(?!\d|[.,]\d)', narration)
                 if m[0].replace(',','')==key),None)


def measure_rows(script):
    last=();plan={}
    for s in script['scenes']:
        pairs=measure_pairs(s.get('titles',[]))
        visual=s.get('visual','')
        follow=re.search(r'(?:三|3|两|二|2|各|多)\s*[檔档組组].{0,8}(?:並排|并排|并列|並列|同屏)',visual)
        begin=re.search(r'数[据據]卡|成[绩績]卡|测功卡|測功卡|dyno card',visual,re.I)
        if follow and pairs and last:
            # A missing value is never guessed from a nearby narration number.
            all_pairs=tuple(dict.fromkeys((*last,*pairs)))
            declared=re.search(r'([三3两二2])\s*[檔档組组]',visual)
            target=3 if declared and declared[1] in '三3' else 2 if declared else len(all_pairs)
            if len(all_pairs)!=target or not (2<=target<=3):
                raise ValueError(f"第{s['id']}行要求并列测功成绩，但表内完整 PSI/WHP 配对数量不符。")
            out=[(s['narration'].split()[0],all_pairs,len(last),'table')]
            for idx,pair in enumerate(all_pairs[len(last):],len(last)+1):
                anchor=number_anchor(pair[1],s['narration'])
                if not anchor:raise ValueError(f"第{s['id']}行未找到可对应的测功数字 {pair[1]}。")
                out.append((anchor,all_pairs,idx,'table'))
            plan[s['id']]=out
        elif begin and len(pairs)==1 and re.search(r'dyno|测功|測功',s.get('narration','')+' '+visual,re.I):
            anchor=number_anchor(pairs[0][1],s['narration'])
            if not anchor:
                raise ValueError(f"第{s['id']}行的测功成绩无法对应到本行口播。")
            plan[s['id']]=[(s['narration'].split()[0],pairs,0,'solo'),(anchor,pairs,1,'solo')]
        last=pairs if s['id'] in plan else ()
    return plan

@functools.lru_cache(maxsize=1)
def plate():
    W,H=900,495
    im=Image.new('RGBA',(W,H))
    X=np.linspace(0,1,W)[None,:];Y=np.linspace(0,1,H)[:,None]
    rng=np.random.default_rng(921);grain=rng.normal(0,.009,(H,W))+rng.normal(0,.006,(H,1))
    def band(points,base,rim=0):
        m=Image.new('L',(W,H));ImageDraw.Draw(m).polygon(points,fill=255)
        a=np.stack([np.broadcast_to(v,(H,W)) for v in base],axis=2)
        z=Image.fromarray(np.uint8(np.clip(a+grain[:,:,None]*170,0,255)),'RGB').convert('RGBA');im.paste(z,(0,0),m)
    def pts(i):
        return [(96+i,11+i),(847-i,11+i),(891-i,55+i),(814-i,428-i),(766-i,478-i),(62+i,478-i),(10+i,424-i),(58+i,75+i)]
    y=np.clip(Y*.64+X*.36,0,1)
    c=np.interp(y,[0,.12,.23,.42,.5,.59,.67,.86,1],[61,249,107,241,34,174,229,104,41])
    band(pts(0),(c,c,c+2));band(pts(9),(c*.29,c*.28,c*.27))
    r=144+110*np.sin((X*.65+Y*.3)*np.pi*1.35)**4
    band(pts(14),(r,2+3*Y,2+3*Y))
    t=22+29*(1-Y)**3+11*np.exp(-((X-.84)/.17)**2)
    band(pts(24),(t+1,t,t+3))
    p=ImageDraw.Draw(im)
    p.polygon([(139,25),(730,25),(710,37),(121,37)],fill=(233,23,26))
    p.polygon([(148,29),(667,29),(654,33),(138,33)],fill=(255,190,178))
    for x in (650,680,710):p.polygon([(x,440),(x+22,440),(x+3,459),(x-19,459)],fill=(189,10,11))
    return im

@functools.lru_cache(maxsize=128)
def mask(text,style):
    f=ImageFont.truetype(str(FONT if style=='metal' else SMALL),320)
    l,t,r,b=f.getbbox(text);m=Image.new('L',(r-l+10,b-t+10));ImageDraw.Draw(m).text((5-l,5-t),text,font=f,fill=255)
    return m.crop(m.getbbox())
def text(im,word,box,metal=False):
    x,y,w,h=box;m=mask(word,'metal' if metal else 'flat')
    # Preserve substantial stroke weight in both three/four digit values.
    aspect=m.width/m.height;ww=min(w,round(h*aspect*1.22));hh=min(h,round(w/aspect*1.22))
    m=m.resize((ww,hh),Image.Resampling.LANCZOS);x+=int((w-ww)/2);y+=int((h-hh)/2)
    shadow=m.filter(ImageFilter.MaxFilter(9 if metal else 3)).filter(ImageFilter.GaussianBlur(2))
    im.paste((3,3,4,255),(x+3,y+6,x+ww+3,y+hh+6),shadow)
    if metal:
        yy=np.linspace(0,1,hh)[:,None];xx=np.linspace(0,1,ww)[None,:];z=np.clip(yy+.065*xx,0,1)
        c=np.interp(z,[0,.10,.32,.45,.47,.57,.74,.81,.92,1],[229,254,252,190,94,123,212,248,177,210])
        ink=Image.fromarray(np.uint8(np.stack([c,np.clip(c+1,0,255),np.clip(c+3,0,255)],axis=2)),'RGB').convert('RGBA')
        im.paste((249,249,251,255),(x,y,x+ww,y+hh),m.filter(ImageFilter.MaxFilter(3)))
        im.paste(ink,(x,y),m)
    else:im.paste((255,252,247,255),(x,y,x+ww,y+hh),m)
def badge(value,unit,condition=None):
    img=plate().copy()
    text(img,value,(123,47,697,231 if not condition else 191),True)
    if condition:
        text(img,unit,(162,242,567,74))
        ImageDraw.Draw(img).polygon([(142,324),(729,324),(707,415),(121,415)],fill=(149,3,9))
        text(img,condition,(146,335,555,65))
    else:text(img,unit,(153,290,570,106))
    return img
def render_badge(value,unit,path,condition=None):
    if not re.fullmatch(r'[\d,.]+\+?',str(value)) or unit not in ('WHP','HP','PS','MI'):raise ValueError('Unsupported badge text')
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);badge(str(value),unit,condition).save(path);return path
def render_stage(pairs,visible,layout,dest,results_label='DYNO RESULTS'):
    im=Image.new('RGBA',(1840,840))
    if layout=='solo':
        # No historic dyno video was supplied. This is an explicitly marked illustration.
        box=(442,60,954,515)
        if visible:
            graphic=badge(pairs[0][1],'WHP',pairs[0][0]+' PSI').resize((box[2],box[3]),Image.Resampling.LANCZOS)
            im.alpha_composite(graphic,(box[0],box[1]))
        else:
            ImageDraw.Draw(im).rounded_rectangle((492,156,1348,508),radius=38,fill=(30,30,33,255))
            text(im,'DYNO TEST',(516,235,808,163),True)
        m=ImageDraw.Draw(im);m.rounded_rectangle((356,607,1484,716),radius=15,fill=(23,26,28,245))
        text(im,results_label if visible else 'SIMULATION',(400,625,1040,65))
    else:
        n=len(pairs);w=round(1770/n);h=round(w*.55)
        for j,(pressure,power) in enumerate(pairs[:visible]):
            tile=badge(power,'WHP',pressure+' PSI').resize((w,h),Image.Resampling.LANCZOS)
            im.alpha_composite(tile,(36+j*w,round((840-h)/2)-44))
        m=ImageDraw.Draw(im);m.rounded_rectangle((356,610,1484,712),radius=16,fill=(23,26,28,247))
        text(im,results_label,(400,628,1040,61))
    im.resize((920,420),Image.Resampling.LANCZOS).save(dest)
def emit_assets(script,destination):
    destination=Path(destination);destination.mkdir(parents=True,exist_ok=True);out={}
    scenes={scene['id']:scene for scene in script['scenes']}
    for row,items in measure_rows(script).items():
        scene=scenes[row]
        attribution=' '.join([scene.get('narration',''),scene.get('visual',''),*scene.get('titles',())])
        owner=bool(re.search(r'\bowner(?:[- ]+reported|\s+(?:said|says|logged|measured))|车主(?:报告|提供)|車主(?:報告|提供)',attribution,re.I))
        label='OWNER-REPORTED DYNO RESULTS' if owner else 'DYNO RESULTS'
        cues=[]
        for i,(anchor,pairs,n,mode) in enumerate(items,1):
            key=hashlib.sha256(json.dumps([VERSION,pairs,n,mode,label]).encode()).hexdigest()[:12]
            file=destination/f'dyno_{row:02}_{i}_{key}.png'
            render_stage(pairs,n,mode,file,label)
            labels=[f'{p} PSI · {v} WHP' for p,v in pairs]
            cues.append(dict(anchor=anchor,description='Dynojet wheel-power results / '+', '.join(labels[:n]),
                             subject='dyno_measurement',view='spec',kind='stage',path=file.name,mobile_ready=True,keep_cut=True,
                             fixed_stage=True,motion_role='diagram',burned_labels=labels,dyno_visible=n,dyno_pairs=list(pairs[:n])))
            if n and i>1:cues[-1]['exact_reveal_word']=anchor
        out[row]=cues
    return out
