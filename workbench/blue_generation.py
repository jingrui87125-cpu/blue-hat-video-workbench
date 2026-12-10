"""Use blue-account reference pictures for one matching semantic role at a time."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile

from PIL import Image, ImageOps

VERSION = "blue-semantic-reference-v1"
CARDS = frozenset(("power_factory","power_wheel","price_used","mileage"))
GRAPHICS = frozenset(("power_factory","power_wheel","price_used","engine_config","engine_displacement",
                   "drivetrain_layout","ride_height_levels","seat_material","vehicle_weight","seat_count"))
PHOTOS = frozenset(("utility_scene","engine_bay","vehicle_side","chassis_overview","factory_scene",
                    "transfer_case","turbo_part","manual_gearbox"))
RED_PHOTOS=frozenset(("supercharged_engine","panoramic_roof","engine_parts_group","turbo_engine","fuel_grade","vehicle_front","vehicle_top","intercooler_loop","vehicle_hero"))
PHOTOS=PHOTOS | RED_PHOTOS
PHOTOS = PHOTOS | {"engine_long_block","clutch_disc","fuel_injection","exhaust_downpipe","traction_slip","vehicle_rear"}
GRAPHICS = GRAPHICS | CARDS
ALLOWED = GRAPHICS | PHOTOS
VEHICLE_DEPENDENT = ALLOWED - (CARDS | {"ride_height_levels"})
RATIOS = ((1,1),(3,2),(2,3),(3,4),(4,3),(16,9),(9,16),(21,9))
TITLE = re.compile(r"标签|徽章|参数(?:牌|卡)?|卡片|铭牌|图标|马力牌|功率牌|数值牌|价签|价格牌|价格卡|挂牌价|信息牌|展示牌|信息图|示意图|\b(?:badge|plaque|card|label|price tag|diagram|infographic)\b",re.I)
HP = r"(?:马力|匹马力|\b(?:hp|bhp|whp|horsepower|ps)\b|\d(?:\+|\s)*(?:hp|whp|ps)\b)"
OLD = r"(?:不(?:是|要|用|做|加|写|显示|展示|出现|生成|叠加|带)|禁止|无需|避免|不需要|不得|\b(?:not|no|without|omit|exclude)\s+)"
NORMAL = str.maketrans("馬輪廠價標籤動車數檔渦壓發雙軸幣輪驅組擋蓋艙舊紅側圖變氣積開體頂攝駛場僅腳高與後懸藍機傳產橫純總賣頭實階佈鑄應為這",
                        "马轮厂价标签动车数档涡压发双轴币轮驱组挡盖舱旧红侧图变气积开体顶摄驶场仅脚高与后悬蓝机传产横纯总卖头实阶布铸应为这")
def norm(text):
    return str(text or '').translate(NORMAL).translate(str.maketrans("額測質懸佈動懸載輛態錢貨購總級數籌礎達準單準輻況", "额测质悬布动悬载辆态钱货购总级数筹础达准单准辐况")).lower()

def asserted(text):
    # Drop exclusions locally; e.g. "原厂马力牌，不是轮上马力".
    return re.sub(OLD+r"[^,，；;。\n]*"," ",norm(text))

def hit(pattern, text):
    return bool(re.search(pattern,text,re.I))

def phases(visual):
    visual=re.split(r"[。；;]\s*(?:人物|讲解人|主持人)",visual or "",maxsplit=1)[0]
    return [x.strip(" ，,。；;") for x in re.split(r"→|[①②③④⑤]|[；;]|[。]\s*(?=随后|接着|然后|后段|后半|第二|切到)|，?(?:随后|接着|然后|再切至?|切回)|\b(?:then cut to|cut back to)\b",visual,flags=re.I) if x.strip(" ，,。；;")]

def classify(text, *, copy="", card=False, account="revlmp"):
    """The requested visual determines what gets produced. Narration is never a selector."""
    t=asserted(text); c=asserted(copy)
    tagged=card or bool(TITLE.search(t)) or hit(r"参数表|规格表|成绩单|价格吊牌|价格标签|(?:图解|图示|标示|解说|展示|特写).{0,15}(?:总排量|整备质量|驱动布局|座椅材质|座位数|车高档位|挂牌价)|(?:总排量|整备质量|驱动布局|座椅材质|座位数|车高档位|挂牌价).{0,9}(?:图|特写|展示|造型)|缸体.{0,10}排量|动力传递布局|\b(?:spec sheet|specification graphic|rating graphic)\b",t)
    ctx=t+" "+c if tagged else t
    if account=="torqlyncars":
        for cat,pattern in (
            ("engine_long_block",r"(?:长机|long[ -]block).{0,12}(?:实物|展示|参考|静态|裸机)|(?:展示|切至).{0,12}(?:长机|long[ -]block)"),
            ("clutch_disc",r"离合器盘|摩擦片|clutch (?:disc|disk)"),
            ("traction_slip",r"演示打滑|打滑示意|clutch slip illustration"),
            ("vehicle_rear",r"后侧.{0,4}(?:45|四十五)|rear three.quarter"),
            ("mileage",r"里程.{0,6}(?:上卡|标签|数字牌|信息牌)|mileage (?:card|badge)"),
            ("exhaust_downpipe",r"^(?:排气前段|downpipe).{0,8}(?:特写|独立|实物)?$"),
            ("fuel_injection",r"^(?:独立)?(?:油泵|喷油嘴|燃油泵|fuel injector|fuel pump).{0,10}(?:特写|近景|实物)?$"),
            ("intercooler_loop",r"中冷器|冷却(?:管路|回路|循环)|intercooler|charge cooler"),
            ("fuel_grade",r"油枪|油品图标|燃油标[签识]|燃料标[签识]|E85.{0,7}(?:图标|图解|燃油|汽油)|fuel (?:nozzle|grade|icon)"),
            ("panoramic_roof",r"全景天窗|panoramic (?:sun)?roof"),
            ("supercharged_engine",r"(?:机械增压|supercharg(?:ed|er)).{0,12}(?:总成|发动机|引擎|engine)|(?:引擎|发动机).{0,10}机械增压"),
            ("turbo_engine",r"(?:涡轮|turbocharg(?:ed|er)).{0,12}(?:总成|发动机|引擎|engine)|(?:发动机|引擎)总成.{0,12}涡轮"),
            ("engine_parts_group",r"发动机内部部件|引擎零件|零件(?:组|平铺|并排)|(?:连杆|活塞).{0,12}(?:曲轴|凸轮轴)"),
            ("vehicle_hero",r"前侧.{0,4}(?:45|四十五)|(?:45|四十五).{0,4}前侧|front three.quarter|front.{0,3}45"),
            ("vehicle_top",r"(?:整车|车身|车辆|主车).{0,12}(?:俯视|顶视)|俯视.{0,6}(?:整车|车身)|overhead (?:car|vehicle)"),
            ("vehicle_front",r"车头正面|整车正面|车身正面|front.on (?:car|vehicle)"),
        ):
            if hit(pattern,t):return cat
    if tagged:
        wheel=hit(r"\bwhp\b|\d\s*\+?\s*whp\b|轮上(?:测得|输出|实测)?(?:功率|马力)|wheel horsepower|at the wheels",ctx)
        factory=hit(r"原厂(?:额定|标称|功率|马力|输出|数据)|(?:原厂|厂方)\s*[:：]?\s*\d+[+]?[ ]*(?:hp|ps|匹)|出厂(?:额定|马力)|厂标|factory[ -]+(?:rated|rating|output|horsepower|power)|\bstock(?:\s*[:：-]\s*|\s+(?=power|horsepower|output|\d))|manufacturer[- ]rated",ctx)
        # "stock turbos / 400 WHP" specifies a wheel measurement. A comparison
        # that requests both measurements is intentionally not assigned a single card.
        if wheel and not hit(r"原厂(?:额定)?(?:马力|功率)|factory rating|\d\s*(?:hp|bhp)\b",ctx):return "power_wheel"
        if factory and not wheel and hit(HP,ctx):return "power_factory"
        if not hit(r"新车|指导价|落地价|预算|改装(?:花费|价格|成本)|零件价|msrp|parts? cost|budget|new[- ]car price",ctx) and hit(r"二手|挂牌|基车.{0,6}(?:价|成本)|起步车价|要价|asking price|example listing|used[- ](?:car|vehicle)|base car (?:ad|price)|classified listing",ctx):return "price_used"
        if hit(r"排量|displacement",ctx):return "engine_displacement"
        if hit(r"缸数|缸型|气缸排列|引擎配置|发动机(?:规格|配置|构型)|engine (?:configuration|config)|(?:v[- ]?[468]|inline[- ]?(?:four|six|[346])|直列[四六]|v[四六八]).{0,20}(?:twin|turbo|双涡轮)|(?:twin.turbo|双涡轮).{0,20}(?:v[468]|v[四六八])",ctx):return "engine_config"
        if hit(r"驱动(?:形式|布局|方式)|传动布局|前驱|后驱|四驱|\b(?:awd|fwd|rwd|4wd|drivetrain layout)\b",ctx):return "drivetrain_layout"
        if hit(r"车高|离地间隙|悬架高度|ride height|ground clearance",ctx) and hit(r"档|挡|级|几种|多种|可调|levels?|settings?|positions?|adjustable",ctx):return "ride_height_levels"
        if hit(r"座椅(?:面料|材质|材料)|真皮座椅|seat (?:material|upholstery)|leather seats",ctx):return "seat_material"
        if hit(r"整备质量|车重|整车重量|curb weight|kerb weight|vehicle weight",ctx):return "vehicle_weight"
        if hit(r"座位数|座椅数|座位布局|几座|[2-9二三四五六七八九]座(?:车|布局|标签|徽章)?|\b(?:seat count|seating capacity|[2-9][ -]seat(?:er|s)?)\b",ctx):return "seat_count"
        if hit(HP,ctx):return None
    if hit(r"车标|厂徽|商标|\b(?:emblem|marque logo|brand logo)\b",t) and not hit(r"侧视|正侧|side profile",t):return None
    for category,pattern in (
        ("factory_scene",r"(?:整车厂|工厂|厂房|厂区|厂门|装配厂|assembly plant|factory (?:building|exterior|entrance|scene))"),
        ("utility_scene",r"日常(?:买菜|通勤|用车|采购|购物)|超市(?:门口|门前|场景)|购物车|装载(?:场景|行李|货物)|装货|载物|装卸|cargo (?:loading|scene)|load(?:ing)? (?:the )?(?:cargo|trunk)|grocery|shopping cart|后备[箱厢].{0,12}(?:装|行李)"),
        ("engine_bay",r"发动机舱|引擎(?:室|舱)|机舱|打开.{0,4}(?:机盖|引擎盖)|engine bay|under[- ]hood"),
        ("chassis_overview",r"底盘(?:能力|功能|全貌|全景|结构|俯视|仰视|布局|总览|透视)|整[个车]底盘|底盘全图|chassis (?:capabilit(?:ies|y)|overview)"),
        ("transfer_case",r"分动(?:箱|器)|\btransfer[- ]case\b"),
        ("turbo_part",r"涡轮(?:增压器|本体|部件|特写|实物)|增压涡轮|^turbo$|\bturbocharger\b|\bturbo(?:charger)? (?:unit|assembly|component|detail)\b"),
        ("manual_gearbox",r"手(?:动|排)(?:挡|档)?(?:变速箱|齿轮箱)|手动箱|手动(?:挡|档)(?:挡把|档把|换挡|挡位|档位)|manual (?:gearbox|transmission|shifter)|[0-9][ -]speed manual"),
        ("vehicle_side",r"(?:整车|主车|车身|车辆|汽车).{0,12}(?:侧面|正侧|侧视)|(?:正侧面|严格侧视|整车侧视)|(?:full )?side[- ](?:profile|view)|profile (?:of the )?(?:car|vehicle)"),
    ):
        if hit(pattern,t):return category
    return None

def cue_request(scene, number, desc, kind, count, account="revlmp"):
    """Map the specific shot, keeping the next storyboard clause out of the current shot."""
    visual=scene.get("visual","")
    parts=phases(visual)
    scope=parts[min(number-1,len(parts)-1)] if parts else ""
    iscard=kind in ("card","card-full")
    if iscard:
        # Prefer the clause containing this cue's exact currently requested metric.
        terms=re.findall(r"(?:[\d,.]+)\+?\s*(?:whp|hp|ps|kg|lb)\b",norm(desc),re.I)
        if terms:
            matching=[p for p in parts if all(re.sub(r"\s+","",v) in re.sub(r"\s+","",norm(p)) for v in terms)]
            if len(matching)==1:scope=matching[0]
    elif desc not in (scene.get("titles") or []) and desc != visual and count>1:
        # Explicit generated component / hero beats have their own subject.
        scope=desc
    copy=str(desc) if iscard else ""
    if not copy and TITLE.search(asserted(scope)):
        quotes=re.findall(r'[「“"]([^」”"\n]{1,100})[」”"]',scope)
        titles=scene.get("titles") or []
        if isinstance(titles,str):titles=[titles]
        copy="\n".join(quotes) if quotes else (str(desc) if desc in titles else
             "\n".join(t for t in titles if norm(t) in norm(scope)))
        if not copy:
            copy=" ".join(re.findall(r"(?:US\s*)?\$\s*[\d,]+(?:\.\d+)?|\b\d[\d,.]*\+?\s*(?:whp|bhp|hp|ps|kg|lbs?|L)\b",scope,re.I))
    category=classify(scope,copy=copy,card=iscard,account=account)
    # Prefer neutral treatment for unresolved spec/price cards. Never invent missing copy.
    needs_card=iscard or bool(copy and (category in GRAPHICS or TITLE.search(asserted(scope)) and
                       hit(r"马力|horsepower|\b(?:hp|whp|msrp|price)\b|价签|价格|挂牌",asserted(scope)+" "+norm(copy))))
    return dict(category=category,card=bool(needs_card),copy=copy,scope=scope)

def digest(path):
    h=hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda:stream.read(1<<19),b""):h.update(block)
    return h.hexdigest()

def _json_key(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode("utf-8")).hexdigest()

def _atomic(path, writer):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,suffix=path.suffix,delete=False) as file:
        tmp=Path(file.name)
    try:
        writer(tmp);os.replace(tmp,path)
    finally:tmp.unlink(missing_ok=True)

class BlueReferences:
    def __init__(self,project,entries):
        self.project=Path(project)
        self.account=entries[0].get("account","revlmp") if entries else "revlmp"
        self.entries=[x for x in entries if x.get("kind")=="image" and x.get("category_id") in ALLOWED and Path(x["path"]).is_file()]
        self.key=_json_key([VERSION,self.project.name,sorted((x["category_id"],x["id"],x["sha256"]) for x in self.entries)])

    def choose(self,category):
        eligible=[x for x in self.entries if x["category_id"]==category]
        if not eligible:return None
        return max(eligible,key=lambda x:_json_key([self.project.name, category, x["id"]]))

    def usage(self,slot):
        record=self.project/"style-reference-usage"/(_json_key(slot)[:24]+".json")
        return json.loads(record.read_text(encoding="utf-8")) if record.is_file() else {}

    def generate(self,cache,category,brief,flags,generator,*,slot,identity=None,card=False,copy="",full_frame=False,sample=False):
        entry=self.choose(category)
        if not entry and not card:raise ValueError("此项目没有该类别可用的静态风格参考")
        base=(("为红帽账号" if self.account=="torqlyncars" else "为蓝帽账号")+"本期制作一张全新的独立画面。"+
              ("将参考图仅用于同语义素材的构图、质感、笔画、配色与信息层级。"
               "旧图的车型、商标、马力、价格、零件、配置、测试条件、数字与文案均不是本期事实，不得照搬或补写。" if entry else
               "此类参数没有匹配的准确信息口径或同义参考，使用简洁、清晰、无账号专属装饰的参数牌布局。"))
        if entry and entry.get("guidance"):base+=" 该类参考的使用规则："+entry["guidance"]
        ref=Path(entry["path"]) if entry else None
        width=height=0;ratio=None;clear=False
        if ref:
            with Image.open(ref) as source:
                width,height=source.size
                alpha=source.convert("RGBA").getchannel("A")
                alpha.thumbnail((128,128))
                clear=sum(alpha.histogram()[:40])/(alpha.width*alpha.height)>.018
            x,y=min(RATIOS,key=lambda xy:abs(math.log((xy[0]/xy[1])/(width/height))))
            ratio="9:16" if full_frame else f"{x}:{y}"
            flags=[f for f in flags if not f.startswith("--ratio=")]+["--ratio="+ratio]
            base+=f" 参考原图比例为 {width}:{height}；保持其横竖方向、主体原始宽高和信息布局，留出安全边距，禁止拉伸或将竖幅挤成横条。"
        if sample:
            if clear:
                base+=" 保留图框或主体内部的场景、道具与本期指定元素。仅在参考原图透明外缘的位置使用均匀纯洋红 #ff00ff 供抠像，禁止把图框内部或真实背景染成洋红。"
            else:
                base+=" 保留参考原有背景的呈现方式与画幅，画面完整，不添加纯色抠像幕。"
        identity_hash=None
        # A provider accepts a single input image. Pair only vehicle-dependent subjects;
        # the request defines the two roles, and the result is a single original picture.
        if identity and ref and category in VEHICLE_DEPENDENT:
            identity_hash=digest(identity)
            pair=Path(cache)/".blue-reference-pairs"/(_json_key([VERSION,entry["sha256"],identity_hash])+".jpg")
            if not pair.is_file():
                def make(path):
                    sheet=Image.new("RGB",(1568,768),"#bababa")
                    for offset,source in [(8,ref),(792,identity)]:
                        with Image.open(source) as raw:
                            im=ImageOps.exif_transpose(raw).convert("RGBA");im.thumbnail((768,752),Image.Resampling.LANCZOS)
                            sheet.paste(im,(offset+(768-im.width)//2,(768-im.height)//2),im)
                    sheet.save(path,"JPEG",quality=93,subsampling=0)
                _atomic(pair,make)
            ref=pair
            base+=" 输入左图仅为风格，右图才是本期车型身份。严格使用右图的车身、车漆、轮毂与当前指定车型；成图禁止左右拼接。"
        if card:
            if not copy.strip():raise ValueError("本期参数牌缺少可用于牌面的文字")
            base+=" 本期只绘制下面明确列出的牌面文字，保留拼写、符号、单位与大小写。不沿用旧图的小字、条件、数字或品牌，不加装饰性伪文字。"
        prompt=base+"\n本镜任务：\n"+brief+("\n本期牌面逐行原文：\n"+copy if card else "")
        output=Path(generator(cache,"image2image" if ref else "text2image",prompt,flags,ref))
        receipt=dict(slot=slot,category_id=category,reference_id=entry["id"] if entry else None,
                     reference_name=entry.get("name") if entry else None,
                     reference_sha256=entry["sha256"] if entry else None,
                     transmitted_sha256=digest(ref) if ref else None,identity_sha256=identity_hash,
                     reference_size=[width,height] if ref else None,requested_ratio=ratio,
                     trim_chroma=bool(sample and clear),
                     operation="image2image" if ref else "text2image",output_sha256=digest(output),
                     method="semantic_reference" if entry else "neutral_parameter_card")
        path=self.project/"style-reference-usage"/(_json_key(slot)[:24]+".json")
        _atomic(path,lambda tmp:tmp.write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding="utf-8"))
        return output,receipt

def for_project(project):
    if not project:return None
    from style_library import snapshot_entries
    rows=snapshot_entries(Path(project))
    return BlueReferences(project,rows) if rows else None

def opening_request(project,scene,*,account):
    if account not in ("revlmp","torqlyncars"):return None,None
    refs=for_project(project)
    if not refs or refs.account!=account:return None,None
    from visual_provider import visual_cues
    cues=visual_cues(scene)
    _,desc,kind=cues[0]
    req=cue_request(scene,1,desc,kind,len(cues),account=account)
    if not req["card"] and not refs.choose(req["category"]):return refs,None
    req["full"]=kind in ("card-full","full")
    return refs,req

def card_artifact(raw,dest,chroma,cutout,*,full=False,background=None):
    cutout(raw,dest,chroma)
    if not full:return
    with Image.open(dest) as im:
        plaque=im.convert("RGBA");plaque=plaque.crop(plaque.getchannel("A").getbbox())
    with Image.open(background or Path(__file__).parent/"assets/template/warm_gray.png") as bg:
        canvas=ImageOps.fit(bg.convert("RGBA"),(1080,1920))
    plaque.thumbnail((860,565),Image.Resampling.LANCZOS)
    canvas.alpha_composite(plaque,((1080-plaque.width)//2,510-plaque.height//2))
    canvas.convert("RGB").save(dest)

def card_brief(screen):
    return "制作适合手机阅读的独立参数素材，保持参考原有轮廓、材质、图框内部场景和信息层级。主体完整，图形外部使用均匀纯 "+screen+" 抠像背景，边缘不裁切，无水印。"

def finish_sample(source,destination,receipt):
    """Respect the reference's canvas type; isolate only originally transparent artwork."""
    destination=Path(destination)
    with Image.open(source) as raw:
        im=ImageOps.exif_transpose(raw).convert("RGBA")
    if receipt.get("trim_chroma"):
        from PIL import ImageDraw, ImageFilter
        import numpy as np
        alpha=im.getchannel("A")
        if alpha.getextrema()[0]<10:
            receipt["trim_applied"]="native_alpha"
        else:
            # Only remove keyed pixels connected to the outside. A car's interior
            # magenta decal or a magenta letter within a framed graphic must survive.
            rgb=np.asarray(im,dtype=np.int16)
            excess=np.minimum(rgb[:,:,0],rgb[:,:,2])-rgb[:,:,1]
            possible=excess>26
            fill=Image.fromarray(np.pad(possible.astype(np.uint8),1,constant_values=1)).copy()
            ImageDraw.floodfill(fill,(0,0),2)
            outside=np.asarray(fill)[1:-1,1:-1]==2
            if outside.mean()>.005 and outside.mean()<.997:
                edge=np.asarray(Image.fromarray(outside.astype(np.uint8)*255).filter(ImageFilter.MaxFilter(3)))>0
                alpha=Image.fromarray(np.uint8(np.where(outside,0,np.where(edge,np.clip(1-np.maximum(excess,0)/50,0,1)*255,255))))
                im.putalpha(alpha);receipt["trim_applied"]="outer_chroma"
            else:
                receipt["trim_applied"]="kept_source_background"
        box=alpha.getbbox()
        if box and receipt["trim_applied"]!="kept_source_background":im=im.crop(box)
    im.save(destination,format="PNG")
    return destination

def generate_sample(project, category_id, brief, cache, *, generator=None, slot="library-sample"):
    if category_id not in ALLOWED:raise ValueError("仅可选择一类已归类的静态素材")
    refs=for_project(project)
    if refs is None or not refs.choose(category_id):raise ValueError("当前项目没有此类可用参考图")
    if not brief.strip():raise ValueError("请填写本期新素材的内容")
    if generator is None:
        from visual_provider import cached_generation as generator
    cache=Path(cache);cache.mkdir(parents=True,exist_ok=True)
    flags=["--model_version="+os.environ.get("DREAMINA_IMAGE_MODEL","4.5"),"--resolution_type=2k","--ratio=3:2","--generate_num=1"]
    spec="制作与此参考相同语义、全新且独立完整的一幅素材。"
    return refs.generate(cache,category_id,(spec if category_id in CARDS else spec+"\n"+brief),flags,generator,
                         slot=slot,card=category_id in CARDS,copy=brief,sample=True)
