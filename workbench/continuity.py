"""Keep an established vehicle view until narration introduces a different visual subject."""
import hashlib
import math
import os
from pathlib import Path
from frame_guides import ACTION
import re
import tempfile

from PIL import Image

from brand_layout import VEHICLE_ALPHA_FLOOR, trim_vehicle


STILLS = {'.png', '.webp', '.tif', '.tiff', '.bmp', '.jpg', '.jpeg'}
VEHICLE_VIEWS = re.compile(
    r'^(?:open(?:ing)?|hero|front|rear|side|sideview|profile|identity|sleeper|output|'
    r'stock_bodywork|front_?45|rear_?45|three_quarter)(?:_view)?$', re.I)
VIEW_WORDS = re.compile(r'正侧|前侧|后侧|侧面|整车|完整车身|侧视|front[ -]quarter|rear[ -]quarter|side profile|whole vehicle',re.I)


def portrait_badge(cue):
    return bool(cue.get('brand') or re.fullmatch(r'(?:[a-f0-9]{12}_)?17_close',Path(cue['path']).stem))


def car_key(cue, *, include_kept=False):
    """A manufacturer badge, wheel, RWD diagram, or competitor is a distinct subject."""
    if cue.get('kind')!='stage' or cue.get('mobile_ready') or (cue.get('keep_cut') and not include_kept):
        return None
    if any(cue.get(k) for k in ('flow','parts','callouts','technical_hold','parts_flow','detail')):
        return None
    if Path(cue['path']).suffix.lower() not in STILLS:
        return None
    name=re.sub(r'^(?:[a-f0-9]{12}_)?(?:\d+[ _-]+)?','',Path(cue['path']).stem)
    subject=cue.get('subject')
    if subject and subject not in ('hero','vehicle','main_vehicle'):
        return None
    if portrait_badge(cue) or cue.get('vehicle') or subject or VEHICLE_VIEWS.fullmatch(name):
        return ('vehicle',str(cue.get('vehicle_id') or 'main'))
    description=cue.get('description','')
    if VIEW_WORDS.search(description) and not re.search(r'特写|局部|切至|依次|[→＋+]|close.up|detail|wheel|引擎|发动机|后驱|轮毂|铭牌|竞品|比较|同框',description,re.I):
        return ('vehicle',str(cue.get('vehicle_id') or 'main'))
    return None


# The first description is the asset detail, the second the words that justify a cut-in.
DETAIL_WORDS = (
    (r'headlamp|headlight|灯组|大灯', r'headlights?|headlamps?|lamps?'),
    (r'taillamp|taillight|尾灯', r'taillights?|tail lights?'),
    (r'compressor wheel|inducer|叶轮', r'compressor wheel|inducer|impeller|blades?'),
    (r'engine banks?|气缸列', r'cylinder banks?|bank angle|cylinder angle'),
    (r'tread|胎纹|胎面', r'tread|contact patch|performance t[iy]res?|grip|traction'),
)
COMPONENT = re.compile(r'^(?:\d+[ _-]+)?(engine|turbo|piston|damper|wheel|gearbox|intercooler|manifold|transmission)'
                       r'(?:_(?:front|rear|side|profile|three_quarter|angle|view|top|left|right|45|[0-9]+))*$',re.I)


def optional_detail(cue,spoken):
    if cue.get('kind')!='stage' or cue.get('keep_cut') or cue.get('mobile_ready'):
        return False
    marker=(Path(cue['path']).stem+' '+cue.get('description','')).replace('_',' ')
    return any(re.search(asset,marker,re.I) and not re.search(narrated,spoken,re.I)
               for asset,narrated in DETAIL_WORDS)


def component_key(cue):
    if any(cue.get(k) for k in ('technical_hold','parts','flow','callouts','detail','parts_flow')):
        return None
    if Path(cue['path']).suffix.lower() not in STILLS:
        return None
    subject=cue.get('subject','')
    if cue.get('view') and subject in ('engine','turbo','piston','damper','gearbox','wheel','intercooler','transmission','manifold'):
        return (subject,cue.get('vehicle_id',''))
    match=COMPONENT.fullmatch(Path(cue['path']).stem)
    # Numbered assets can represent different quantities or steps. Match only known camera directions.
    if match and re.search(r'front|side|profile|rear|angle|view|left|right|top|45',Path(cue['path']).stem,re.I):
        return match[1].lower(),cue.get('vehicle_id','')
    return None


