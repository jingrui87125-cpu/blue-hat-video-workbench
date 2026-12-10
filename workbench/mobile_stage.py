"""Mobile-size illustrations and directional overlays, rendered at the spoken cue length."""
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from shotcut import media_tool

SIZE = (920, 420)
FONT = Path(__file__).parent / "assets/type/Roboto-Black.ttf"
DARK = "#15222F"
WHITE = "#F8FBFF"
COOL = "#4DE8FC"
WARM = "#FF9853"
VERSION = 4


def fit(image, width, height):
    ratio = min(width / image.width, height / image.height)
    size = (max(1, round(image.width * ratio)), max(1, round(image.height * ratio)))
    return image.convert("RGBa").resize(size, Image.Resampling.LANCZOS).convert("RGBA")


def place(image, source, box):
    x, y, right, bottom = box
    scaled = fit(source, right-x, bottom-y)
    image.alpha_composite(scaled, (x+(right-x-scaled.width)//2, y+(bottom-y-scaled.height)//2))


def subject(image):
    alpha = image.getchannel("A")
    box = alpha.point(lambda value: 255 if value > 18 else 0).getbbox()
    if box is None:
        raise ValueError("The supplied stage illustration contains no visible subject")
    # Keep antialiasing at the outline.
    l,t,r,b = box
    return image.crop((max(0,l-2),max(0,t-2),min(image.width,r+2),min(image.height,b+2)))


def prepare_still(image, focus=.36, macro=True):
    """Use an enlarged detail alongside the complete view for tall, narrow subjects."""
    cut = subject(image)
    frame = Image.new("RGBA", SIZE)
    if macro and cut.width / cut.height < .73:
        # Frame the component at its natural orientation. The second view is an
        # optical enlargement from the same part with a fixed crop across frames.
        view_h = min(cut.height, max(1, round(cut.width * .82)))
        top = round(min(max(0, cut.height * focus - view_h / 2), cut.height - view_h))
        detail = cut.crop((0,top,cut.width,top+view_h))
        place(frame, cut, (4,5,330,415))
        panel = Image.new("RGBA",(563,402))
        fill = ImageDraw.Draw(panel)
        fill.rounded_rectangle((0,0,562,401),radius=23,fill="#E6E3DF",outline="#B1AFAE",width=3)
        place(panel,detail,(9,4,554,398))
        frame.alpha_composite(panel,(349,9))
    else:
        place(frame,cut,(4,3,916,417))
    return frame


# Keep the endpoint names that can be mapped unambiguously from a production note.
# A cut sequence such as “车标 → 整车” describes editing, not physical transfer.
ENDPOINTS = {
    "DRIVESHAFT":r"传动轴|drive[ -]?shaft", "REAR WHEELS":r"后轮|rear wheels?",
    "REAR AXLE":r"后轴|rear axle", "FRONT AXLE":r"前轴|front axle",
    "GEARBOX":r"变速(?:箱|器)|gearbox|transmission", "DIFFERENTIAL":r"差速器|differential",
    "INJECTOR":r"喷油(?:嘴|器)|injectors?", "CYLINDER":r"气缸|汽缸|缸内|cylinders?",
    "INTAKE PORT":r"进气(?:歧管|道|口)|intake (?:port|manifold)",
    "EXHAUST":r"排气(?:前段|口|管|歧管)?|exhaust", "TURBINE":r"涡轮(?:机)?|turbine",
    "COMPRESSOR":r"压气机|压缩机|compressor", "INTERCOOLER":r"中冷器|intercooler",
    "THROTTLE":r"节气门|throttle", "AIR FILTER":r"空气滤(?:芯|清器)|空滤|air filter",
    "CONTROLLER":r"控制器|controller", "ECU":r"发动机电脑|\becu\b",
    "FUEL PUMP":r"燃油泵|油泵|fuel pump", "FUEL RAIL":r"油轨|fuel rail",
    "RADIATOR":r"散热器|radiator", "WATER PUMP":r"水泵|water pump",
    "CRANK":r"曲轴|crank(?:shaft)?", "PULLEY":r"皮带轮|pulley",
    "PISTON":r"活塞|piston", "ENGINE":r"发动机|引擎|engine",
}
RELATION = re.compile(r"指向|流向|流入|进入|流至|输往|输出至|传递(?:至|给|到)|送(?:至|入|到)|传至|喷入|驱动|通向|带动|到达|至|到|向|→|->|\b(?:to|into|towards?|drives|feeds)\b",re.I)
FLOW_REQUEST = re.compile(r"箭头|流动|气流|流向|传递|驱动|喷入|喷射|力矩|扭矩|输送|供油|arrow|flow|deliver|torque|inject|drives|feeds",re.I)


def endpoint(fragment, last=False):
    hits=[(m.start(),-(m.end()-m.start()),name) for name,expr in ENDPOINTS.items()
          for m in re.finditer(expr,fragment,re.I)]
    if not hits:return None
    if last:
        return min(hits,key=lambda h:(-h[0],h[1]))[2]
    return min(hits)[2]


def explicit_flow(text):
    for clause in re.split(r"[。；;.!?]",text):
        if not FLOW_REQUEST.search(clause):
            continue
        for join in RELATION.finditer(clause):
            # In “流向” the whole word is one relation. Ignore unmatched mentions
            # of “箭头” without an identified origin and destination.
            src=endpoint(clause[:join.start()],last=True)
            dst=endpoint(clause[join.end():])
            if src and dst and src!=dst:
                return dict(mode="transfer",source=src,target=dst)
        # Preserve explicitly authored English endpoints beyond the glossary.
        pair=re.search(r"\bfrom\s+(?:the\s+)?([a-z][a-z -]{0,19}?)\s+(?:to|into)\s+(?:the\s+)?([a-z][a-z -]{0,19}?)(?:[,;.]|$)",clause,re.I)
        if pair and all(len(v.split())<=3 for v in pair.groups()):
            names=[v.strip().upper() for v in pair.groups()]
            if all(any(ord(c)<128 and c.isalpha() for c in v) for v in names):
                return dict(mode="transfer",source=names[0],target=names[1])
    return None


def inferred_flow(text, scene, include_scene=False):
    """Use staged flow only for a directed physical or control relationship."""
    text=text.lower()
    visual=scene.get("visual","").lower().split("人物")[0]
    explicit=explicit_flow(text)
    if explicit:return explicit
    candidate=explicit_flow(visual)
    if candidate and (include_scene or any(endpoint(text)==candidate[k] for k in ("source","target"))):
        return candidate
    if re.search(r"cylinder pressure|燃烧压力|向下压力|缸压",text):
        return dict(mode="pressure",source="CYLINDER PRESSURE",target="PISTON")
    if re.search(r"intercooler|中冷器",text) and re.search(r"气流|airflow|冷端|流向|cool",visual):
        return dict(mode="exchange",source="HOT AIR",target="COOL AIR")
    if re.search(r"manifold|歧管|downpipe|排气前段",text) and re.search(r"气流|排气流|flow|热端",visual) and not re.search(r"喷射|injection",visual):
        if re.search("downpipe|排气前段",text):
            return dict(mode="transfer",source="TURBINE",target="EXHAUST")
        return dict(mode="transfer",source="EXHAUST",target="TURBINE")
    if re.search(r"port inject|歧管喷射",text) and re.search(r"喷油|injection",visual):
        return dict(mode="transfer",source="INJECTOR",target="INTAKE PORT")
    if re.search(r"fuel control|供油控制",text) and re.search(r"控制器|controller",visual):
        return dict(mode="transfer",source="CONTROLLER",target="INJECTOR")
    if re.search(r"torque management|扭矩管理",text) and re.search(r"控制|电脑|标定|calibration|command",visual):
        return dict(mode="transfer",source="COMMAND",target="GEARBOX")
    if re.search(r"belt.drive|皮带.*(?:带动|驱动)|皮带轮.*(?:带动|驱动)",text):
        return dict(mode="transfer",source="CRANK",target="PULLEY")
    return None


def inferred_callouts(description, scene):
    desc=description.lower()
    if re.search(r"forged piston|锻造活塞",desc) and re.search(r"连杆|connecting rod|\brods?\b",desc+" "+scene.get("visual",""),re.I):
        return [{"text":"PISTON","point":[.5,.14]},{"text":"CONNECTING ROD","point":[.5,.72]}]
    if re.search(r"transmission|变速箱|torque management",desc):
        return [{"text":"TRANSMISSION","point":[.56,.52]}]
    # An author can specify a literal English part label in a Chinese production table.
    match=re.search(r'(?:标注|标明|label(?:led)?)\s*[：:]?\s*[「“"]([A-Za-z][A-Za-z0-9 -]{0,23})[」”"]',description,re.I)
    if match:
        return [{"text":match[1].strip().upper(),"point":[.50,.50]}]
    return []


def callout_still(cut, annotations):
    if not 1 <= len(annotations) <= 2:
        raise ValueError("每个镜头可放一至两个部件标注；更多标注请按口播拆镜头")
    image=Image.new("RGBA",SIZE)
    pts=[tuple(item.get("point",[.5,.5])) for item in annotations]
    if not all(0<=px<=1 and 0<=py<=1 for px,py in pts):
        raise ValueError("部件标注 point 的坐标须在 0 到 1 之间")
    if cut.width/cut.height < .65 and len(annotations)==2:
        # A diagonal two-end component can use the full panel diagonal; move
        # both leader anchors through the same image-space rotation.
        a=math.radians(43); w,h=cut.size
        rotated=cut.rotate(43,Image.Resampling.BICUBIC,expand=True)
        bbox=rotated.getchannel("A").getbbox()
        cut=rotated.crop(bbox)
        pts=[((rotated.width/2+math.cos(a)*(px-.5)*w+math.sin(a)*(py-.5)*h-bbox[0])/cut.width,
              (rotated.height/2-math.sin(a)*(px-.5)*w+math.cos(a)*(py-.5)*h-bbox[1])/cut.height) for px,py in pts]
    part=fit(cut,406,406)
    x=(422-part.width)//2
    y=(420-part.height)//2
    image.alpha_composite(part,(x,y))
    draw=ImageDraw.Draw(image)
    for i, item in enumerate(annotations):
        px,py=pts[i]
        tip=(x+round(part.width*px),y+round(part.height*py))
        center=210 if len(annotations)==1 else 98+i*221
        edge=438
        line=[tip,(400,tip[1]),(424,center),(edge+6,center)]
        draw.line(line,fill=DARK,width=9,joint="curve")
        draw.line(line,fill=COOL,width=4,joint="curve")
        draw.ellipse((tip[0]-7,tip[1]-7,tip[0]+7,tip[1]+7),fill=COOL,outline=DARK,width=3)
        draw.rounded_rectangle((edge,center-66,910,center+66),radius=14,fill=DARK)
        label(image,item["text"],(edge+11,center-59,899,center+59),WHITE)
    return image


def label_lines(text, width, height):
    """Measure the actual glyphs, keeping short labels large and wrapping at words."""
    words = text.upper().split()
    if not words:
        raise ValueError("Flow endpoints need a label")
    variants = [[text.upper()]] + [[" ".join(words[:i])," ".join(words[i:])] for i in range(1,len(words))]
    for size in range(68,39,-2):
        font = ImageFont.truetype(str(FONT),size)
        for lines in variants:
            boxes = [font.getbbox(s,anchor="ls") for s in lines]
            if max(b[2]-b[0] for b in boxes)<=width and sum(b[3]-b[1] for b in boxes)+5*(len(lines)-1)<=height:
                return font,lines,boxes
    raise ValueError("请缩短流向标注以便手机阅读："+text)


def label(frame, text, box, color):
    x,y,r,b = box
    font,lines,boxes = label_lines(text,r-x,b-y)
    total = sum(rect[3]-rect[1] for rect in boxes) + (len(lines)-1)*5
    dy = y + (b-y-total)//2
    draw = ImageDraw.Draw(frame)
    for line, rect in zip(lines,boxes):
        dx = x+(r-x-(rect[2]-rect[0]))//2-rect[0]
        draw.text((dx,dy-rect[1]),line,font=font,anchor="ls",fill=color)
        dy += rect[3]-rect[1]+5


def flow_base(cut, flow):
    mode=flow["mode"]
    if mode not in ("pressure","transfer","exchange"):
        raise ValueError("Unsupported flow mode: "+mode)
    frame=Image.new("RGBA",SIZE)
    dr=ImageDraw.Draw(frame)
    dr.rounded_rectangle((2,2,917,417),24,fill=DARK,outline="#41566A",width=4)
    if mode=="pressure":
        # The force acts on the crown. Show that surface at macro scale instead
        # of using most of the panel for the long rod below it.
        crown=cut.crop((0,0,cut.width,min(cut.height,max(1,round(cut.width*.76)))))
        obj=fit(crown,443,263)
        frame.alpha_composite(obj,(666-obj.width//2,135))
        label(frame,flow["source"],(16,30,437,207),WARM)
        label(frame,flow["target"],(30,260,426,365),WHITE)
        paths=[((666,19),(666,129),WARM)]
    else:
        place(frame,cut,(122,6,798,267))
        label(frame,flow["source"],(16,280,335,405),WARM if mode=="exchange" else WHITE)
        label(frame,flow["target"],(586,280,904,405),COOL)
        paths=([((20,150),(154,150),WARM),((766,150),(900,150),COOL)] if mode=="exchange"
               else [((341,342),(579,342),COOL)])
    return frame,paths


def arrow(draw, start, end, progress, color):
    x,y=start; dx,dy=end[0]-x,end[1]-y
    length=math.hypot(dx,dy); vx,vy=dx/length,dy/length
    # A constant destination and dim full-length guide make the first frame legible.
    draw.line((start,end),fill="#536779",width=9)
    draw.ellipse((end[0]-8,end[1]-8,end[0]+8,end[1]+8),outline=WHITE,width=3)
    reach=27+(length-27)*progress
    fx,fy=x+vx*reach,y+vy*reach
    bx,by=fx-27*vx,fy-27*vy
    draw.line((x,y,bx+3*vx,by+3*vy),fill=color,width=15)
    draw.polygon([(fx,fy),(bx-18*vy,by+18*vx),(bx+18*vy,by-18*vx)],fill=color)
    draw.ellipse((x-6,y-6,x+6,y+6),fill=WHITE)


def write_flow(dest, cut, flow, frames):
    base,paths=flow_base(cut,flow)
    cycles=max(1,round(frames/32))
    cycle_frames=frames/cycles
    args=[media_tool("ffmpeg"),"-nostdin","-v","error","-y","-f","rawvideo","-pix_fmt","rgba","-s","920x420","-r","30","-i","pipe:0","-an","-c:v","qtrle","-pix_fmt","argb","-threads","1",str(dest)]
    with subprocess.Popen(args,stdin=subprocess.PIPE) as proc:
        for i in range(frames):
            frame=base.copy(); draw=ImageDraw.Draw(frame)
            for j,(start,end,color) in enumerate(paths):
                # Hot input reaches the component before the cooled output starts.
                phase=(i%cycle_frames)/max(1,cycle_frames-1)
                progress=min(1,max(0,(phase-.34*j)/(.45 if len(paths)>1 else .72)))
                arrow(draw,start,end,progress,color)
            proc.stdin.write(frame.tobytes())
        proc.stdin.close()
        if proc.wait():
            raise RuntimeError("Flow illustration encoding failed")


def legacy_component(path,cue):
    """Rebuild identified V1 cards from their adjacent, unlabelled component photo."""
    if cue.get("mobile_ready") or cue.get("flow") or cue.get("callouts"):
        return path,cue
    stem = re.sub(r"^[0-9a-f]{12}_","",Path(path).stem)
    # The V1 curated kit has these stable role filenames. Use the source only
    # when present; applying another label to flattened art duplicates its text.
    recipes={
        "04_intercooler":("intercooler",{"flow":{"mode":"exchange","source":"HOT AIR","target":"COOL AIR"}}),
        "04_manifold":("manifold",{"flow":{"mode":"transfer","source":"EXHAUST","target":"TURBINE"}}),
        "04_downpipe":("downpipe",{"flow":{"mode":"transfer","source":"TURBINE","target":"EXHAUST"}}),
        "07_forged":("piston",{"callouts":[{"text":"PISTON","point":[.5,.14]},{"text":"CONNECTING ROD","point":[.5,.72]}]}),
        "07_pressure":("piston",{"flow":{"mode":"pressure","source":"CYLINDER PRESSURE","target":"PISTON"}}),
        "08_torque":("gearbox",{"flow":{"mode":"transfer","source":"COMMAND","target":"GEARBOX"}}),
        "11_damper":("damper",{"focus_y":.34}),
        "02_rwd":("rear",{"flow":{"mode":"transfer","source":"DRIVESHAFT","target":"REAR WHEELS"}}),
    }
    if stem in recipes:
        part,settings=recipes[stem]
        clean=Path(path).parent/"部件"/(part+".png")
        if clean.is_file():
            return clean,{**cue,**settings}
    return path,cue


def mobile_stage(path,cue,folder,frames):
    """Prepare stage images only. Full shots, authored motion and finished art retain their framing."""
    path,cue=legacy_component(Path(path),cue)
    if cue.get("turntable_range"):
        from product_turntable import fit_beat
        return fit_beat(path, cue["turntable_range"], frames, folder)
    if cue.get("mobile_ready") or path.suffix.lower() not in (".png",".jpg",".jpeg",".webp"):
        return path
    flow=cue.get("flow")
    stat=path.stat()
    key=json.dumps([VERSION,str(path.resolve()),stat.st_size,stat.st_mtime_ns,flow,
                    cue.get("focus_y",.36),cue.get("macro",True),cue.get("callouts"),frames if flow else None],sort_keys=True)
    suffix=".mov" if flow else ".png"
    folder=Path(folder); folder.mkdir(parents=True,exist_ok=True)
    target=folder/("mobile_"+hashlib.sha256(key.encode()).hexdigest()[:20]+suffix)
    if target.exists():return target
    with Image.open(path) as opened:
        img=opened.convert("RGBA")
    # Native matte/opaque graphics can contain typography and fixed coordinates.
    if not flow and not cue.get("callouts") and img.getchannel("A").getextrema()[0]==255 and img.size==SIZE:
        return path
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        tmp=Path(scratch)/("stage"+suffix)
        if flow:
            write_flow(tmp,subject(img),flow,frames)
        elif cue.get("callouts"):
            callout_still(subject(img),cue["callouts"]).save(tmp)
        else:
            prepare_still(img,float(cue.get("focus_y",.36)),bool(cue.get("macro",True))).save(tmp)
        os.replace(tmp,target)
    return target
