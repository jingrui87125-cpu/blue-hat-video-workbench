"""Compose the first settled shot from the brief and the operator's actual media."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps, PngImagePlugin

from align_words import tokens
from brand_layout import brand_stack, badge_cue, first_setup, known_emblem, opening_view, trim_vehicle
from editor import plan_titles
from frame_guides import PICTURE_BOTTOM, TEXT
from import_script import read_script
from typewriter import title_still
from workbench_layers import FRAME_SIZE, caption_layer, portrait_rect, detail_rect

ROOT = Path(__file__).resolve().parent
LIBRARY = ROOT / "assets/opening_library"
REFERENCE_FRAME = 12   # The entry has settled after frame 9; this is a readable 0.40s layout.
LANCZOS = Image.Resampling.LANCZOS


def _signature(value):
    blob = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()


def _vehicle_notes(script):
    clues = r"车型锁定|年款|主车优先|车漆|原厂配色|主车颜色|paint|model year|factory colo[u]?r"
    return [note for note in script.get("notes",[]) if re.search(clues,note,re.I)]


def _catalog_entry(script):
    first = script["scenes"][0]
    records = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))
    for entry in records:
        if entry["first_visual"] != _signature(first["visual"]):
            continue
        if script.get("notes"):
            # Preserve the exact supplied year, variant and paint. In particular the
            # generic "car and emblem fly in" cue is shared by different episodes.
            if entry["title"] == script["title"] and entry["vehicle_notes"] == _signature(_vehicle_notes(script)):
                return entry
        elif (entry["speech_signature"] == _signature([s["narration"] for s in script["scenes"]])
              or (script["title"] == entry["title"] and entry["first_narration"] == _signature(first["narration"]))):
            return entry
    return None


def _image(path):
    with Image.open(path) as source:
        if source.width * source.height > 40_000_000:
            raise ValueError(f"图片太大，请将 {Path(path).name} 缩小至 4000 万像素以内。")
        image = ImageOps.exif_transpose(source).convert("RGBA")
    image.thumbnail((2700, 2700), LANCZOS)
    return image


def prepare_cutout(source, target):
    """Trim transparent padding; remove only a uniform, edge-connected background."""
    target = Path(target)
    image = _image(source)
    alpha = image.getchannel("A")
    retained_background = alpha.getextrema()[0] == 255
    if retained_background:
        rgb = np.asarray(image.convert("RGB"), dtype=np.int16)
        edges = np.concatenate((rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]))
        color = np.median(edges, axis=0)
        deviations = np.max(np.abs(edges-color), axis=1)
        if np.quantile(deviations, .80) <= 13:
            distance = np.max(np.abs(rgb-color), axis=2)
            similar = distance <= max(15, np.quantile(deviations, .8)+8)
            connected = Image.fromarray(np.pad(similar.astype("uint8"), 1, constant_values=1)).copy()
            ImageDraw.floodfill(connected, (0,0), 2)
            keep = np.asarray(connected)[1:-1,1:-1] != 2
            if not keep.any():
                raise ValueError(f"{Path(source).name} 中未检测到可见主体，请上传包含人物或主画面的图片。")
            if keep.mean() >= .006:
                image.putalpha(Image.fromarray(keep.astype("uint8")*255))
                retained_background = False
    box = image.getchannel("A").point(lambda a: 255 if a >= 8 else 0).getbbox()
    if not box:
        raise ValueError(f"{Path(source).name} 全部透明，请上传包含可见主体的图。")
    target.parent.mkdir(parents=True, exist_ok=True)
    info = PngImagePlugin.PngInfo()
    info.add_text("original_background", "kept" if retained_background else "cutout")
    # The browser annotates the oriented upload before thumbnailing and trimming.
    info.add_text("upload_crop", json.dumps([*image.size, *box]))
    image.crop(box).save(target,pnginfo=info)
    return target


def _paste(canvas, image, rect):
    x, y, w, h = (round(v) for v in rect)
    canvas.alpha_composite(image.convert("RGBa").resize((w,h), LANCZOS).convert("RGBA"), (x,y))


def _opening_text(script, entry, *, caption_case='upper'):
    scene = script["scenes"][0]
    stamp = REFERENCE_FRAME / 30
    same_voice = entry and entry["first_narration"] == _signature(scene["narration"])
    words = entry.get("opening_words") if same_voice else None
    if not words:
        words = tokens({"scenes":[scene]})
        if not words:
            raise ValueError("首行没有可预览的英文口播词。")
        # For a new brief the final alignment is available only after narration exists.
        elapsed = 0.
        for word in words:
            seconds = max(.14, min(.45, len(word["spoken"])*.042 + .065))
            word.update(start=elapsed, end=elapsed+seconds)
            elapsed += seconds
    active = max((i for i,w in enumerate(words) if w['start']<=stamp), default=0)
    from workbench_layers import caption_text
    spoken = tokens({"scenes":[scene]})[active]['spoken'] if caption_case=='source' else words[active]['word']
    subtitle = caption_text(spoken, caption_case)
    same_titles = same_voice and entry.get("first_titles") == scene["titles"]
    if same_titles and "opening_titles" in entry:
        slots = entry["opening_titles"]
    else:
        timed_words = tokens({"scenes":[scene]})
        # Use the known first words, then estimate the rest solely for this early title decision.
        for idx,word in enumerate(timed_words):
            if idx < len(words):
                word.update(start=words[idx]["start"], end=words[idx]["end"])
            else:
                start = timed_words[idx-1]["end"]
                word.update(start=start,end=start+max(.14, min(.45,len(word["spoken"])*.042+.065)))
        slots = plan_titles(scene, timed_words, 0, max(REFERENCE_FRAME+1, round(timed_words[-1]["end"]*30)))
    slot = next((x for x in slots if x["start"] <= REFERENCE_FRAME < x["end"]), None)
    return subtitle, slot


def _generate_missing(project, script, mode, need_vehicle, need_badge, anchor, *, account=None):
    """Generate just the missing first-shot artwork, never the entire storyboard."""
    from visual_provider import cached_generation, cli, evidence, stage_image, asset_provider

    if asset_provider()=="dreamina":
        command=cli()
        if not (Path(command).is_file() or shutil.which(command)):
            raise ValueError("本机未找到即梦 CLI")
    # Generation records are keyed by model, prompt and reference bytes. A font change or
    # a second upload of the same brief must not submit another paid generation.
    fresh = (project/"manifest.json").is_file() and json.loads((project/"manifest.json").read_text(encoding="utf-8-sig")).get("fresh_media")
    cache = project / "preview_assets" / "generation" if fresh else project.parent / ".opening-generation-cache"
    if account and not fresh:
        from account_presets import _root
        cache = _root(project.parent, account) / '.opening-generation-cache'
    cache.mkdir(parents=True, exist_ok=True)
    setup = first_setup(script["scenes"][0])
    spec = evidence(script) + "\n第一镜头：" + setup
    screen = "green" if re.search("magenta|purple|紫色|洋红",spec,re.I) else "magenta"
    backdrop = "绿幕 #00ff00" if screen == "green" else "洋红幕 #ff00ff"
    flags = ["--model_version="+os.environ.get("DREAMINA_IMAGE_MODEL","4.5"),
             "--resolution_type=2k","--ratio="+("9:16" if mode=="full" else "21:9"),"--generate_num=1"]
    vehicle = emblem = None
    if need_vehicle:
        import blue_generation as blue
        refs,req=blue.opening_request(project,script["scenes"][0],account=account)
        if mode == "full":
            description = "根据第一镜头拍摄要求生成一个真实汽车视频的竖屏实景定格帧，画面铺满，保留自然环境。"
        else:
            framing = ("单独展示指定零件或局部的近景。" if mode=="detail" else
                       "完整主车棚拍，车头朝左，按第一镜头选择视角，轮胎和外侧后视镜完整。")
            description = framing+"中性棚拍光真实漆面，阴影边缘窄。只用纯色"+backdrop+"背景，无其他物体或拼图。"
        if req and req["card"]:
            raw,_=refs.generate(cache,req["category"],blue.card_brief(backdrop),
                                [f.replace("21:9","3:2").replace("9:16","3:2") for f in flags],
                                cached_generation,slot="preview/first",card=True,copy=req["copy"])
            vehicle=project/"preview_assets/generated_subject.png"
            bg_meta=json.loads((project/"manifest.json").read_text(encoding="utf-8-sig")) if (project/"manifest.json").is_file() else {}
            bg=project/bg_meta["background"] if bg_meta.get("background") else None
            blue.card_artifact(raw,vehicle,screen,stage_image,full=req["full"],background=bg)
        elif req:
            # No current car photo exists here; only the episode brief determines identity.
            identity_notes="\n".join([script["title"],*_vehicle_notes(script)])
            framing=("拍摄适合竖屏的视频实景首帧。" if mode=="full" else "横版独立素材，主体外均匀纯"+backdrop+"背景，保留内部场景与道具。")
            raw,_=refs.generate(cache,req["category"],framing+"只按本期需求确认车型，不采用旧参考图的车型。禁止拼图、水印和未经指定的文字。\n本期车型："+identity_notes+"\n本镜："+req["scope"],
                                flags,cached_generation,slot="preview/first",full_frame=mode=="full")
        else:
            raw = cached_generation(cache,"text2image",description+"无字幕、标题、播放器或水印。\n"+spec,flags)
        if vehicle is None:
            if mode=="full":
                vehicle=raw
            else:
                vehicle=project/"preview_assets/generated_subject.png"
                stage_image(raw,vehicle,screen)
        anchor = raw
    if need_badge:
        prompt = "车身原厂品牌的单枚正面金属厂徽，银边清晰，独立完整，正对镜头，均匀纯"+backdrop+"背景，不带地面、投影、文字或车辆。\n"+spec
        operation = "image2image" if anchor else "text2image"
        image = cached_generation(cache,operation,prompt,[flag.replace("21:9","1:1").replace("9:16","1:1") for flag in flags],anchor)
        emblem=project/"preview_assets/generated_emblem.png"
        stage_image(image,emblem,screen,(700,700))
    return vehicle,emblem


def _verified_library_work(script, entry):
    if not entry or not entry.get("source_project"):
        return None,None
    project = ROOT.parent / entry["source_project"]
    work, library = project/"work", project/"媒体/画面/assets.json"
    speech = [sc["narration"] for sc in script["scenes"]]
    known_visuals = _signature([(sc["visual"],sc["titles"]) for sc in script["scenes"]]) == entry["visuals_signature"]
    if not library.is_file() or _signature(speech) != entry["speech_signature"]:
        return None,None
    aligned = work/"script.json"
    # An edited narration requires a fresh alignment even for the same model.
    matching_work = aligned.is_file() and [
        sc["narration"] for sc in json.loads(aligned.read_text(encoding="utf-8"))["scenes"]
    ] == speech
    return (str(work) if matching_work else None, str(library) if known_visuals else None)


def _placeholder(canvas, font, mode):
    surface = ImageDraw.Draw(canvas)
    rect=(138,343,942,743)
    surface.rounded_rectangle(rect,radius=22,fill="#dee2e4",outline="#94a1a9",width=3)
    face=ImageFont.truetype(str(font),46)
    subface=ImageFont.truetype(str(font),25)
    label="OPENING SHOT" if mode=="full" else "OPENING VISUAL"
    surface.text((540,520),label,font=face,fill="#435561",anchor="mm")
    surface.text((540,580),"ASSET PENDING",font=subface,fill="#5c6971",anchor="mm")


def make_preview(project: Path, manifest: dict) -> dict:
    project = Path(project).resolve()
    output = project/"preview_assets"
    output.mkdir(exist_ok=True)
    def selected(key):
        value=manifest.get(key)
        return (project/str(value)).resolve(strict=True) if value else None
    def local(path):
        return str(path.relative_to(project)) if path else None
    front = selected("front")
    if front is None:
        raise ValueError("请先上传一张 IP 正面图。")
    brief = selected("brief")
    if brief is None:
        raise ValueError("请先上传需求表。")
    try:
        script=read_script(brief)
    except ValueError as exc:
        raise ValueError("需求表需要英文口播和主画面两列，且第一行应含有效英文口播。") from exc
    scene=script["scenes"][0]
    account = manifest.get('account_preset')
    caption_case = (manifest.get('account_style') or {}).get('caption_case','upper')
    entry = None if manifest.get("fresh_media") or account else _catalog_entry(script)
    subtitle,slot = _opening_text(script,entry,caption_case=caption_case)
    mode=opening_view(scene)
    from torqlyn_opening import power_hook,stamp
    hook=power_hook(scene,account)
    from blue_generation import opening_request
    _,blue_opening=opening_request(project,scene,account=account)
    if blue_opening:
        if blue_opening["full"]:mode="full"
        elif blue_opening["card"] or blue_opening["category"] not in ("vehicle_side","vehicle_hero"):mode="detail"
    subtitle_font=selected("subtitle_font_path") or ROOT/"assets/template/RobotoCondensed-Black.ttf"
    title_font=selected("title_font_path")
    subtitle_size, title_size=int(manifest.get("subtitle_size",110)),int(manifest.get("title_size",108))
    if not 1 <= subtitle_size <= 500 or not 1 <= title_size <= 500:
        raise ValueError("字号超出预览范围。")
    warnings=[]
    vehicle, emblem=selected("vehicle"),selected("emblem")
    source_kind="上传" if vehicle else "素材库"
    if entry:
        vehicle = vehicle or LIBRARY/entry["vehicle"]
        emblem = emblem or LIBRARY/entry["emblem"]
    setup=first_setup(scene)
    wants_badge=(emblem is not None or badge_cue(scene, setup, 1)
                 or bool(re.search(r'(?:VW|BMW|Lexus|Dodge|大众|雷克萨斯|道奇)标',setup,re.I)))
    wants_badge = wants_badge and mode not in ("full","detail") and not re.search(r'不(?:要|加|用|显示)[^，。;；]{0,6}车标|无车标|without.{0,10}(?:logo|emblem)',setup,re.I)
    if wants_badge and emblem is None and not manifest.get("fresh_media"):
        emblem=known_emblem(script["title"])
    auto_generate = manifest.get("generate_missing", os.environ.get("WORKBENCH_DREAMINA_PREVIEW") == "1") is True
    if auto_generate and (vehicle is None or (wants_badge and emblem is None)):
        try:
            generated, brand=_generate_missing(project,script,mode,vehicle is None,wants_badge and emblem is None,vehicle,
                                               **({'account':account} if account else {}))
            if generated:
                from toookens_media import provider
                vehicle,source_kind=generated,("Toookens" if provider()=="toookens" else "即梦")
            emblem=emblem or brand
        except (OSError, RuntimeError, ValueError, ImportError, subprocess.SubprocessError) as exc:
            warnings.append("首镜自动取图未完成，请补传图片后重新预览。"+str(exc).splitlines()[0][:180])
    ready = bool(vehicle and (not wants_badge or emblem))
    if vehicle is None:
        warnings.append("首镜主画面待补。请上传第一镜头的主体图后重新预览。")
    if wants_badge and emblem is None:
        warnings.append("分镜要求独立车标，请补传透明车标后重新预览。")
    background = selected("background") or ROOT/"assets/template/warm_gray.png"
    canvas=Image.new("RGBA",FRAME_SIZE,"#d3cdcc")
    canvas.alpha_composite(ImageOps.fit(_image(background),FRAME_SIZE,method=LANCZOS))
    background_file=output/"background.png"
    canvas.convert("RGB").save(background_file)
    front_file=prepare_cutout(front,output/"front.png")
    with Image.open(front_file) as image:
        portrait=image.convert("RGBA")
    if portrait.info.get("original_background")=="kept":
        warnings.append("IP 正面图自带背景，首镜保留了原图背景。上传透明人物 PNG 可获得剪贴效果。")
    picture_top=None
    vehicle_file=emblem_file=None
    if vehicle:
        if mode=="full":
            vehicle_file=output/"opening.png"
            keyframe=ImageOps.fit(_image(vehicle),FRAME_SIZE,method=LANCZOS)
            canvas.alpha_composite(keyframe)
            canvas.convert("RGB").save(vehicle_file)
        else:
            vehicle_file=prepare_cutout(vehicle, output/"opening.png")
            vehicle_layer=trim_vehicle(vehicle_file)
            if vehicle_layer.info.get("original_background")=="kept":
                warnings.append("首镜主体自带背景，预览按矩形图片排入。")
            if wants_badge and emblem:
                emblem_file=prepare_cutout(emblem,output/"emblem.png")
            # Brand-stack sizing is shared with the 76% width production opening.
            # The motion compositor hides the emblem when the first title starts typing.
            badge = _image(emblem_file) if emblem_file and not slot else None
            car,car_xy,brand,badge_xy,_=brand_stack(vehicle_layer,badge,max_car_width=846 if hook else 820)
            if brand:canvas.alpha_composite(brand,badge_xy)
            if mode=="detail":
                rect = detail_rect(vehicle_layer.size,bool(slot))
                picture_top = rect[1]
                _paste(canvas,vehicle_layer,rect)
            else:
                picture_top=car_xy[1]+car.getchannel('A').getbbox()[1]
                canvas.alpha_composite(car,car_xy)
    else:
        _placeholder(canvas,subtitle_font,mode)
    if hook:
        stamp(canvas,hook,output,picture_top)
    elif slot:
        series_default=title_font is None and title_size==108
        options=dict(qualifier=slot.get("qualifier"),metal=slot.get("metal",False))
        title_img=title_still(slot["label"],slot["style"],title_font,None if series_default else title_size,**options)
        if series_default and picture_top and picture_top > TEXT[1]+165 and not any(options.values()):
            room=round(picture_top)-TEXT[1]-38
            title_img=title_still(slot["label"],slot["style"],None,None,fit_height=room)
            canvas.alpha_composite(title_img,((1080-title_img.width)//2,round(picture_top)-38-title_img.height+14))
        elif series_default:
            from motion_edit import series_title_limits
            ink=title_img.getchannel("A").point(lambda a: 255 if a>=25 else 0).getbbox()
            width,height=ink[2]-ink[0],ink[3]-ink[1]
            if width/max(1,height)>9.7 and len(slot['label'].split())>=2 and '↔' not in slot['label']:
                title_img=title_still(slot["label"],slot["style"],None,None,wrap=True)
                ink=title_img.getchannel("A").point(lambda a: 255 if a>=25 else 0).getbbox()
            width,height=ink[2]-ink[0],ink[3]-ink[1]
            max_w,max_h=series_title_limits(slot["label"],title_img.height,width,height)
            scale=min(max_w/width,max_h/height)
            _paste(canvas,title_img,(540-(ink[0]+ink[2])*scale/2, TEXT[1]+4-ink[1]*scale,
                                     title_img.width*scale,title_img.height*scale))
        else:
            canvas.alpha_composite(title_img,((1080-title_img.width)//2,TEXT[1]+4))
    if mode!="full" or re.search(r'下方固定|缩为|角落|画中画|inset',scene["visual"],re.I):
        _paste(canvas,portrait,portrait_rect(portrait,"inset" if mode=="full" else "main"))
    canvas.alpha_composite(caption_layer(subtitle,subtitle_font,subtitle_size,case=caption_case))
    canvas.convert("RGB").save(project/"preview.png",compress_level=4)
    existing_work,visual_manifest=_verified_library_work(script,entry)
    saved=dict(vehicle=local(vehicle_file),emblem=local(emblem_file),front=local(front_file),background=local(background_file),
               mode=mode,visual_manifest=visual_manifest,existing_work=existing_work,subtitle=subtitle,
               title=(hook+' WHP') if hook else (slot["label"] if slot else None),preview_frame=REFERENCE_FRAME,ready=ready)
    if blue_opening and vehicle_file:
        saved["opening_style_category"]=blue_opening["category"] or "neutral_parameter_card"
        saved["opening_style_source"]="uploaded" if selected("vehicle") else ("generated" if auto_generate else "library")
    (project/"preview_assets.json").write_text(json.dumps(saved,indent=2,ensure_ascii=False),encoding="utf-8")
    return dict(project_name=script["title"],subtitle=subtitle,warnings=warnings,ready=ready,
                details={"source":source_kind if vehicle else "待补","preview_frame":REFERENCE_FRAME,
                         "title":saved["title"],"reference_timing":bool(entry and entry.get("opening_words"))})
