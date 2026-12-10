"""Build an editable Shotcut project from word timings, scene ranges and visual cues.

All frame ranges are zero-based, half-open, at 30 fps. A cue's 'frame' is the
audible accent, rather than the beginning of its encoded sound file.
"""
import copy
import hashlib
import json
import math
import os
from pathlib import Path
from frame_guides import TEXT_WIDTH
import re
import shutil
import subprocess
import tempfile
from functools import lru_cache
from xml.etree import ElementTree as ET
from PIL import ImageFont

FPS = 30
ASSETS = Path(__file__).resolve().parent / "assets" / "template"
PROFILE = dict(description="Vertical HD 30", width="1080", height="1920",
               progressive="1", sample_aspect_num="1", sample_aspect_den="1",
               display_aspect_num="9", display_aspect_den="16", frame_rate_num="30",
               frame_rate_den="1", colorspace="709")
# Source in/out inclusive, rendered transient offset from the trim, track, dB and fade start.
SOUNDS = {
    "sweep": (1, 25, 11, 10, -8, 22), "short": (0, 12, 3, 10, -8, 11),
    "hit": (0, 13, 2, 11, -22, 8), "key": (15, 19, 1, 11, -9, 18),
    "click": (1, 5, 2, 11, -17, None), "confirm": (1, 9, 1, 11, -18, None),
    "metal": (1, 21, 6, 12, -17, 16),
}
TRACK_NAMES = ["底色", "人物", "全屏与图解", "车标与参照", "车辆主画面", "部件与细节",
               "参数与花字", "扫光与叠加", "逐词口播字幕", "英文口播", "动作音效", "重音与确认", "转场与实景声", "音乐", "实景人物", "环境声", "花字打字机"]
AUDIO_EFFECT_TRACKS = {10, 11, 12, 13, 15, 16}


def props(node, values):
    for name, value in values.items():
        ET.SubElement(node, "property", name=name).text = str(value)


def media_tool(name):
    configured=os.environ.get(name.upper())
    candidates=[configured,shutil.which(name)]
    leaf=name+'.exe' if os.name=='nt' else name
    executables=(leaf,'qmelt.exe','melt-7.exe') if os.name=='nt' and name=='melt' else (leaf,)
    candidates.extend(shutil.which(exe) for exe in executables[1:])
    if os.environ.get('SHOTCUT_HOME'):
        root=Path(os.environ['SHOTCUT_HOME'])
        candidates.extend(root / sub / exe for sub in ('','bin','Contents/MacOS') for exe in executables)
    if os.name=='nt':
        for env_key in ('ProgramW6432','ProgramFiles','ProgramFiles(x86)','LOCALAPPDATA'):
            if os.environ.get(env_key):
                root=Path(os.environ[env_key])
                candidates.extend(root / sub / exe for sub in ('Shotcut','Shotcut/bin','Programs/Shotcut','Programs/Shotcut/bin') for exe in executables)
    else:
        candidates.extend((f"/Applications/Nodelab Studio Pro.app/Contents/Resources/runtime/media-tools/{name}",
                           f"/Applications/Shotcut.app/Contents/MacOS/{name}"))
    for path in candidates:
        if path and Path(path).is_file():
            return str(path)
    raise FileNotFoundError(f"找不到 {name}，请将 {name.upper()} 设为可执行文件路径，或用 SHOTCUT_HOME 指定 Shotcut 安装目录。")


def alpha_decoder(stream):
    """libvpx honors WebM's auxiliary alpha stream when the native decoder drops it."""
    if str(stream.get('tags',{}).get('alpha_mode',''))=='1':
        codec={'vp8':'libvpx','vp9':'libvpx-vp9'}.get(stream.get('codec_name'))
        if codec:
            return ['-c:v',codec]
    return []


def _media_duration_frames(narration):
    seconds = subprocess.check_output([media_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration",
                                       "-of", "default=nk=1:nw=1", str(narration)], text=True)
    return math.ceil(float(seconds) * FPS - 1e-5)


