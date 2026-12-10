"""Torqlyncars opens an explicitly labeled wheel-power hook beside its main vehicle."""
import math,re
from pathlib import Path
from PIL import Image
RECT=(281,79,518,294)
def rect(roof):
    if roof is None:return RECT
    # Account reference on 1080×1920: measured x width 523, top 97 and roof gap 16.
    bottom=round(roof)-16
    ink_top=round(97+(bottom-414)*.4)
    h=min(402,max(190,round((bottom-ink_top)/.946)))
    return (270,bottom-round(h*.972),540,h)
def power_hook(scene, account):
    if account!='torqlyncars' or len(scene.get('titles') or [])!=1:return None
    if not re.search(r'整车|車身|车身|四门|四門|前侧|前側|front.three|full.car',scene.get('visual',''),re.I):return None
    m=re.fullmatch(r'\s*([\d,]+(?:\.\d+)?\+?)\s+WHP\s*',scene['titles'][0],re.I)
    return m[1] if m else None

def badge_start(cue, words, fallback=0, *, value=None):
    """Synchronize the authored wheel-power figure with the audible number."""
    explicit=cue.get('opening_badge_on_word')
    target=explicit or value
    if not target:
        return fallback
    def key(value):
        return re.sub(r'[^\w.]','',str(value).casefold().strip().strip('.'))
    matches=[w for w in words if any(key(w.get(name,''))==key(target) for name in ('word','spoken','text'))]
    if len(matches)!=1:
        if explicit:
            raise ValueError(f'片头成绩亮起词必须在本镜唯一出现：{target}')
        return fallback
    return max(fallback,math.ceil(float(matches[0]['start'])*30-1e-7))
def badge(value,folder):
    from red_dyno import render_badge
    file=Path(folder)/('torqlyn_hook_'+value.replace(',','')+'_whp.png')
    render_badge(value,'WHP',file)
    return file
def stamp(canvas,value,folder,roof=None):
    x,y,w,h=rect(roof)
    with Image.open(badge(value,folder)) as im:
        canvas.alpha_composite(im.convert('RGBA').resize((w,h),Image.Resampling.LANCZOS),(x,y))
