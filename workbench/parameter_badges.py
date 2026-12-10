"""Recognize separately requested spec cards. Vehicle badges and physical parts use other paths."""
import json
import re
from pathlib import Path

from PIL import Image, ImageOps

STYLE = Path(__file__).resolve().parent / 'assets/style/xiaoxia'
MARKER = re.compile(
    r'(?:参数|性能|功率|扭矩|结果|规格|马力|基线|能力|原厂)(?:金属)?(?:铭牌|徽章|卡片?|牌)'
    r'|(?:独立|单独)(?:展示|出现|呈现|绘制)?(?:的)?(?:金属)?(?:铭牌|参数标签)'
    r'|\b(?:spec(?:ification)?|parameter|output|torque|performance|result)\s+(?:card|plaque|badge)\b',re.I)
VALUE = re.compile(
    r'(?<![A-Z0-9.])(?:[<>≈~]?\s*\d[\d,]*(?:\.\d+)?(?:\s*[–—-]\s*\d[\d,]*(?:\.\d+)?)?\+?\s*'
    r'(?:LB[ -]FT|KM/H|KMH|MPH|WHP|BHP|HP|PS|K[WM]|NM|LB|KG|RPM|PSI|BAR|SEC(?:ONDS?)?|S|L)'
    r'\b|\d+[ -]SPEED(?:\s+(?:MANUAL|AUTO(?:MATIC)?|AWD|DSG))?\b)',re.I|re.ASCII)
QUOTED = re.compile(r'[「“"]([^」”"\n]{1,80})[」”"]')
NEGATIVE = re.compile(r'不(?:要|用|做|显示|叠|加|出现|展示|需)?|禁止|无需|去掉|避免|\b(?:no|without|omit)\b',re.I)
SEQUENCE = re.compile(r'→|[①②③④⑤]|[，,；;。]?\s*(?:随后|后半句|接着|然后|再切|后切|再回|切回|切至)|[；;](?=\s*(?:主车|整车|回到|恢复))')
QUALIFIER = re.compile(r'\b(?:RATED|QUOTED|PUBLISHED|FACTORY FIGURE|NOT WHEEL POWER)\b',re.I)


def _standalone(text):
    marker=MARKER.search(text)
    if not marker:return False
    if re.search(r'(?:车身|车门|发动机|原厂|出厂)(?:金属)?铭牌|\b(?:VIN plate|OEM emblem|factory nameplate)\b',text,re.I):
        return False
    before=re.split(r'[；;。，,]',text[:marker.start()])[-1]
    if NEGATIVE.search(before) or re.search(r'主车[＋+与配]|叠在|覆盖在|车上(?:展示|显示)|车身(?:原装)?铭牌|\b(?:VIN|OEM emblem)\b',before,re.I):
        return False
    return True


def card_beats(scene):
    """Only an explicit visual-column card with actual copy can add a generation request."""
    visual=re.split(r'[。；;]\s*(?:人物|讲解人|主持人)',scene.get('visual',''),1)[0]
    if not MARKER.search(visual):return []
    speech=scene['narration'].split()
    if not speech:return []
    phases=[s.strip(' ，,；;。') for s in SEQUENCE.split(visual) if s.strip(' ，,；;。')]
    beats=[]
    found=False
    titles=scene.get('titles') or []
    for phase in phases:
        if not _standalone(phase):
            if re.search(r'(?:主车|整车|实景|赛道|发动机|引擎|轮廓|变速箱|涡轮|灯组|车辆|回到|车身|跟拍|局部|前侧|挡把|内饰|恢复上车|DSG)',phase):
                live=bool(re.search(r'全屏.{0,18}(?:实景|实拍|赛道|行驶)|封闭赛道|连续实景',phase))
                beats.append((phase,'full' if live else 'stage'))
            continue
        # Exclude later cautionary sentences and timings such as “约2秒” from card copy.
        shown=re.split(r'[。；;]|[，,](?:不能|不写|不做|不要|不得|禁止|无|避免)',phase,maxsplit=1)[0]
        quotes=QUOTED.findall(shown)
        metrics=list(dict.fromkeys(m.group().strip() for m in VALUE.finditer(shown)))
        if not metrics and not quotes:
            if len(phases)==1:
                metrics=[m.group().strip() for t in titles for m in VALUE.finditer(t)]
            if not metrics:continue
        copy=quotes or metrics
        if not quotes:
            # Restore a label that belongs to this exact figure (e.g. STOCK: 330 HP).
            exact=[t for t in titles if any(v.casefold() in t.casefold() for v in metrics)
                   and all(m.group().strip().casefold() in {v.casefold() for v in metrics} for m in VALUE.finditer(t))]
            if exact:copy=exact
        for title in titles:
            if QUALIFIER.search(title) and title.casefold() in phase.casefold() and title not in copy:
                copy=[*copy,title]
        if not quotes and len(copy)==1 and len(metrics)>1 and not all(val.casefold() in copy[0].casefold() for val in metrics):
            copy=metrics
        desc='\n'.join(dict.fromkeys(copy))
        beats.append((desc,'card-full' if '全屏' in phase or re.search(r'full[- ]screen',phase,re.I) else 'card'))
        found=True
    if not found:return []
    # Use the literal spoken words for each following cut wherever available.
    out=[]
    cursor=0
    for i,(desc,kind) in enumerate(beats[:len(speech)]):
        if i:
            words=set(re.findall(r'[A-Za-z0-9]+',desc.casefold()))
            matches=[j for j in range(cursor+1,len(speech)-len(beats)+i+1)
                     if re.sub(r'[^a-z0-9]','',speech[j].lower()) in words]
            approx=max(cursor+1,min(len(speech)-len(beats)+i,round(i*len(speech)/len(beats))))
            cursor=min(matches,key=lambda j:abs(j-approx)) if matches else approx
        out.append((' '.join(speech[cursor:cursor+3]),desc,kind))
    return out


def style_card(cache, copy, dest, *, flags, screen, chroma, generator, cutout, full=False, background=None, brief=''):
    style=json.loads((STYLE/'style.json').read_text(encoding='utf-8'))
    ref=STYLE/style['reference']
    prompt=('制作一枚可独立抠出的横向金属汽车参数牌，牌面正对镜头，牌宽约为牌高的2.6倍。'
            '输入参考图仅用于学习牌形、镀铬斜边、字形、高光和材质。按下面的本期文字重新设计；'
            '不要沿用参考图的数值、英文字样或商标。每行完整可读，保留每一个数字、符号、大小写及单位。'
            f'牌外保留均匀纯 {screen} 背景，四角留空，无地面、投影或水印。\n'
            +'\n'.join(style['rules'])+('\n镜头导演备注，仅用于材质与主次关系：'+brief if brief else '')
            +'\n本期实际牌面文字，仅限以下各行：\n'+copy)
    raw=generator(cache,'image2image',prompt,flags,ref)
    cutout(raw,dest,chroma)
    if full:
        with Image.open(dest) as im:
            plaque=im.convert('RGBA');plaque=plaque.crop(plaque.getchannel('A').getbbox())
        with Image.open(background or STYLE.parents[1]/'template/warm_gray.png') as bg:
            canvas=ImageOps.fit(bg.convert('RGBA'),(1080,1920))
        plaque.thumbnail((860,565),Image.Resampling.LANCZOS)
        canvas.alpha_composite(plaque,((1080-plaque.width)//2,510-plaque.height//2))
        canvas.convert('RGB').save(dest)