def vehicle_angle(cue):
    """Hold only matching resolved photographs, including a supplied custom angle."""
    brand=cue.get('brand') or {}
    vehicle=cue.get('vehicle') or brand.get('vehicle')
    if isinstance(vehicle,dict):
        vehicle=vehicle.get('path')
    return cue.get('view'),vehicle


def same_stage(previous,current):
    if previous.get('kind')!='stage' or current.get('kind')!='stage':
        return False
    if any(cue.get('keep_cut') or cue.get('mobile_ready') for cue in (previous,current)):
        return False
    if portrait_badge(current) and not portrait_badge(previous):
        return False
    pk=car_key(previous)
    if pk and pk==car_key(current):
        return vehicle_angle(previous)==vehicle_angle(current)
    part=component_key(current)
    if part:
        previous_part=component_key(previous)
        if previous_part is None and re.fullmatch(r'(?:\d+_)?'+re.escape(part[0]),Path(previous['path']).stem,re.I):
            previous_part=part[0],previous.get('vehicle_id','')
        if part==previous_part:
            return True
    if current['path']==previous['path'] and Path(current['path']).suffix.lower() in STILLS:
        return all(current.get(k)==previous.get(k) for k in ('flow','callouts','parts','parts_flow','layout','focus_y','detail','brand','technical_hold','vehicle_id','subject','view'))
    return False


def timed_cues(cues, words, start, end, find_anchor):
    if not cues:
        raise ValueError('分镜缺少可用的画面素材')
    timeline=[]
    for i,cue in enumerate(cues):
        at=find_anchor(cue['anchor'],words) if i else start
        if cue.get('exact_reveal_word'):
            # Hold a measured claim until its *actual* narrated number. Nearest-frame
            # rounding can flash the value in the previous frame; use the next frame.
            literal=lambda value: str(value).strip().strip('!?.,;:()[]“”"').casefold()
            token=literal(cue['exact_reveal_word'])
            hits=[w for w in words if literal(w.get('spoken',w.get('word','')))==token]
            if len(hits)!=1:
                raise ValueError(f"数据卡无法唯一定位口播词 {token}，请核对本期时间戳。")
            at=math.ceil(30*float(hits[0]['start'])-1e-7)
        if at is None:
            at=start+round((end-start)*i/len(cues))
        timeline.append((max(start,min(end-1,at)),i,cue))
    timeline.sort(key=lambda item:(item[0],item[1]))
    result=[]
    spoken=" ".join(w.get("spoken",w.get("word","")) for w in words)
    for j,(at,idx,cue) in enumerate(timeline):
        stop=timeline[j+1][0] if j+1<len(timeline) else end
        if at==stop:
            continue
        if result and (same_stage(result[-1][2],cue) or optional_detail(cue,spoken)):
            continue
        result.append((at,idx,cue))
    return result


def opening_end(timelines,total):
    if not timelines or not timelines[0]:
        return 0
    first=timelines[0][0][2]
    identity=car_key(first)
    if not identity:
        return 0
    for row in timelines:
        for frame,_,cue in row:
            if (car_key(cue)!=identity or vehicle_angle(cue)!=vehicle_angle(first)
                    or (frame and portrait_badge(cue) and cue!=first)):
                return frame
    return total


def vehicle_still(source, cache, title_bottom=ACTION[1]):
    """Measure visible paint/wheels, not transparent provider padding."""
    path=Path(source)
    stat=path.stat()
    key=hashlib.sha256(str((str(path.resolve()),stat.st_size,stat.st_mtime_ns,VEHICLE_ALPHA_FLOOR)).encode()).hexdigest()[:20]
    target=Path(cache)/('vehicle_'+key+'.png')
    if not target.exists():
        pic=trim_vehicle(path)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            file=Path(tmp)/'vehicle.png'
            pic.save(file)
            os.replace(file,target)
    with Image.open(target) as pic:
        allowed_height=max(1,848-max(ACTION[1],title_bottom))
        ratio=min(820/pic.width,allowed_height/pic.height)
        width,height=max(1,round(pic.width*ratio)),max(1,round(pic.height*ratio))
    return target,[(1080-width)//2,848-height,width,height]