# Public for the editor, which calculates frame-accurate visual cue ranges.
duration_frames = _media_duration_frames


def timed(item, key):
    if key + "_frame" in item:
        return int(item[key + "_frame"])
    return round(float(item[key]) * FPS)


def caption_spans(start,stop,lanes):
    """Split a held word only where its on-screen lane changes at a shot boundary."""
    cuts={start,stop}
    for a,b,_ in lanes:
        if a<stop and b>start:
            cuts.update((max(start,a),min(stop,b)))
    edges=sorted(cuts)
    for a,b in zip(edges,edges[1:]):
        yield a,b,next((offset for lo,hi,offset in lanes if lo<=a<hi),0)


def cell(node, field):
    return node.find(f"property[@name='{field}']")

@lru_cache(maxsize=1)
def caption_measure_font():
    installed = Path.home() / "Library/Fonts/RobotoCondensed-Black.ttf"
    fallback = ASSETS.parent / "type/Roboto-Black.ttf"
    return ImageFont.truetype(str(installed if installed.is_file() else fallback), 100)


def fit_mobile_caption(effect, caption):
    # The series template stretches subtitle ink horizontally by 1.135 after rendering.
    advance = max(1, caption_measure_font().getlength(caption))
    size = min(110, max(1, int((TEXT_WIDTH - 16) * 100 / (1.135 * advance))))
    cell(effect, "size").text = str(size)
    cell(effect, "shotcut:pointSize").text = str(round(size * .75))


def actor_sequence(scenes, end, spoken_end, words):
    """Choose bounded excerpts of the two original, fully keyed presenter takes."""
    motions = {
        "open": ("explain", 3, 92), "point": ("react", 82, 152),
        "explain": ("explain", 197, 274), "nod": ("explain", 90, 170),
        "surprise": ("react", 24, 84), "emphasis": ("react", 203, 288),
        "ask": ("react", 316, 389),
    }
    cycle = ("open", "explain", "point", "nod", "emphasis", "surprise")
    result = []
    previous = ""
    sections = []
    cursor = 0
    for scene in sorted(scenes, key=lambda item: timed(item, "start")):
        begin, finish = max(0, timed(scene, "start")), min(spoken_end, timed(scene, "end"))
        if begin < cursor:
            raise ValueError("Scene ranges overlap")
        if cursor < begin:
            sections.append((cursor, begin, {}))
        if finish > begin:
            sections.append((begin, finish, scene))
            cursor = finish
    if cursor < spoken_end:
        sections.append((cursor, spoken_end, {}))
    for number, (begin, finish, scene) in enumerate(sections):
        if scene.get("fullscreen"):
            continue
        hint = str(scene.get("gesture") or scene.get("visual") or "").lower()
        lead = next((name for pattern, name in [
            (r"ask|question|反问|抱臂|提问", "ask"), (r"open|双手打开|摊手", "open"),
            (r"surprise|惊讶|惊喜|震惊", "surprise"), (r"point|指向|指车", "point"),
            (r"nod|点头", "nod"), (r"emphasis|重音|强调", "emphasis")
        ] if re.search(pattern, hint)), cycle[number % len(cycle)])
        pos = begin
        turn = 0
        while pos < finish:
            closing = finish == spoken_end and finish - pos <= 75
            motion = "ask" if closing else (lead if not turn else cycle[(number + turn) % len(cycle)])
            if motion == previous and not closing:
                motion = cycle[(cycle.index(motion) + 1) % len(cycle)] if motion in cycle else "open"
            take, first, last = motions[motion]
            span = min(last - first + 1, finish - pos)
            if span < finish - pos:
                # Cut near a spoken word boundary; preserve a useful closing pose.
                near = [w for w in words if pos + span - 10 <= w <= pos + span]
                if near:
                    span = max(near) - pos
                if finish == spoken_end and 0 < finish - (pos + span) < 20 and span > 30:
                    span -= 15
            if closing:
                first = last - span + 1
            result.append((pos, pos + span, "presenter_" + take, first))
            previous = motion
            turn += 1
            pos += span
    # The final clean posture and background continue even for a one-frame AAC/video tail.
    if spoken_end < end and (not sections or not sections[-1][2].get("fullscreen")):
        selected = result[-1] if result and result[-1][1] == spoken_end else None
        still = selected[3] + selected[1] - selected[0] - 1 if selected else 389
        take = selected[2] if selected else "presenter_react"
        result.extend((i, i + 1, take, still) for i in range(spoken_end, end))
    return result


