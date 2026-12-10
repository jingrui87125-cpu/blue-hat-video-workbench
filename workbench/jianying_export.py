"""Export a workbench-owned Shotcut timeline as a portable, layered Jianying draft."""
import bisect
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
import jianying_presenter

HERE = Path(__file__).resolve().parent / "assets" / "jianying"
TOKEN = "__WORKBENCH_DRAFT_ROOT__"
PICTURES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
MEDIA = PICTURES | {".wav", ".aac", ".m4a", ".mp3", ".flac", ".ogg", ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
PROPS = ("KFTypePositionX", "KFTypePositionY", "KFTypeScaleX", "KFTypeScaleY", "KFTypeAlpha")
TITLE_FONT = HERE.parent/"type/POPPINS-BLACKITALIC.TTF"
TITLE_TRACK = "花字（可编辑文字）"
TITLE_SOURCE_TRACK = "参数与花字"
TITLE_PAL = {"B": ("#77BFFF","#FFDC50"), "C": ("#FFC890","#FF886A")}


def uid():
    return str(uuid.uuid4()).upper()


def props(element):
    return {p.get("name"): p.text or "" for p in element.findall("property")}


def tr(start, end):
    return {"start": start, "duration": end-start}


def clean_name(value):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")[:60] or "工作台工程"


def asset_path(base, raw):
    if not raw or "://" in raw or raw.startswith(("//", "\\\\")):
        raise ValueError("时间线含缺失或外部媒体引用")
    path = (base / raw).resolve()
    if not path.is_relative_to(base) or path.suffix.lower() not in MEDIA or not path.is_file():
        raise ValueError(f"时间线缺少项目内可打包的媒体：{Path(raw).name}")
    return path


def dimensions(path):
    if path.suffix.lower() in PICTURES:
        from PIL import Image
        with Image.open(path) as image:
            return (*image.size, 0)
    from shotcut import media_tool
    cmd = [media_tool("ffprobe"), "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration", "-of", "json", str(path)]
    info = json.loads(subprocess.check_output(cmd, timeout=45))
    stream = next((s for s in info["streams"] if s.get("codec_type") == "video"), {})
    return stream.get("width", 0), stream.get("height", 0), round(float(info["format"]["duration"]) * 1_000_000)


def coord(rect, width, height, sw, sh, fit_inside):
    x,y,w,h,alpha = rect
    if fit_inside and w and h:
        factor = min(w / sw, h / sh)
        x, y, w, h = x+(w-sw*factor)/2, y+(h-sh*factor)/2, sw*factor, sh*factor
    base = min(width / sw, height / sh)
    return ((x+w/2)*2/width-1, 1-(y+h/2)*2/height, w/(sw*base), h/(sh*base), alpha)


def at(points, f):
    keys = sorted(points)
    i = bisect.bisect_right(keys, f)
    if i == 0 or i == len(keys):
        return points[keys[0] if i == 0 else keys[-1]]
    a,b = keys[i-1:i+1]
    k = (f-a)/(b-a)
    return tuple(x+(y-x)*k for x,y in zip(points[a],points[b]))


def placements(node, first, last, w, h, sw, sh, warnings):
    fs = [(f,props(f)) for f in node.findall("filter")]
    for _,p in fs:
        service=p.get("mlt_service")
        if service not in {"affine", "dynamictext", "volume"}:
            warnings.add(f"需要对照原片检查的 Shotcut 滤镜：{service}")
    aff = [(f,p) for f,p in fs if p.get("transition.rect")]
    if not aff:
        return {0:(0,0,1,1,1)}
    if len(aff)>1:
        warnings.add("同一片段有多重变换，导出使用最后一组位置参数。")
    f,p=aff[-1]
    offset=int(f.get("in",0))
    points={}
    for part in p["transition.rect"].split(";"):
        frame, sep, vals = part.partition("=")
        # Generated workbench MLT uses linear rectangles in pixel units.
        if sep and not re.fullmatch(r"-?\d+",frame):
            raise ValueError("该时间线使用尚不支持的位置关键帧格式")
        coords=[float(n) for n in (vals if sep else frame).split()]
        if len(coords)==4:
            coords.append(1.)
        if len(coords)!=5 or not all(math.isfinite(v) for v in coords):
            raise ValueError("时间线中有无效的位置关键帧")
        points[offset+(int(frame) if sep else 0)] = coord(coords,w,h,sw,sh,p.get("transition.distort")!="1")
    if len(points)==1:
        return {0:next(iter(points.values()))}
    return {k-first:at(points,k) for k in sorted({first,last}|{k for k in points if first<k<last})}


def keyframes(points, us, names):
    result=[]
    for i,name in enumerate(names):
        values=[(k,v[i]) for k,v in points.items()]
        if len({round(v,7) for k,v in values}) < 2:
            continue
        result.append({"id":uid(),"property_type":name,"material_id":"","keyframe_list":[
            {"id":uid(),"time_offset":us(k),"values":[v],"curveType":"Line","graphID":"",
             "left_control":{"x":0.,"y":0.},"right_control":{"x":0.,"y":0.}}
            for k,v in values]})
    return result


def volume_points(node,first,last):
    # Gain filters stack in dB and use offsets measured from the filter's in point.
    limits={first,last}
    levels=[]
    for f in node.findall("filter"):
        p=props(f)
        if p.get("mlt_service")!="volume" or not p.get("level"):
            continue
        a,b=int(f.get("in",0)),int(f.get("out",last))
        pts={}
        for item in p["level"].split(";"):
            key,sep,val=item.partition("=")
            pts[a+(int(key) if sep else 0)]=(float(val if sep else key),)
        levels.append((a,b,pts))
        limits.update({a-1,a,b,b+1,*pts.keys()})
    return {k-first:(10**(sum(at(s,k)[0] for a,b,s in levels if a<=k<=b)/20),)
            for k in sorted(limits) if first<=k<=last}


def clip(v):
    x,y,sx,sy,a=v
    return {"alpha":a,"flip":{"horizontal":False,"vertical":False},"rotation":0.,
            "scale":{"x":sx,"y":sy},"transform":{"x":x,"y":y}}


def text_material(word,size,font=None):
    solid=lambda color: {"render_type":"solid","solid":{"alpha":1.,"color":color}}
    style={"range":[0,len(word.encode("utf-16-le"))//2],"size":size,"italic":False,
           "underline":False,"fill":{"alpha":1.,"content":solid([1.,253/255,251/255])},
           "strokes":[{"content":{"solid":{"alpha":1.,"color":[8/255]*3}},"width":.08}]}
    m={"font_size":size}
    if font:
        path=TOKEN+"/Fonts/"+font.name
        style["font"]={"path":path,"id":""}
        m.update(font_path=path,font_id="",font_resource_id="",font_source_platform=0)
    else:
        style["bold"]=True
    return {**m,"id":uid(),"type":"text","content":json.dumps({"text":word,"styles":[style]},ensure_ascii=False),
            "alignment":1,"check_flag":15,"global_alpha":1.,"line_feed":1,"line_max_width":.98,
            "letter_spacing":0.,"line_spacing":.02,"typesetting":0,"force_apply_line_max_width":False}


def editable_title(root, properties):
    """Only promote explicit text artwork. Result cards keep their original design."""
    explicit = properties.get("workbench:jianying-text")
    if explicit:
        try:
            data = json.loads(explicit)
            lines, colors = data["lines"], data["colors"]
            if (not isinstance(lines,list) or not lines or not isinstance(colors,list) or len(lines)!=len(colors)
                    or any(not isinstance(line,str) or not line.strip() for line in lines)
                    or any(not isinstance(c,str) or not re.fullmatch("#[0-9a-fA-F]{6}", c) for c in colors)):
                raise ValueError
            box = data.get("rect")
            if box is not None and (not isinstance(box,list) or len(box)!=4 or
                    any(not isinstance(v,(int,float)) or not math.isfinite(v) for v in box) or min(box[2:])<=0):
                raise ValueError
        except (KeyError,TypeError,ValueError) as exc:
            raise ValueError("可编辑花字缺少正文、颜色或位置") from exc
        return lines, colors, box
    style, separator, label = properties.get("shotcut:caption","").partition("·")
    style, label = style.strip(), label.strip()
    if not separator or style not in TITLE_PAL or not label:
        return None
    for value in dict.fromkeys((properties.get("resource"), properties.get("series:source"))):
        if not value:
            continue
        resource=(root/value).resolve()
        sidecar=resource.with_suffix(".json")
        if (not sidecar.is_relative_to(root) or not sidecar.is_file()
                or sidecar.resolve()!=sidecar or sidecar.stat().st_size>64_000):
            continue
        try:
            data=json.loads(sidecar.read_text(encoding="utf-8-sig"))
        except (OSError,ValueError):
            continue
        if not isinstance(data,dict) or data.get("text")!=label or data.get("style")!=style:
            continue
        lines=data.get("lines")
        if (data.get("metal") or data.get("sweep_frames") or not isinstance(lines,list) or not lines
                or any(not isinstance(line,str) or not line.strip() for line in lines)):
            return None
        first, last = TITLE_PAL[style]
        colors = [first if i==0 and len(lines)>1 else last for i in range(len(lines))]
        return lines, colors, None
    return None


def title_placement(node, first, last, width, height, box):
    if box is None:
        effect = next((f for f in reversed(node.findall("filter"))
                       if f.findtext("property[@name='transition.rect']")), None)
        if effect is None:
            return (width*.07, height*.07, width*.86, height*.09)
        points = {}
        origin = int(effect.get("in",0))
        for item in effect.findtext("property[@name='transition.rect']").split(";"):
            frame, key, values = item.partition("=")
            points[origin + (int(frame) if key else 0)] = tuple(map(float,(values if key else frame).split()[:4]))
        x,y,w,h = at(points,max(first,last))
        if min(w,h)<=0 or not all(math.isfinite(v) for v in (x,y,w,h)):
            raise ValueError("可编辑花字的版面尺寸无效")
        # The rendered title source already includes a small transparent inset.
        box = (x+w*.02,y+h*.035,w*.96,h*.93)
    return box


def title_material(title, node, first, last, width, height):
    from PIL import ImageFont
    lines, colors, box = title
    x,y,w,h = title_placement(node,first,last,width,height,box)
    face = ImageFont.truetype(str(TITLE_FONT),110)
    ink = [face.getbbox(line,stroke_width=8) for line in lines]
    max_width = max(r-l for l,_,r,_ in ink)
    # Match both the settled width and the amount of vertical space in the approved composition.
    ink_height = max(b-t for _,t,_,b in ink) + 104*(len(lines)-1)
    size = min(w/max(1,max_width),h/max(1,ink_height))*110/6.6*1920/height
    text = "\n".join(lines)
    material = text_material(text,min(100.,max(1.,size)),TITLE_FONT)
    payload = json.loads(material["content"])
    style = payload["styles"][0]
    style["strokes"][0]["content"]["solid"]["color"] = [21/255,18/255,26/255]
    style["strokes"][0]["width"] = .12
    start = 0
    styles = []
    for i,(line,c) in enumerate(zip(lines,colors,strict=True)):
        end = start + len(line.encode("utf-16-le"))//2 + int(i<len(lines)-1)
        row = deepcopy(style)
        row["range"] = [start,end]
        row["fill"]["content"]["solid"]["color"] = [int(c[k:k+2],16)/255 for k in (1,3,5)]
        styles.append(row)
        start=end
    payload["styles"]=styles
    material["content"]=json.dumps(payload,ensure_ascii=False)
    material["line_spacing"]=0.
    return material, clip(((2*x+w)/width-1,1-(2*y+h)/height,1,1,1))


def export_font(project):
    """Only known redistributable builds, even if the uploaded file has the same name."""
    regular=HERE.parent/"template/RobotoCondensed-Black.ttf"
    known=[regular,HERE.parent/"type/Roboto-Black.ttf"]
    mf=project/"manifest.json"
    selected=None
    if mf.is_file() and mf.resolve().parent==project:
        selected=json.loads(mf.read_text(encoding="utf-8-sig")).get("subtitle_font_path")
    if not selected:
        return regular if regular.is_file() else None
    value=Path(selected)
    if value.is_absolute() or value.drive or ".." in value.parts:
        return None
    source=(project/value).resolve()
    if not source.is_relative_to(project) or not source.is_file() or source.stat().st_size>1_000_000:
        return None
    digest=hashlib.sha256(source.read_bytes()).digest()
    return next((f for f in known if f.is_file() and f.stat().st_size==source.stat().st_size
                 and hashlib.sha256(f.read_bytes()).digest()==digest),None)


def register_media(draft,meta,source_info,stamp):
    """The 11.9 local media bin and the timeline have separate IDs and files."""
    kind_map={"photo":"photo","video":"video","extract_music":"music"}
    items={}
    for material in draft["materials"]["videos"]+draft["materials"]["audios"]:
        rel=material["path"]
        if rel not in items:
            sw,sh,source_us=source_info[rel]
            kind=kind_map[material["type"]]
            duration=5_000_000 if kind=="photo" else source_us
            ident=str(uuid.uuid4())
            no_range={"start":-1,"duration":-1}
            items[rel]=dict(id=ident,type=0,metetype=kind,extra_info=rel.rsplit("/",1)[1],
                file_Path=rel,width=sw if kind!="music" else 0,height=sh if kind!="music" else 0,
                duration=duration,create_time=stamp//1_000_000,import_time=stamp//1_000_000,
                import_time_ms=stamp+len(items),item_source=1,md5="",
                roughcut_time_range=no_range.copy() if kind=="photo" else {"start":0,"duration":duration},
                sub_time_range=no_range.copy())
        material["local_material_id"]=items[rel]["id"]
    next(bucket for bucket in meta["draft_materials"] if bucket["type"]==0)["value"]=list(items.values())
    root=dict(creation_time=0,display_name="",filter_type=0,id="",import_time=0,
              import_time_us=0,sort_sub_type=0,sort_type=0)
    return {"draft_materials":[],"draft_virtual_store":[{"type":0,"value":[root]},
            {"type":1,"value":[{"child_id":row["id"],"parent_id":""} for row in items.values()]},
            {"type":2,"value":[]}]}


def build(mlt,font=None,*,include_virtual=False,red_titles=False):
    root=ET.parse(mlt).getroot()
    profile=root.find("profile")
    tractor=root.find("tractor")
    if profile is None or tractor is None:
        raise ValueError("Shotcut 工程缺少画布或时间线")
    w,h=int(profile.get("width")),int(profile.get("height"))
    num,den=int(profile.get("frame_rate_num")),int(profile.get("frame_rate_den"))
    if min(w,h,num,den)<=0:
        raise ValueError("画布或帧率无效")
    us=lambda frame:round(frame*1_000_000*den/num)
    nodes={n.get("id"):n for n in root if n.get("id")}
    d=json.loads((HERE/"draft_content_template.json").read_bytes())
    duration=us(int(tractor.get("out"))+1)
    name=clean_name(mlt.stem.removesuffix("_时间线"))
    stamp=time.time_ns()//1000
    d.update(id=uid(), name=name,duration=duration,fps=num/den,create_time=stamp,update_time=stamp,
             canvas_config={"width":w,"height":h,"ratio":"original"},tracks=[])
    mats=d["materials"]
    files={}
    cached={}
    source_info={}
    warnings={"逐词字幕是可编辑文字，字号、字体和描边应与原成片目测核对。"}
    if font:
        warnings.add("已随包提供原字幕字体 "+font.stem+"。使用前请先绑定本机路径。")
    else:
        warnings.add("原字幕字体未列入可分发字体，使用剪映默认字形，请在剪映中自行选择有授权的字体。")
    crop={f"{edge}_{axis}":float(val) for edge,xy in
          [("upper_left",(0,0)),("upper_right",(1,0)),("lower_left",(0,1)),("lower_right",(1,1))]
          for axis,val in zip("xy",xy)}
    extra_tracks=0
    has_titles=False
    for order,te in enumerate(tractor.findall("track")):
        order+=extra_tracks
        pl=nodes.get(te.get("producer"))
        if pl is None or pl.tag!="playlist":
            raise ValueError("时间线出现尚不支持的嵌套轨道")
        if pl.get("id")=="background":  # Shotcut's implicit black base
            continue
        label=props(pl).get("shotcut:name",pl.get("id"))
        kind="text" if "字幕" in label else "audio" if te.get("hide")=="video" else "video"
        track={"attribute":0,"flag":0,"id":uid(),"is_default_name":False,"name":label,"segments":[],"type":kind}
        title_track={**track,"id":uid(),"name":TITLE_TRACK,"segments":[],"type":"text"}
        pos=0
        for e in pl:
            if e.tag=="blank":
                pos+=int(e.get("length")); continue
            if e.tag!="entry":
                continue
            n=nodes.get(e.get("producer"))
            if n is None:
                raise ValueError("时间线引用不存在的素材")
            p=props(n); first=int(e.get("in",0)); last=int(e.get("out",n.get("out")))
            if first<0 or last<first:
                raise ValueError("时间线片段范围无效")
            end=pos+last-first+1
            seg={"id":uid(),"target_timerange":tr(us(pos),us(end)),"track_render_index":order,
                 "render_index":order*100,"track_attribute":0,"visible":True,"speed":1.,"reverse":False,
                 "volume":1. if kind=="audio" else 0.,"last_nonzero_volume":1.,"extra_material_refs":[],
                 "keyframe_refs":[],"common_keyframes":[],"enable_adjust":True,"enable_lut":True}
            title=editable_title(mlt.parent,p) if red_titles and kind=="video" and label==TITLE_SOURCE_TRACK else None
            if title:
                m, placement=title_material(title,n,first,last,w,h)
                mats["texts"].append(m)
                seg.update(clip=placement, source_timerange=None,material_id=m["id"],
                           track_render_index=order+1,render_index=(order+1)*100)
                title_track["segments"].append(seg)
                pos=end
                continue
            if kind=="text":
                word=p.get("shotcut:detail") or p.get("shotcut:caption") or ""
                filters=[props(f) for f in n.findall("filter")]
                geo=next((f["transition.rect"] for f in filters if "transition.rect" in f),"")
                geometry=geo or next((f.get("geometry","") for f in filters if f.get("mlt_service")=="dynamictext"),"")
                try:
                    x,y,bw,bh=map(float,geometry.split()[:4])
                except (ValueError,TypeError):
                    x,y,bw,bh=0,h*.45,w,h*.055
                if not word:
                    raise ValueError("字幕轨存在没有正文的片段")
                # Native 11.9 output uses approx 5.6 raster pixels per size unit for
                # uppercase English on this 1080x1920 canvas. Normalize by source ink
                # metrics so lowercase text need not get a smaller nominal font.
                size=bh/h*345
                if font:
                    from PIL import ImageFont
                    box=ImageFont.truetype(str(font),110).getbbox(word,stroke_width=7)
                    size=bh*110/max(1,box[3]-box[1])/6.6 * 1920/h
                m=text_material(word,min(100.,max(1.,size)),font)
                mats["texts"].append(m)
                seg.update(clip=clip(((2*x+bw)/w-1,1-(2*y+bh)/h,1,1,1)), source_timerange=None)
            else:
                path=asset_path(mlt.parent,p.get("resource",""))
                presenter_asset=kind=="video" and label in jianying_presenter.TRACKS
                key=(kind,path,presenter_asset)
                if key not in cached:
                    original=path
                    if presenter_asset:
                        cache_dir=mlt.parent/"work"/"jianying_presenter"
                        if not cache_dir.resolve().is_relative_to(mlt.parent.resolve()):
                            raise ValueError("剪映人物缓存不在项目目录内")
                        path=jianying_presenter.for_draft(path,cache_dir)
                    sw,sh,dur=dimensions(path)
                    if kind=="video" and min(sw,sh)<=0:
                        raise ValueError(f"画面轨引用了没有画面的素材：{path.name}")
                    mid=uid()
                    stem=clean_name(original.stem+("_剪映人物" if path!=original else ""))
                    if path not in files:
                        files[path]=f"Resources/{len(files)+1:04d}_{stem}{path.suffix.lower()}"
                    m={"id":mid,"material_name":stem+path.suffix.lower() if path!=original else original.name,"local_material_id":mid,"category_name":"local",
                       "path":TOKEN+"/"+files[path],"duration":dur or us(last+1),"category_id":""}
                    source_info[m["path"]]=(sw,sh,dur)
                    if kind=="audio":
                        m.update(type="extract_music",name=path.name,music_id=mid,check_flag=3,wave_points=[])
                    else:
                        m.update(type="photo" if path.suffix.lower() in PICTURES else "video",width=sw,height=sh,
                                 crop=crop,crop_ratio="free",crop_scale=1.,material_id=mid,check_flag=63487,media_path="")
                    mats["audios" if kind=="audio" else "videos"].append(m)
                    cached[key]=m
                m=cached[key]
                m["duration"]=max(m["duration"],us(last+1))
                seg["source_timerange"]=tr(us(first),us(last+1))
                if kind=="video":
                    samples=placements(n,first,last,w,h,m["width"],m["height"],warnings)
                    seg.update(clip=clip(samples[0]), uniform_scale={"on":False,"value":1.},
                               common_keyframes=keyframes(samples,us,PROPS))
                else:
                    gain=volume_points(n,first,last)
                    seg.update(volume=gain[0][0],common_keyframes=keyframes(gain,us,["KFTypeVolume"]))
            seg["material_id"]=m["id"]
            track["segments"].append(seg);pos=end
        if track["segments"]:
            if title_track["segments"]:
                track["name"]="参数卡片（可独立替换）"
            d["tracks"].append(track)
        if title_track["segments"]:
            d["tracks"].append(title_track)
            has_titles=True
            extra_tracks+=1
    if has_titles:
        warnings.add("花字轨可修改文字、字体、颜色及位置。金属徽章和参数卡保留在可单独替换的素材轨。")
    else:
        warnings.add("花字以原动画素材保留，可移动、替换和裁切；其内部字形未拆成文字。")
    if not any(t["type"]=="video" for t in d["tracks"]):
        raise ValueError("没有可以交给剪映的画面轨")
    meta=json.loads((HERE/"draft_meta_info.json").read_bytes())
    meta.update(draft_name=name,draft_id=d["id"],draft_fold_path=TOKEN,tm_duration=duration,
                tm_draft_create=stamp,tm_draft_modified=stamp)
    virtual=register_media(d,meta,source_info,stamp)
    result=(d,meta,files,warnings)
    return (*result,virtual) if include_virtual else result


def selected_timeline(project):
    base=project/"production"
    if base.resolve(strict=True)!=base:
        raise ValueError("制作目录不在项目内")
    final=base/"final_video.txt"
    review=base/"work/director/candidate.json"
    job=project/"job.json"
    state=json.loads(job.read_text(encoding="utf-8-sig")) if job.is_file() and job.resolve()==job else {}
    status=state.get("status")
    if status=="completed":
        marker=final
    elif status in {"failed","needs_review"}:
        marker=review
    elif status or final.is_file()==review.is_file():
        raise ValueError("没有唯一可核对的本次成片或待审记录；仅有 MP4 无法还原分轨工程")
    else:
        marker=final if final.is_file() else review
    if marker.resolve()!=marker or not marker.is_file():
        raise ValueError("缺少本次成片或待审记录")
    if state.get("started_ns") and marker.stat().st_mtime_ns<int(state["started_ns"]):
        raise ValueError("制作记录早于当前任务，请完成本轮渲染")
    if marker==final:
        raw=marker.read_text(encoding="utf-8-sig").strip()
        suffix="_成片.mp4"
    else:
        data=json.loads(marker.read_text(encoding="utf-8-sig"))
        raw=data.get("movie")
        if not isinstance(raw,str) or Path(raw).is_absolute() or data.get("verdict") not in {"revise","pending","error"}:
            raise ValueError("待审记录无效")
        suffix="_待审.mp4"
    if not raw or ".." in Path(raw).parts:
        raise ValueError("片源记录路径无效")
    movie=base/raw
    if (not movie.is_relative_to(base) or movie.resolve()!=movie or
            not movie.name.endswith(suffix) or not movie.is_file()):
        raise ValueError("找不到记录对应的项目内 MP4")
    mlt=movie.with_name(movie.name[:-len(suffix)]+"_时间线.mlt")
    if not mlt.is_file() or mlt.resolve()!=mlt:
        raise ValueError("该版本没有对应的 Shotcut 分轨工程；仅有 MP4 无法还原")
    return mlt


def export_project(project: Path, destination_zip: Path) -> Path:
    project=Path(project).resolve(strict=True)
    mlt=selected_timeline(project)
    font=export_font(project)
    manifest=project/"manifest.json"
    red_titles=(manifest.is_file() and manifest.resolve()==manifest and
                json.loads(manifest.read_text(encoding="utf-8-sig")).get("account_preset")=="torqlyncars")
    draft,meta,files,warnings,virtual=build(mlt,font,include_virtual=True,red_titles=red_titles)
    dst=Path(destination_zip)
    if dst.suffix.lower() != ".zip":
        raise ValueError("剪映导出目标必须是 ZIP 文件")
    dst.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(dir=dst.parent,suffix=".part");os.close(fd)
    folder="工作台_"+draft["name"][:38]+"_"+draft["id"][:8]+"/"
    try:
        with zipfile.ZipFile(tmp,"w",allowZip64=True) as z:
            for path,archive in files.items():
                z.write(path,folder+archive)
            if font:
                z.write(font,folder+"Fonts/"+font.name)
                z.write(HERE.parent.parent/"licenses/Apache-2.0.txt",folder+"licenses/Roboto-Apache-2.0.txt")
            if any(t["type"]=="text" and t["name"]==TITLE_TRACK for t in draft["tracks"]):
                z.write(TITLE_FONT,folder+"Fonts/"+TITLE_FONT.name)
                z.write(HERE.parent.parent/"licenses/OFL-1.1.txt",folder+"licenses/Poppins-OFL-1.1.txt")
            for file,value in [("draft_content.json",draft),("draft_meta_info.json",meta),("draft_virtual_store.json",virtual)]:
                z.writestr(folder+file,json.dumps(value,ensure_ascii=False,separators=(",",":")),compress_type=zipfile.ZIP_DEFLATED)
            z.write(HERE/"bind-media.cmd",folder+"bind-media.cmd")
            z.write(HERE/"bind-media.ps1",folder+"bind-media.ps1")
            for file in ("NOTICE.txt","LICENSE"):
                z.write(HERE/file,folder+"licenses/"+file)
            z.writestr(folder+"使用说明.txt",("\ufeff"+INSTRUCTIONS+"\r\n\r\n"+"细节核对\r\n"+"\r\n".join(sorted(warnings))).encode("utf8"))
        with zipfile.ZipFile(tmp,"a",allowZip64=True) as z:
            # Hash the actual archived bytes. An unchanged episode gets the same install
            # key across exports even though each export has fresh internal object UUIDs.
            stable=hashlib.sha256(b"workbench-jianying-install-v2-with-media-bin\0"+mlt.read_bytes())
            records=[]
            for entry in z.infolist():
                if not entry.filename.startswith(folder):
                    continue
                relative=entry.filename[len(folder):]
                with z.open(entry) as resource:
                    check=hashlib.file_digest(resource,"sha256").hexdigest()
                records.append(dict(path=relative,size=entry.file_size,sha256=check))
                if relative.startswith(("Resources/","Fonts/")):
                    stable.update(relative.encode("utf8")+b"\0"+check.encode("ascii"))
            z.writestr("workbench-package.json",json.dumps(dict(schema=1,key=stable.hexdigest(),
                            folder=folder.rstrip("/"),draft_id=draft["id"],files=records),ensure_ascii=False))
            z.write(HERE/"install-draft.ps1","install-draft.ps1")
            z.write(HERE/"install-draft.cmd","一键安装并打开剪映.cmd")
        os.replace(tmp,dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return dst


INSTRUCTIONS = """Windows 请完整解压到桌面或下载文件夹，双击最外层的「一键安装并打开剪映.cmd」。它会查找剪映当前的草稿位置、校验素材并安装。再次点击不会覆盖已编辑的草稿。进入剪映后请从草稿首页打开对应项目。\n如需手动操作，剪映专业版「设置 / 草稿位置」中可查看真实草稿目录。
关闭剪映，将解压得到的「工作台_…」文件夹完整复制到该目录，与其他草稿同级。
进入刚复制的文件夹，双击 bind-media.cmd。它仅校验这个新草稿的素材并把媒体路径绑定到本机，
不会修改剪映的总索引和其他工程。绑定完成后打开剪映，从草稿首页查看新工程。
若未列出，请先核对草稿位置与目录层级，并记录剪映版本。请勿覆盖已有草稿。
如需换电脑或位置，请重新从原 ZIP 解压绑定；保留原 ZIP 作为备份。
本包不携带账号、密钥和运行环境。字体和编解码能力取决于剪映版本。"""

