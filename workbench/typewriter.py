"""Render frame-exact B/C typography with a fixed baseline and an advancing caret."""
from itertools import combinations
from pathlib import Path
import json,hashlib,math,subprocess,os
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from shotcut import media_tool
FONTS=Path(__file__).resolve().parent/'assets/type'
RGBA= lambda size:Image.new('RGBA',size)
def alpha(im,threshold=16):
 return im.getchannel('A').point(lambda a:255 if a>=threshold else 0).getbbox()
def resz(im,size):
 if im.size==size:return im
 return im.convert('RGBa').resize(size,Image.Resampling.LANCZOS).convert('RGBA')
def crop_at(im,bb):return im.crop(bb)
def widen(bb,pad):return bb[0]-pad,bb[1]-pad,bb[2]+pad,bb[3]+pad
def count(s):return sum(not c.isspace() for c in s)

def glyph_counts(characters, last):
    """Number of animated characters visible on each frame through the final key."""
    if characters < 1 or last < 0:
        return []
    partial = [min(characters - 1, 1 + round((characters - 1) * f / last))
               for f in range(last)]
    return [*partial, characters]


def reveal_frames(counts):
    return [f for f, (before, after) in enumerate(zip([0, *counts], counts)) if after > before]


def prefix(s,n):
 for i,c in enumerate(s):
  if not c.isspace():
   if n==0:return s[:i].rstrip()
   n-=1
 return s
class Line:
 def __init__(self,text,px,mode,stripes=False,size_ref=None,font_path=None):
  self.text=text; self.mode=mode; self.px=px; self.stripes=stripes
  path='ROBOTO/Roboto-Black.ttf' if mode.startswith('b_') else ('POPPINS/POPPINS-EXTRABOLDITALIC.TTF' if mode=='amber' else 'POPPINS/POPPINS-BLACKITALIC.TTF')
  self.face=ImageFont.truetype(str(font_path or FONTS/Path(path).name),px)
  self.box=self.face.getbbox(text.replace('↔','    '),anchor='ls')
  self.pad=64; self.stripe_w=round(px*.57) if stripes else 0
  self.size=(self.box[2]-self.box[0]+self.pad*2+self.stripe_w,self.box[3]-self.box[1]+self.pad*2)
  if size_ref is None:size_ref=255 if mode=='b_yellow' else 204
  self.ref=size_ref
  self.full_canvas=self.ink(text)
  self.ink16=alpha(self.full_canvas)
  self.crop=widen(alpha(self.full_canvas,18 if mode.startswith('b_') else 6),12)
  self.full=self.full_canvas.crop(self.crop)
 def ink(self,text):
  if not text:return RGBA(self.size)
  px=self.px
  if self.mode=='b_blue':
   u=px/self.ref
   layers=[('#5C43E3',16,(5,10),10,238),('#311389',11,(3,6),4,205),('#FFFFFF',10,(0,0),0,255),('#0577F5',0,(0,0),0,255)]
  elif self.mode=='b_yellow':
   u=px/self.ref
   layers=[('#101019',16,(5,13),6,148),('#08080C',17,(3,4),0,255),('#08080C',16,(0,0),0,255),('#FFDE00',0,(0,0),0,255)]
  elif self.mode in ('ivory','amber'):
   u=px/125
   layers=[('#101729',7,(4,7),0,255),('#101729',7,(2,4),0,255),('#101729',7,(0,0),0,255),('#FF592D',4.9,(4,7),0,255),('#FF592D',4.9,(2,4),0,255),('#101729',4.3,(0,0),0,255),('#FFF6DF' if self.mode=='ivory' else '#FFCD60',0,(0,0),0,255)]
  else:raise ValueError(self.mode)
  im=RGBA(self.size)
  for co,sw,(dx,dy),blur,opacity in layers:
   mask=Image.new('L',self.size); d=ImageDraw.Draw(mask)
   pos=(self.pad-self.box[0]+self.stripe_w+round(dx*u),self.pad-self.box[1]+round(dy*u))
   expanded=text.replace('↔','    ')
   d.text(pos,expanded,font=self.face,anchor='ls',fill=opacity,stroke_width=round(sw*u),stroke_fill=opacity)
   for k,ch in enumerate(text):
    if ch!='↔':continue
    x=pos[0]+self.face.getlength(text[:k].replace('↔','    '))+px*.06
    width=self.face.getlength('    ')-px*.12; cy=pos[1]-px*.35
    tip=px*.14; shaft=px*.052; head=px*.15
    pts=[(x,cy),(x+tip,cy-head),(x+tip,cy-shaft),(x+width-tip,cy-shaft),(x+width-tip,cy-head),(x+width,cy),(x+width-tip,cy+head),(x+width-tip,cy+shaft),(x+tip,cy+shaft),(x+tip,cy+head)]
    pts=[(round(a),round(b)) for a,b in pts];d.polygon(pts,fill=opacity)
    if sw:d.line(pts+[pts[0]],fill=opacity,width=max(1,round(2*sw*u)),joint='curve')
   if blur:mask=mask.filter(ImageFilter.GaussianBlur(blur*u))
   l=Image.new('RGBA',self.size,co);l.putalpha(mask);im.alpha_composite(l)
  if self.stripes:
   dr=ImageDraw.Draw(im);hh=self.box[3]-self.box[1];barh=round(hh*.56);barw=px*.097;slant=px*.108
   Y=self.pad+(hh-barh)*.48
   for i,c in enumerate(('#CA312B','#FF6230','#FFC256')):
    x=self.pad+i*(barw*.90)
    v=[(x+slant,Y),(x+slant+barw,Y),(x+barw,Y+barh),(x,Y+barh)]
    v=[(round(x),round(y)) for x,y in v];dr.polygon(v,fill=c);dr.line(v+[v[0]],fill='#101729',width=max(1,round(px*.016)),joint='curve')
  return im
 def part(self,num):
  if num>=count(self.text):return self.full
  return self.ink(prefix(self.text,num)).crop(self.crop)