def pause_presenter(rows, word_rows, voiced_end, length):
    """Phase the original gesture clips to natural closed-mouth frames during actual rests.

    Only word-end → next-word-start gaps count. The motion immediately before a
    hold runs into the source frame and the first spoken frames continue from
    it. Existing gesture edits provide the remaining splice points.
    """
    meta=json.loads((ASSETS/"closed_mouth.json").read_text(encoding='utf-8-sig'))
    pauses=[(max(0,stop),min(start,voiced_end)) for (_,stop,_),(start,_,_) in zip(word_rows,word_rows[1:])
            if start-stop>=meta["minimum_pause_frames"]]
    if not pauses:
        return rows
    closed={take:[n for a,b in ranges for n in range(a,b+1)] for take,ranges in meta["takes"].items()}
    source=[None]*length
    for a,b,take,first in rows:
        for i in range(a,b):
            source[i]=(take,first+i-a)
    output=source.copy()
    onsets=[a for a,_,_ in word_rows]
    # A word onset is a better place for an ordinary gesture cut than the middle of a word.
    def middle(left,right):
        center=(left+right)//2
        choices=[t for t in onsets if left+4<=t<=right-4 and abs(center-t)<=5]
        return min(choices,key=lambda t:abs(t-center)) if choices else center
    for index,(a,b) in enumerate(pauses):
        if not(0<a<b<voiced_end) or source[a-1] is None or source[b] is None:
            continue
        take,at=source[a-1]
        if take not in closed:
            continue
        previous_end=pauses[index-1][1] if index else 0
        next_start=pauses[index+1][0] if index+1<len(pauses) else voiced_end
        left_limit=middle(previous_end,a) if index else 0
        right_limit=middle(b,next_start) if index+1<len(pauses) else voiced_end-3
        left=a-1
        while left>left_limit and source[left-1]==(take,source[left][1]-1):
            left-=1
        if source[b][0]==take:
            right=b+1
            while right<right_limit and source[right]==(take,source[right-1][1]+1):
                right+=1
        else:
            # When the original gesture cut coincides with the breath, complete
            # the resumed syllable on the held take, then return to the new gesture.
            right=min(b+6,right_limit)
        right=max(b,right)
        before=a-left;after=right-b
        selected=[n for n in closed[take] if n>=before and n+after<390]
        if not selected:
            continue
        anchor=min(selected,key=lambda n:abs(n-at))
        for i in range(left,a):output[i]=(take,anchor+i-a)
        for i in range(a,b):output[i]=(take,anchor)
        for i in range(b,right):output[i]=(take,anchor+1+i-b)
    # Consecutive source frames reuse one clip. Repeated holds use one-frame
    # edits of the exact existing actor file, avoiding color/alpha differences.
    result=[]
    for frame,entry in enumerate(output):
        if entry is None:continue
        take,src=entry
        if result:
            a,b,old,first=result[-1]
            if b==frame and old==take and first+b-a==src:
                result[-1]=(a,b+1,old,first)
                continue
        result.append((frame,frame+1,take,src))
    return result