def split_lines(text):
    parts=text.split()
    if len(parts)>1 and len(parts[0])==4 and parts[0].isdigit():
        return [parts[0], ' '.join(parts[1:])]
    if len(text)<=19 or len(parts)<=1:return [text]
    split=min(range(1,len(parts)),key=lambda k:abs(len(' '.join(parts[:k]))-len(' '.join(parts[k:]))))
    return [' '.join(parts[:split]),' '.join(parts[split:])]

def responsive_lines(text, style, height):
    """Choose a readable break using the actual face and the available ink height."""
    words = text.split()
    face = ImageFont.truetype(str(FONTS / ('Roboto-Black.ttf' if style == 'B' else 'POPPINS-BLACKITALIC.TTF')), 100)
    if len(words) < 2 or len(words) > 40:
        return split_lines(text)
    best, score = [text], float('-inf')
    # Avoid breaking paired numbers, comparators or units onto a line of their own.
    widths = {}
    max_lines = 2 if count(text) <= 21 else 3
    for n in range(1, min(max_lines, len(words)) + 1):
        for breaks in combinations(range(1, len(words)), n - 1):
            spans = (0, *breaks, len(words))
            lines = [' '.join(words[a:b]).strip(' •') for a, b in zip(spans, spans[1:])]
            if any(not t or t in ('<', '>', 'vs', '&') for t in lines):
                continue
            for line in lines:
                if line not in widths:
                    widths[line] = max(1, face.getlength(line))
            sizes = [min(171, 845 * 84 / (widths[t]+18)) for t in lines]
            sizes = [min(size, min(sizes)*1.6) for size in sizes]
            scale = min(1, (height - 9*(n-1)) / sum(sizes))
            sizes = [v*scale for v in sizes]
            value = .55*min(sizes) + .45*sum(sizes)/n + .16*sum(sizes) - 7*(n-1)
            if n > 1 and len(lines[-1]) <= 4:
                value -= 26
            value -= .23*(max(sizes)-min(sizes))
            for i in breaks:
                if words[i-1] in ('<','>','vs'):
                    value += 30
                if words[i-1].lower() in ('a','the','of','to'):
                    value -= 32
                if words[i].upper() in ('HP','LB','LB-FT','MPH','FT','S','<','>','&','VS'):
                    value -= 52
                if words[i-1] == '•' or words[i] == '•':
                    value += 15
                if words[i-1].isdigit() and len(words[i-1]) == 4:
                    value -= 24
            if value > score:
                best, score = lines, value
    return best


def fitted_boxes(lines, height):
    # Size each line separately, then shrink the group proportionally if space is tight.
    gap = 10
    scales = [min(848/(line.ink16[2]-line.ink16[0]), 174/(line.ink16[3]-line.ink16[1])) for line in lines]
    sizes = [scale*(line.ink16[3]-line.ink16[1]) for line, scale in zip(lines, scales)]
    cap = min(sizes)*1.8
    heights = [min(v,cap) for v in sizes]
    factor = min(1, (height-gap*(len(lines)-1))/sum(heights))
    boxes = []
    y = 14
    for line, h in zip(lines, heights):
        scale = h*factor/(line.ink16[3]-line.ink16[1])
        # Long three-line labels can use more of the horizontal safe area.
        stretch = min(1.18, 848 / ((line.ink16[2]-line.ink16[0])*scale))
        w = max(1,round(line.full.width*scale*stretch))
        h = max(1,round(line.full.height*scale))
        boxes.append(((904-w)//2, y-round((line.ink16[1]-line.crop[1])*scale), w, h))
        y += round(scale*(line.ink16[3]-line.ink16[1])) + gap
    return 904, 2*math.ceil((y-gap+14)/2), boxes


def metal_sweep(image, frame, span):
    """Pass one diagonal specular highlight across the plate under the finished lettering."""
    pixels = np.array(image)
    rgb = pixels[:, :, :3].astype(np.float32)
    height, width = rgb.shape[:2]
    y, x = np.ogrid[:height, :width]
    # The plate's base ink is #18212B. Restrict the pass to that ink so the
    # stroke, transparent corners and smaller line of qualifying text stay crisp.
    plate_distance = np.max(np.abs(rgb - (24, 33, 43)), axis=2)
    plate = np.clip(1 - plate_distance / 5, 0, 1) * (pixels[:, :, 3] == 255)
    spread = max(14, width * .041)
    travel = width + 6 * spread
    center = frame / (span - 1) * travel - 3 * spread
    delta = (x + .40 * (y - height / 2) - center) / spread
    highlight = .22 * np.exp(-.5 * delta**2) + .13 * np.exp(-.5 * (delta / .21)**2)
    blend = (highlight * plate)[:, :, None]
    pixels[:, :, :3] = np.rint(rgb + ((189, 221, 235) - rgb) * blend).astype(np.uint8)
    return Image.fromarray(pixels)


def title_still(label, style, font_path, font_size, qualifier=None, metal=False, *, wrap=False, fit_height=None):
    return _render_title(None, label, style, 30, qualifier, metal, font_path=font_path, font_size=font_size, wrap=wrap, fit_height=fit_height)


def title_movie(folder, label, style, duration, qualifier=None, metal=False, *, sweep=False, wrap=False,
                font_path=None, font_size=None, fit_height=None):
    return _render_title(Path(folder), label, style, duration, qualifier, metal, sweep=sweep, wrap=wrap,
                         font_path=font_path, font_size=font_size, fit_height=fit_height)


def _render_title(folder, label, style, duration, qualifier, metal, *, sweep=False, wrap=False,
                  font_path=None, font_size=None, fit_height=None):
    if duration < 1 or not label.strip():
        raise ValueError("A typewriter title needs visible text and at least one frame")
    signature=[label,style,duration,qualifier,metal,sweep,10]
    if fit_height is not None:
        signature.extend(('responsive-2', fit_height))
    if wrap:
        signature.append('two-lines')
    if folder is not None:
        folder.mkdir(parents=True,exist_ok=True)
        if font_size is not None or font_path:
            face_hash=hashlib.sha256(Path(font_path).read_bytes()).hexdigest() if font_path else None
            signature.extend(('workbench-font-v1',face_hash,font_size))
        ident=hashlib.sha256(json.dumps(signature,ensure_ascii=False).encode()).hexdigest()[:16]
        target=folder/f"{ident}_{style}.mov";meta=target.with_suffix('.json')
        if target.is_file() and meta.is_file():
            vals=json.loads(meta.read_text(encoding='utf-8-sig'));return target,vals
    texts=split_lines(label) if not qualifier else [label,qualifier]
    if fit_height is not None and not qualifier:
        texts = responsive_lines(label,style,fit_height)
    if wrap and len(texts)==1 and len(label.split())>1:
        parts=label.split()
        split=min(range(1,len(parts)),key=lambda i:abs(len(' '.join(parts[:i]))-len(' '.join(parts[i:]))))
        texts=[' '.join(parts[:split]),' '.join(parts[split:])]
    text_lines=[]
    for i,txt in enumerate(texts):
        primary=len(texts)==1 or (i==0 if qualifier else i>=1)
        color=('b_yellow' if primary else 'b_blue') if style=='B' else ('ivory' if primary else 'amber')
        sz=174 if primary else (138 if qualifier else 157)
        text_lines.append(Line(txt,sz,color,stripes=style=='C' and i==0 and not metal,font_path=font_path))
    gap=0 if len(texts)==1 else -15
    native_width=max(l.full.width for l in text_lines)+8
    native_height=sum(l.full.height for l in text_lines)+gap*(len(texts)-1)
    goal_w=922 if not metal else 860
    goal_h=127 if len(texts)==1 else 160
    # A broad numeric headline reads at phone size. Short identifiers keep natural proportions.
    scale=min(goal_w/native_width,goal_h/native_height)
    sx=min(scale*(1.30 if qualifier else 1.10),goal_w/native_width);sy=scale
    if font_size is not None:
        # Limit only overlong labels; short text retains the chosen em size.
        from frame_guides import TEXT_WIDTH
        available_width=TEXT_WIDTH-48
        sy=sx=min(float(font_size)/174, available_width/native_width, 235/native_height)
    widths=[max(1,round(l.full.width*sx)) for l in text_lines]
    wh=[(w,round(l.full.height*sy)) for w,l in zip(widths,text_lines)]
    pad=round(26 if metal else 13)
    W=math.ceil((max(widths)+pad*2+12)/2)*2
    H=math.ceil((round(native_height*sy)+pad*(.85 if metal else .5))/2)*2
    Y=round((H-native_height*sy)/2)
    boxes=[]
    for w,h in wh:
        boxes.append(((W-w)//2,Y,w,h));Y+=h+round(gap*sy)
    if fit_height is not None:
        W,H,boxes=fitted_boxes(text_lines,fit_height)
    # Each step creates whole glyphs. Qualification is present on every frame including the first.
    n=sum(count(txt) for txt in (texts[:1] if qualifier else texts))
    last=min(duration-1,max(3,min(10,round(duration*.20),round(n*.63)))) if n>1 else 0
    counts=glyph_counts(n,last)
    def plate():
        im=Image.new('RGBA',(W,H));dr=ImageDraw.Draw(im)
        if not metal:return im
        sl=min(19,H//6); shape=[(sl,1),(W-2,1),(W-2,H-sl),(W-sl-1,H-2),(1,H-2),(1,sl)]
        dr.polygon(shape,fill='#18212B');dr.line(shape+[shape[0]],fill='#8398A7',width=3,joint='curve')
        dr.line((sl+2,4,W-9,4),fill='#D3DFE5',width=2);dr.line((sl,H-6,W-sl-2,H-6),fill='#536475',width=2)
        return im
    bg=plate();ret={}
    def glyphs(num,caret):
        ck=(num,caret)
        if ck in ret:return ret[ck]
        im=bg.copy();remaining=num
        for i,(l,(x,y,w,h)) in enumerate(zip(text_lines,boxes)):
            fixed=bool(qualifier and i==1);nn=count(l.text) if fixed else min(max(0,remaining),count(l.text))
            if nn:
                ink=resz(l.part(nn),(w,h));im.alpha_composite(ink,(x,y))
                if caret and not fixed and 0<remaining<=count(l.text):
                    bb=alpha(ink,80)
                    if bb:
                        tx=min(W-6,x+bb[2]+2);t=y+max(5,int(h*.16));b=y+h-max(6,int(h*.16))
                        if t<b: ImageDraw.Draw(im).rounded_rectangle((tx,t,tx+max(3,round(h*.057)),b),1,fill='#FFDE00' if style=='B' else '#FF692E',outline='#15212C')
            if not fixed:remaining-=nn
        ret[ck]=im;return im
    if folder is None:
        return glyphs(n,False)
    tmp=target.with_suffix('.part.mov')
    args=[media_tool('ffmpeg'),'-v','error','-y','-nostdin','-f','rawvideo','-pixel_format','rgba','-video_size',f'{W}x{H}','-framerate','30','-i','pipe:0','-an','-c:v','qtrle','-pix_fmt','argb','-threads','1','-movflags','+faststart',str(tmp)]
    p=subprocess.Popen(args,stdin=subprocess.PIPE)
    last_step=None;raw=None
    sweep_start=last+8
    sweep_stop=sweep_start+16
    has_sweep=bool(sweep and metal and duration>=sweep_stop+9)
    try:
        for f in range(duration):
            num=counts[min(f,last)]
            shimmer=has_sweep and sweep_start<=f<sweep_stop
            key=(num,f<last,f if shimmer else None)
            if key!=last_step:
                im=glyphs(num,f<last)
                if shimmer:
                    im=metal_sweep(im,f-sweep_start,sweep_stop-sweep_start)
                raw=im.tobytes();last_step=key
            p.stdin.write(raw)
        p.stdin.close()
        if p.wait():raise RuntimeError("Could not encode "+label)
    finally:
        if p.poll() is None:p.kill();p.wait()
    os.replace(tmp,target)
    info={'width':W,'height':H,'fully_visible_frame':last,'reveal_frames':reveal_frames(counts),
          'duration':duration,'style':style,'text':label,'qualifier':qualifier,'metal':metal,
          'sweep_frames':[sweep_start,sweep_stop] if has_sweep else None}
    info['lines']=texts
    meta_tmp=meta.with_suffix('.part.json')
    meta_tmp.write_text(json.dumps(info,ensure_ascii=False), encoding='utf-8');os.replace(meta_tmp,meta)
    return target,info