def build_timeline(output_mlt, narration, words, scenes, overlays=(), sfx=None, duration_frames=None, presentation=None):
    output = Path(output_mlt).resolve()
    base = output.parent
    base.mkdir(parents=True, exist_ok=True)
    bundle = base / "媒体" / "公共素材"
    bundle.mkdir(parents=True, exist_ok=True)
    filters = ET.parse(ASSETS / "filters.xml").getroot()
    narration = Path(narration).resolve()
    voice_len = _media_duration_frames(narration)
    words = list(words)
    caption_case = (presentation or {}).get('caption_case','upper')
    word_rows = []
    for item in words:
        text = str(item.get("text") or item.get("word") or "").strip()
        if caption_case == 'source' and item.get('spoken'):
            text = item['spoken']
        if text:
            word_rows.append((timed(item, "start"), timed(item, "end"), text))
    word_rows.sort(key=lambda row: row[0])
    if not word_rows:
        raise ValueError("The word timeline is empty")
    voiced_end = max(voice_len, word_rows[-1][1])
    length = int(duration_frames) if duration_frames is not None else voiced_end + FPS // 2
    if length < voiced_end:
        raise ValueError(f"Timeline {length}f is shorter than narration/last word {voiced_end}f")
    if len(word_rows)>length:
        raise ValueError("There are more individual words than available video frames")
    previous=-1
    for index,(a,b,text) in enumerate(word_rows):
        # Adjacent subframe timestamps can round to the same video frame. Allocate
        # at least one frame per word while keeping room for the remaining words.
        a=max(previous+1,min(a,length-(len(word_rows)-index)))
        word_rows[index]=(a,b,text)
        previous=a
    mlt = ET.Element("mlt", {"LC_NUMERIC": "C", "version": "7.43.0", "title": "Shotcut", "producer": "main_bin"})
    ET.SubElement(mlt, "profile", PROFILE)
    main = ET.SubElement(mlt, "playlist", id="main_bin")
    props(main, {"xml_retain": 1})
    rows = {i: [] for i in range(len(TRACK_NAMES))}
    def generated(nodeid, n, color="0x00000000"):
        node = ET.SubElement(mlt, "producer", id=nodeid, out=str(n-1))
        props(node, {"length": n, "eof": "pause", "resource": color, "aspect_ratio": 1,
                     "mlt_service": "color", "mlt_image_format": "rgba", "set.test_audio": 1})
        return node
    copied = {}
    def resource(path):
        original = Path(path).resolve()
        if original in copied:
            return copied[original]
        if not original.is_file():
            raise FileNotFoundError(original)
        if base not in original.parents:
            if original.parent == ASSETS:
                dest = bundle / original.name
            else:
                # Different providers can use the same generic basename.
                digest = hashlib.sha256(original.read_bytes()).hexdigest()[:12]
                dest = base / "媒体" / "导入" / f"{digest}_{original.name}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists() or dest.stat().st_size != original.stat().st_size:
                shutil.copy2(original, dest)
        else:
            dest = original
        copied[original] = dest.relative_to(base).as_posix()
        if dest != original and original.suffix.lower() in ('.mov','.png','.webp'):
            motion_info=original.with_suffix('.motion.json')
            if motion_info.is_file():
                shutil.copy2(motion_info,dest.with_suffix('.motion.json'))
            layers=original.with_suffix('.layers.json')
            if layers.is_file():
                data=json.loads(layers.read_text(encoding='utf-8-sig'))
                for layer in (data,data.get('underlay')):
                    if layer:
                        member=base/resource(original.parent/layer['path'])
                        layer['path']=os.path.relpath(member,dest.parent)
                with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False) as temp:
                    temp.write(json.dumps(data,ensure_ascii=False).encode())
                os.replace(temp.name,dest.with_suffix('.layers.json'))
        return copied[original]
    def file_node(nodeid, filename, n, kind, caption):
        image = kind == "image"
        node = ET.SubElement(mlt, "producer" if image else "chain", id=nodeid, out=str(n-1))
        props(node, {"resource": resource(filename), "mlt_service": "qimage" if image else "avformat",
                     "shotcut:caption": caption, "shotcut:skipConvert": 1})
        if image:
            props(node, {"length": n, "eof": "pause", "aspect_ratio": 1})
        if kind == "audio":
            props(node, {"video_index": -1, "set.test_image": 1, "audio_index": 0})
        else:
            props(node, {"audio_index": -1, "set.test_audio": 1})
        return node
    def filters_for(node, tag, n):
        for template in filters.find(tag):
            effect = copy.deepcopy(template)
            effect.set("out", str(n-1))
            node.append(effect)
    def filter(node, service, attrs, start, stop):
        e = ET.SubElement(node, "filter", {"in": str(start), "out": str(stop)})
        props(e, {"mlt_service": service, **attrs})
        return e
    black = generated("black", length, "0")
    background = ET.SubElement(mlt,"playlist", id="background")
    ET.SubElement(background,"entry",producer="black", **{"in":"0","out":str(length-1)})
    if presentation:
        from presenter_lips import build_presenter
        bed=file_node("warm_gray",presentation['background'],length,"image","底图")
        rows[0].append((0,length,"warm_gray",0))
        build_presenter(base,presentation,narration,words,length,FPS,scenes,timed,file_node,filter,rows)
    else:
        bed = file_node("warm_gray", ASSETS/"warm_gray.png", length, "image", "暖灰底色")
        filters_for(bed, "background", length)
        rows[0].append((0,length,"warm_gray",0))
        for actor in ("explain","react"):
            node = file_node("presenter_"+actor, ASSETS/f"presenter_{actor}.mp4", 390, "video", "讲解" if actor=="explain" else "反应")
            filters_for(node,actor,390)
        # Split the same take at layout boundaries, preserving its gesture and source frame.
        sections = []
        for sc in scenes:
            if sc.get("fullscreen"):
                placement = "inset" if sc.get("presenter_inset") else None
            elif sc.get("parts_inset"):
                placement = "parts"
            else:
                continue
            sections.append((timed(sc,"start"),timed(sc,"end"),placement))
        for placement in sorted({p for _,_,p in sections if p}):
            center = 760 if placement=="parts" else 540
            for actor in ("explain","react"):
                node=file_node(placement+"_"+actor,ASSETS/f"presenter_{actor}.mp4",390,"video","讲解小窗 · 人物")
                filters_for(node,actor,390)
                for filt in node.findall("filter"):
                    rect=cell(filt,"transition.rect")
                    if rect is not None:
                        x,y,w,h,alpha=map(float,rect.text.split())
                        scale=.53
                        rect.text=f"{center+(x-540)*scale:.3f} {1870+(y-1884)*scale:.3f} {w*scale:.3f} {h*scale:.3f} {alpha}"
        all_actors=actor_sequence([{**sc,"fullscreen":False} for sc in scenes],length,voiced_end,[a for a,_,_ in word_rows])
        all_actors=pause_presenter(all_actors,word_rows,voiced_end,length)
        for a,b,code,first in all_actors:
            boundaries=sorted({a,b,*(j for st,en,_ in sections for j in (st,en) if a<j<b)})
            for st,en in zip(boundaries,boundaries[1:]):
                region=next((v for v in sections if v[0]<=st<v[1]),None)
                if region is None:
                    rows[1].append((st,en,code,first+st-a))
                elif region[2]:
                    rows[14].append((st,en,code.replace("presenter_",region[2]+"_"),first+st-a))
    node = file_node("voice",narration,voice_len,"audio","英文口播")
    rows[9].append((0,voice_len,"voice",0))
    caption_lanes=[(timed(sc,'start'),timed(sc,'end'),sc['caption_y_offset'])
                   for sc in scenes if sc.get('caption_y_offset')]
    for index,(start,stop,text) in enumerate(word_rows):
        start=max(0,start)
        # Keep the current word across tiny pauses; close caption in a genuine breath.
        if index+1<len(word_rows):
            next_start=word_rows[index+1][0]
            stop=next_start if next_start-stop<=5 else min(next_start,stop)
        elif (presentation or {}).get('account_preset')!='torqlyncars':
            stop=length
        stop=min(length,max(start+1,stop))
        if start>=stop:
            continue
        for span,(start,stop,offset) in enumerate(caption_spans(start,stop,caption_lanes)):
            nodeid=f"caption_{index:03d}" if span==0 else f"caption_{index:03d}_{span}"
            from workbench_layers import caption_text
            caption=caption_text(text,caption_case)
            if presentation:
                from workbench_layers import caption_layer
                cached=presentation.setdefault('caption_images',{})
                if caption not in cached:
                    image=caption_layer(caption,presentation['subtitle_font_path'],presentation['subtitle_size'],case=caption_case)
                    bbox=image.getchannel('A').getbbox()
                    digest=hashlib.sha256((presentation['signature']+caption).encode()).hexdigest()[:24]
                    asset=base/'媒体'/'字幕'/f'{digest}.png'
                    asset.parent.mkdir(parents=True,exist_ok=True)
                    image.crop(bbox).save(asset)
                    cached[caption]=(asset,bbox)
                asset,(left,top,right,bottom)=cached[caption]
                height=bottom-top
                top+=offset
                node=file_node(nodeid,asset,stop-start,"image",caption)
                props(node,{'series:caption_top':top,'shotcut:detail':caption})
                filter(node,'affine',{'shotcut:filter':'affineSizePosition','transition.rect':
                       f'{left} {top} {right-left} {height} 1','transition.fill':1,'transition.distort':1,
                       'transition.halign':'center','transition.valign':'middle'},0,stop-start-1)
            else:
                node=generated(nodeid,stop-start)
                props(node,{"shotcut:caption":caption,"shotcut:detail":caption})
                filters_for(node,"subtitle",stop-start)
                effect=node.find("filter")
                cell(effect,"argument").text=caption
                fit_mobile_caption(effect,caption)
                if offset:
                    geom=cell(effect,"geometry")
                    values=geom.text.split()
                    values[1]=str(float(values[1])+offset)
                    geom.text=" ".join(values)
            rows[8].append((start,stop,nodeid,0))
    for index, cue in enumerate(overlays):
        k=int(cue["track"]);a,b=timed(cue,"start"),timed(cue,"end")
        if not (2<=k<=7 and 0<=a<b<=length):
            raise ValueError(f"Invalid overlay {index}: track={k} range={a},{b} length={length}")
        path=Path(cue["path"]);image=path.suffix.lower() in {".png",".jpg",".jpeg",".webp",".tiff",".bmp"}
        first=int(cue.get("source_in",0));n=b-a+first
        code=f"visual_{index:03d}"
        node=file_node(code,path,n,"image" if image else "video",cue.get("caption",path.stem))
        if k==6 and (cue.get('custom_title') or (presentation and not presentation['series_title'])):
            props(node,{'series:custom_title':1})
        if cue.get('approved_placement'):
            props(node,{'series:approved_placement':1})
        if cue.get('title_lane'):
            props(node,{'series:title_lane':1})
        if cue.get("motion_role"):
            props(node,{"series:motion_role":cue["motion_role"]})
        rect=cue.get("rect");keys=cue.get("rect_keyframes")
        def fmt(values):
            return " ".join(f"{float(v):g}" for v in (*values,1)) if len(values)==4 else " ".join(str(v) for v in values)
        if rect is not None or keys:
            value=fmt(rect) if not keys else ";".join(f"{int(t)}={fmt(v)}" for t,v in sorted(keys.items(),key=lambda p:int(p[0])))
            filter(node,"affine",{"shotcut:filter":"affineSizePosition","transition.rect":value,
                                  "transition.fill":1,"transition.distort":1,"transition.halign":"center",
                                  "transition.valign":"middle","transition.threads":0},first,n-1)
        rows[k].append((a,b,code,first))
    supplied_sfx=list(sfx) if sfx is not None else []
    if sfx is None:
        # Use landed cues from the visual tracks. Only significant entrances get a sound.
        prior={10:-100,11:-100,12:-100}
        for cue in sorted(overlays,key=lambda c:timed(c,"start")):
            track=int(cue["track"]);start=timed(cue,"start")
            if track in (2,4):
                kind="sweep" if start==0 else "short"
            elif track==6:
                kind="confirm"
            elif track==7:
                kind="metal"
            else:
                continue
            family=SOUNDS[kind][3]
            target=start+int(cue.get("impact_offset",6 if track==4 else 2))
            if target-prior[family]>=30:
                supplied_sfx.append({"frame":target,"kind":kind});prior[family]=target
    from episode_audio import episode_seed, effect
    seed = episode_seed(presentation, base)
    for index,cue in enumerate(sorted(supplied_sfx,key=lambda q:q["frame"])):
        frame=int(cue["frame"]);code=f"sfx_{index:03d}";custom=cue.get("path")
        if frame<0 or frame>=length:continue
        if custom:
            track=int(cue.get("track",12))
            if track not in AUDIO_EFFECT_TRACKS:
                raise ValueError(f"Unsupported audio track {track}")
            first=int(cue.get("source_in",0));last=first+min(int(cue["duration_frames"]),length-frame)-1
            if last<first:continue
            start=frame
            node=file_node(code,custom,last+1,"audio",cue.get("caption",Path(custom).stem))
            gain=float(cue.get("gain_db",-20));fade=min(int(cue.get("fade_frames",7)),(last-first)//2)
            filter(node,"volume",{"level":gain},first,last)
            if fade>0:
                filter(node,"volume",{"level":f"0=-60;{fade}=0"},first,first+fade)
                filter(node,"volume",{"level":f"0=0;{fade}=-60"},last-fade,last)
        else:
            kind=cue["kind"];first,last,peak,track,gain,fade_at=SOUNDS[kind]
            start=frame-peak
            if start<0:
                first-=start;start=0
            last=min(last,first+length-start-1)
            source = effect(base/"媒体"/"本期拟音", kind, SOUNDS[kind], 0 if seed is None else seed)
            node=file_node(code,source,last+1,"audio",kind)
            filter(node,"volume",{"level":cue.get("gain_db",gain)},first,last)
            if fade_at is not None and first<=fade_at<last:
                filter(node,"volume",{"level":f"0=0;{last-fade_at}=-60"},fade_at,last)
        rows[track].append((start,start+last-first+1,code,first))
    order=[9,10,11,12]+[k for k in (13,15,16) if rows[k]]+list(range(8))+([14] if rows[14] else [])+[8]
    audio_tracks=AUDIO_EFFECT_TRACKS|{9}
    for track in order:
        data=sorted(rows[track],key=lambda row:row[0])
        playlist=ET.SubElement(mlt,"playlist",id=f"track{track}_0")
        props(playlist,{"shotcut:audio" if track in audio_tracks else "shotcut:video":1,"shotcut:name":TRACK_NAMES[track]})
        pos=0
        for i,(a,b,code,first) in enumerate(data):
            if track in AUDIO_EFFECT_TRACKS and i+1<len(data):
                b=min(b,data[i+1][0])
                if b<=a:continue
            if a<pos:
                raise ValueError(f"Overlapping clips on {TRACK_NAMES[track]} at frame {a} ({code})")
            if a>pos:ET.SubElement(playlist,"blank",length=str(a-pos))
            ET.SubElement(playlist,"entry",producer=code,**{"in":str(first),"out":str(first+b-a-1)})
            pos=b
        if pos<length:ET.SubElement(playlist,"blank",length=str(length-pos))
    mix=ET.SubElement(mlt,"tractor",id="tractor0",title="Shotcut",**{"in":"0","out":str(length-1)})
    props(mix,{"shotcut":1,"shotcut:projectAudioChannels":2,"shotcut:projectFolder":0,
               "shotcut:processingMode":"Native8Cpu"})
    ET.SubElement(mix,"track",producer="background")
    for i,track in enumerate(order,1):
        ET.SubElement(mix,"track",producer=f"track{track}_0",hide="video" if track in audio_tracks else "audio")
    for i,track in enumerate(order,1):
        transition=ET.SubElement(mix,"transition")
        props(transition,{"a_track":0,"b_track":i,"mlt_service":"mix","always_active":1,"sum":1})
        if track not in audio_tracks:
            transition=ET.SubElement(mix,"transition")
            props(transition,{"a_track":0,"b_track":i,"mlt_service":"frei0r.cairoblend","disable":0})
    ET.indent(mlt)
    with tempfile.NamedTemporaryFile(dir=base,suffix=".mlt.part",delete=False) as tmp:
        ET.ElementTree(mlt).write(tmp,encoding="utf-8",xml_declaration=True)
    os.replace(tmp.name,output)
    return output


def render_video(mlt_path, output_mp4, melt=None):
    """Render the actual edit in Shotcut/MLT, verify duration, and publish atomically."""
    project = Path(mlt_path).resolve()
    movie = Path(output_mp4).resolve()
    if not movie.parent.is_dir():
        movie.parent.mkdir(parents=True)
    renderer = melt or media_tool("melt")
    if not Path(renderer).is_file():
        raise FileNotFoundError("Set MELT to the Shotcut/MLT melt executable.")
    root = ET.parse(project).getroot()
    total = int(root.find("tractor").get("out")) + 1
    with tempfile.TemporaryDirectory(dir=movie.parent, prefix=".render-") as local:
        stage = Path(local)
        profile = stage / "vertical.profile"
        profile.write_text("\n".join(f"{key}={value}" for key,value in PROFILE.items())+"\n", encoding='utf-8')
        temp = stage/"deliver.mp4"
        log = stage/"render.log"
        cmd = [str(renderer), "-profile", str(profile), "xml:" + project.as_posix(), "-consumer",
               "avformat:"+temp.as_posix(), "f=mp4","vcodec=libx264","preset=veryfast","crf=17",
               "pix_fmt=yuv420p","s=1080x1920","r=30","acodec=aac","ab=192k",
               "ar=48000","channels=2","movflags=+faststart","color_primaries=bt709",
               "colorspace=bt709","color_trc=bt709","rescale=bilinear","real_time=-1",
               "threads=6","progressive=1","terminate_on_pause=1"]
        with log.open("wb") as sink:
            proc = subprocess.run(cmd, cwd=project.parent, stdout=sink, stderr=sink,
                                  env=dict(os.environ, QT_QPA_PLATFORM="offscreen",LC_ALL="C"))
        if proc.returncode:
            raise RuntimeError(log.read_text(errors="replace", encoding='utf-8-sig').replace("\r","\n")[-5000:])
        # Some MLT avformat builds write RGB matrix code 0 on a YUV stream.
        # Set both the H.264 SPS and the MP4 colr atom without re-encoding.
        tagged=stage/"tagged.mp4"
        subprocess.run([media_tool("ffmpeg"),"-nostdin","-v","error","-y","-i",str(temp),
                        "-map","0:v:0","-map","0:a:0","-c","copy","-bsf:v",
                        "h264_metadata=colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1",
                        "-color_primaries","bt709","-color_trc","bt709","-colorspace","bt709",
                        "-movflags","+faststart+write_colr",str(tagged)],check=True)
        temp=tagged
        colors=subprocess.check_output([media_tool("ffprobe"),"-v","error","-select_streams","v:0",
                    "-show_entries","stream=color_space,color_transfer,color_primaries","-of","json",str(temp)],text=True)
        tags=json.loads(colors)["streams"][0]
        if any(tags.get(k)!="bt709" for k in ("color_space","color_transfer","color_primaries")):
            raise RuntimeError("BT.709 tagging failed: "+str(tags))
        probe = subprocess.check_output([media_tool("ffprobe"),"-v","error","-select_streams","v:0",
                    "-show_entries","stream=nb_frames","-of","default=nk=1:nw=1",str(temp)],text=True)
        if int(probe.strip()) != total:
            raise RuntimeError(f"Expected {total} frames, received {probe.strip()}")
        os.replace(temp,movie)
    return movie
