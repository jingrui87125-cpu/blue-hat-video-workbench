"""Generate source-conditioned automotive assets with the configured media provider."""
from concurrent.futures import ThreadPoolExecutor
from file_lock import file_lock
from toookens_media import generate as toookens_generate, provider as asset_provider
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

import numpy as np
from PIL import Image, ImageFilter
from shotcut import media_tool
from frame_guides import GUIDES_VERSION
from mobile_stage import inferred_flow, inferred_callouts
from brand_layout import DEFAULT_VIEW, VIEW_FILES, badge_cue, explicit_view, first_setup, known_emblem
from parts_layout import requested_groups, author_parts, part_route
from parameter_badges import card_beats, style_card, STYLE as BADGE_STYLE
import product_turntable

CANVAS = (920, 420)
VERSION = 2
DEFAULT_VIDEO_MODEL = "seedance2.0fast_vip"


def atomic_json(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".json", delete=False, mode="w", encoding="utf-8") as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2)
    os.replace(stream.name,path)


def signature(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def file_hash(path):
    with Path(path).open("rb") as stream:
        sha=hashlib.sha256()
        for block in iter(lambda:stream.read(1024*1024),b""):
            sha.update(block)
    return sha.hexdigest()


def cli():
    configured=os.environ.get("DREAMINA")
    if configured:
        return str(Path(configured).expanduser())
    binary="dreamina.exe" if os.name=='nt' else "dreamina"
    found=shutil.which(binary)
    if found:
        return found
    local=Path.home()/".local"/"bin"/binary
    if local.is_file():
        return str(local)
    raise FileNotFoundError(f'找不到 {binary}。请安装即梦 CLI，将它加入 PATH，或设置 DREAMINA 为可执行文件完整路径。')


def cli_json(args, timeout=120):
    proc=subprocess.run([cli(),*map(str,args)],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                        timeout=timeout,encoding="utf-8",errors="replace")
    data=None
    for match in re.finditer(r"\{",proc.stdout):
        try:
            parsed=json.JSONDecoder().raw_decode(proc.stdout[match.start():])[0]
        except json.JSONDecodeError:
            continue
        if isinstance(parsed,dict):
            data=parsed
            break
    if proc.returncode or data is None:
        raise RuntimeError("即梦 "+str(args[0])+"："+proc.stdout[-1700:])
    return data


def cached_generation(cache, op, prompt, flags, reference=None):
    if op in ('image2video','multimodal2video'):
        base=Path(cache)
        if base.name=='.asset-generation':
            base=base.parent/'.dreamina'
        elif base.name!='.dreamina':
            base=base/'.dreamina'
        return dreamina_generation(base,op,prompt,flags,reference)
    if asset_provider() == "toookens":
        return toookens_generate(cache, op, prompt, flags, reference)
    return dreamina_generation(cache, op, prompt, flags, reference)


def dreamina_generation(cache, op, prompt, flags, reference=None):
    """One ledger + lock per job. Successful IDs survive process/network interruptions."""
    base=[op, "--prompt="+prompt,*flags]
    if op=='multimodal2video':
        if not isinstance(reference,(list,tuple)) or len(reference)!=2:
            raise ValueError('人物全能参考需要按顺序提交身份图和表情图。')
        ref_hash=[file_hash(p) for p in reference]
    else:
        ref_hash=file_hash(reference) if reference else None
    job_key=signature([VERSION,base,ref_hash])[:24]
    job=cache/job_key
    job.mkdir(parents=True,exist_ok=True)
    if op=='multimodal2video':
        base.extend('--image='+str(Path(p).resolve()) for p in reference)
    elif reference:
        key="--images=" if op=="image2image" else "--image="
        base.append(key+str(Path(reference).resolve()))
    ledger=job/"job.json"
    with file_lock(job/".lock"):
        info=json.loads(ledger.read_text(encoding='utf-8-sig')) if ledger.exists() else {}
        if info.get("file") and (job/info["file"]).is_file():
            return job/info["file"]
        if op=='multimodal2video' and info.get("state")=="failed":
            raise RuntimeError(f"人物动作任务 {info.get('submit_id')} 已失败，详见 {ledger}。")
        sid=info.get("submit_id")
        if not sid:
            # A timed-out submission can already be billable. Query history before submitting again.
            if info.get("state")=="submitting":
                if op=='multimodal2video':
                    raise RuntimeError(f'双图人物任务已提交但未确认任务号，请从即梦历史将 submit_id 填入 {ledger} 后续跑。')
                history=cli_json(["list_task","--limit=100"])
                def records(tree):
                    if isinstance(tree,list):
                        for x in tree:yield from records(x)
                    elif isinstance(tree,dict):
                        if tree.get("submit_id"):yield tree
                        for x in tree.values():yield from records(x)
                hits=[item for item in records(history) if prompt in json.dumps(item,ensure_ascii=False)]
                if len(hits)==1:
                    sid=hits[0]["submit_id"]
                else:
                    raise RuntimeError(f"即梦提交结果不确定，避免重复扣费。检查 list_task，把实际 submit_id 填入 {ledger} 后重跑。")
            else:
                info={"state":"submitting","provider":"即梦 CLI","operation":op,"prompt":prompt,"options":flags,
                      "model":next((f.split("=",1)[1] for f in flags if f.startswith("--model_version=")),None),
                      "cost_source":"以即梦账号积分明细为准","settled_credits":None}
                if op=='multimodal2video':
                    info['reference_sha256']=ref_hash
                atomic_json(ledger,info)
                try:
                    result=cli_json(base+["--poll=0"],timeout=360)
                except RuntimeError as exc:
                    # These responses reject before a task gets queued.
                    if re.search(r"未检测到有效登录态|请先登录|not logged in|insufficient.credit|额度不足|积分不足|模型不可用|登录已过期|authentication required",str(exc),re.I):
                        info.update(state="rejected",error=str(exc));atomic_json(ledger,info)
                    raise
                sid=result.get("submit_id")
                if not sid:
                    info["state"]="submitting" if op=="multimodal2video" else "rejected"
                    atomic_json(ledger,info)
                    raise RuntimeError(f"即梦未返回任务号，请按 {ledger} 核对任务状态。")
            info.update(state="pending",submit_id=sid);atomic_json(ledger,info)
        last_query_error=None
        limit=int(os.environ.get("DREAMINA_WAIT_SECONDS","7200"))
        deadline=time.monotonic()+limit
        while time.monotonic()<deadline:
            try:
                reply=cli_json(["query_result","--submit_id="+sid,"--download_dir="+str(job.resolve())],timeout=180)
                last_query_error=None
            except (RuntimeError,subprocess.TimeoutExpired) as exc:
                last_query_error=exc
                time.sleep(12)
                continue
            status=str(reply.get("gen_status","")).lower()
            if status in {"failure","failed","error","rejected","canceled","cancelled"}:
                info.update(state="failed",error=str(reply.get("fail_msg") or reply.get("message") or status))
                charged=reply.get("credit_count")
                if isinstance(charged,(int,float)) and not isinstance(charged,bool) and charged>=0:
                    info.update(settled_credits=charged,cost_source="即梦 query_result.credit_count")
                atomic_json(ledger,info)
                if op!='multimodal2video' and re.search(r"内部错误|繁忙|服务器|超时|internal|busy|capacity|timeout|temporar",info["error"],re.I) and not info.get("retried"):
                    # Only a confirmed failed generation can be submitted again automatically.
                    info.update(state="submitting",retried=True,prior_submit_id=sid)
                    info.pop("submit_id",None);atomic_json(ledger,info)
                    retry=cli_json(base+["--poll=0"],timeout=360)
                    sid=retry.get("submit_id")
                    if sid:
                        info.update(state="pending",submit_id=sid);atomic_json(ledger,info)
                        continue
                raise RuntimeError(f"即梦 {sid} 失败：{info['error']}。任务与提示词见 {ledger}")
            if status in {"success","succeeded","completed","done"}:
                credits=reply.get("credit_count")
                if isinstance(credits,(int,float)) and not isinstance(credits,bool) and credits>=0:
                    info.update(settled_credits=credits,cost_source="即梦 query_result.credit_count")
                ext={".mp4",".mov",".mkv"} if op.endswith("video") else {".png",".jpg",".jpeg",".webp"}
                result=reply.get("result_json",{})
                if isinstance(result,str):
                    result=json.loads(result)
                files=[Path(x["path"]) for x in (result.get("videos") or result.get("images") or [])
                       if isinstance(x,dict) and x.get("path")]
                for candidate in [*files,*sorted(job.iterdir())]:
                    if not candidate.is_absolute():
                        candidate=job/candidate.name
                    if candidate.suffix.lower() in ext and candidate.is_file() and candidate.stat().st_size>1000:
                        if candidate.parent.resolve()!=job.resolve():
                            local=job/("result"+candidate.suffix);shutil.copy2(candidate,local);candidate=local
                        info.update(file=candidate.name,state="success");atomic_json(ledger,info)
                        return candidate
                raise RuntimeError("即梦任务成功但未找到下载文件："+str(ledger))
            time.sleep(12)
        raise TimeoutError(f"即梦任务 {sid} 仍在队列；重新运行会继续此任务。"+(f" 最近查询：{last_query_error}" if last_query_error else ""))


def stage_image(source,dest,chroma,canvas=CANVAS):
    """Remove the synthetic chroma screen and fit the actual subject inside the safe stage."""
    raw=Image.open(source).convert("RGBA")
    raw.thumbnail((2400,1600),Image.Resampling.LANCZOS)
    rgba=np.asarray(raw,dtype=np.float32)
    r,g,b=np.moveaxis(rgba[:,:,:3],2,0)
    edge=np.concatenate([rgba[:8,:,:3].reshape(-1,3),rgba[-8:,:,:3].reshape(-1,3),
                         rgba[:,:8,:3].reshape(-1,3),rgba[:,-8:,:3].reshape(-1,3)])
    if np.mean(rgba[:,:,3]<20)>.04:
        mask=rgba[:,:,3]/255
    else:
        key=(np.minimum(r,b)-g if chroma=="magenta" else g-np.maximum(r,b))
        edge_key=(np.minimum(edge[:,0],edge[:,2])-edge[:,1] if chroma=="magenta" else
                  edge[:,1]-np.maximum(edge[:,0],edge[:,2]))
        if (edge_key>60).mean()<.62:
            # Use the observed perimeter when a model substitutes a different chroma
            # screen. Circular hue distance follows shaded paint on the backdrop.
            # Retain disconnected colours in the subject, e.g. red rear lamps.
            hsv=np.asarray(raw.convert("RGB").convert("HSV"),dtype=np.float32)
            h,sat=hsv[:,:,0],hsv[:,:,1]
            edge_h=np.concatenate([h[:8].ravel(),h[-8:].ravel(),h[:,:8].ravel(),h[:,-8:].ravel()])
            edge_sat=np.concatenate([sat[:8].ravel(),sat[-8:].ravel(),sat[:,:8].ravel(),sat[:,-8:].ravel()])
            saturated=edge_sat>95
            if saturated.mean()>.73:
                directions=np.exp(2j*np.pi*edge_h[saturated]/256).mean()
            else:
                directions=0
            if abs(directions)>.94:
                hue=np.angle(directions)*256/(2*np.pi)
                delta=np.abs((h-hue+128)%256-128)
                eligible=(delta<18)&(sat>46)
            else:
                # A pale cyc is keyed from the outside to protect white body panels.
                target=np.median(edge,axis=0)
                spread=np.linalg.norm(edge-target,axis=1)
                if np.quantile(spread,.75)>58:
                    raise ValueError("图片背景不一致，无法无损抠出主体："+str(source))
                dist=np.linalg.norm(rgba[:,:,:3]-target,axis=2)
                eligible=dist<max(20,float(np.quantile(spread,.88))+8)
            from PIL import ImageDraw
            flood=Image.fromarray(np.pad(eligible.astype(np.uint8),1,constant_values=1)).copy()
            ImageDraw.floodfill(flood,(0,0),2)
            outside=np.asarray(flood)[1:-1,1:-1]==2
            mask=np.asarray(Image.fromarray(np.where(outside,0,255).astype("uint8")).filter(ImageFilter.GaussianBlur(.6)),dtype="float32")/255
        else:
            mask=np.clip((65-key)/42,0,1)
            select=(key>6)&(mask>.005)
            if chroma=="magenta":
                rgba[:,:,0][select]=np.minimum(r[select],g[select]+4)
                rgba[:,:,2][select]=np.minimum(b[select],g[select]+4)
            else:
                rgba[:,:,1][select]=np.minimum(g[select],np.maximum(r[select],b[select])+4)
    subject=float((mask>.55).mean())
    if subject<.025 or subject>.88:
        raise ValueError(f"抠图的主体面积异常 ({subject:.2%}): {source}")
    rgba[:,:,3]=np.rint(mask*255)
    im=Image.fromarray(rgba.astype("uint8"),"RGBA")
    box=im.getchannel("A").point(lambda x:255 if x>24 else 0).getbbox()
    cut=im.crop(box)
    ratio=min((canvas[0]-8)/cut.width,(canvas[1]-6)/cut.height)
    cut=cut.convert("RGBa").resize((max(1,round(cut.width*ratio)),max(1,round(cut.height*ratio))),Image.Resampling.LANCZOS).convert("RGBA")
    out=Image.new("RGBA",canvas)
    out.alpha_composite(cut,((canvas[0]-cut.width)//2,(canvas[1]-cut.height)//2))
    out.save(dest,compress_level=5)


def tokens(text):
    return re.findall(r"[\w]+(?:[-’'][\w]+)*",text,flags=re.UNICODE)


def evidence(script):
    notes=script.get("notes",[])
    if isinstance(notes,str): notes=[notes]
    specific=[n for n in notes if re.search(r"车型|车漆|外观|锁定|配色|年款|限量|colour|color|paint|trim|model",n,re.I)]
    source=" ".join(x.get("narration","") for x in script["scenes"][:3])
    return "\n".join([script["title"],*specific,source[:610]])


# The storyboard identifies the object. A title alone never forces another
# camera angle of the same complete vehicle.
PROFILE_WORDS = re.compile(r"主车|整车|车辆|车子|整辆汽车|\b(?:car|vehicle|sedan|SUV)\b|完整.{0,12}(?:原厂|外观|车辆|轿车)|车身侧面|车型身份|车身原貌|原厂车身|stock bodywork|whole car|side profile|full vehicle|hero car", re.I)
DETAILS = (
    ("rwd", r"\bRWD\b|后轮驱动|后驱|rear[- ]wheel drive"),
    ("transmission", r"变速[箱器]|[六八]速|\b(?:[68][ -]?(?:speed|at)|gearbox|transmission)\b"),
    ("engine", r"发动机|引擎|(?<![a-z0-9])V[- ]?[68](?![a-z0-9])|\bengine\b"),
    ("wheel", r"轮毂|\bwheels?\b"),
    ("badge_detail", r"尾标|轮毂标|(?:F SPORT|原厂|原版)车标|徽标特写|original badges?|badge close.?up"),
    ("tire", r"胎面|轮胎|接地近景|tyres?|tires?|traction"),
    ("exhaust", r"排气口|尾管|stock.look exhaust"),
    ("chassis", r"底盘|chassis"),
    ("cutaway", r"(?:车身|底盘|动力系统)透视|透视(?:动力|底盘|引擎|发动机|传动|机械|结构)|剖面|cutaway|x.ray"),
)
def semantic_subject(description, scene, number, *, opening=False, default_view=DEFAULT_VIEW):
    visual = scene.get('visual','').split('人物')[0]
    head = first_setup(scene)
    specific = explicit_view(description)
    is_first = number == 1
    setup = explicit_view(head) if is_first else None
    view = specific or setup or default_view
    if opening and is_first and setup in ('detail','full'):
        return ('detail' if setup=='detail' else 'live'),setup
    if opening and is_first and PROFILE_WORDS.search(head) and view in VIEW_FILES:
        return 'hero',view
    if specific in ('detail','full') or re.search(r'特写|近景|局部|close[- ]?up',description,re.I):
        return ('live','full') if specific=='full' else ('detail','detail')
    for role, pattern in DETAILS:
        if re.search(pattern, description, re.I):
            return role, 'detail'
    if (PROFILE_WORDS.search(description) or badge_cue(scene,description,number)
            or (view in VIEW_FILES and (specific or setup))):
        if view in ('detail','full'):
            return ('detail' if view=='detail' else 'live'),view
        return 'hero',view
    if number == 1 and re.search(r'推向底盘|移向底盘|切到底盘',head):
        return 'chassis','detail'
    if (PROFILE_WORDS.search(head) or re.search(r'身份|车型介绍',head)) and (
        number == 1 or re.search(r'\b(?:whp|hp|stock|build)\b',description,re.I)
        or not re.search(r'部件|特写|近景|示意|剖面|透视|标签卡|价[格钱]|参数图|底盘|引擎|进气|排气|变速|轮胎|轮毂',visual)
    ):
        return ('hero',view) if view in VIEW_FILES else ('detail',view)
    return 'illustration','stage'


OTHER_CAR = re.compile(r'对比车|对手车|参照车|参考车|竞品(?:车|车型)|另一(?:台|辆|款)车?|另(?:一)?车|competitor|rival|other (?:car|vehicle)',re.I)
COMPARE = re.compile(r'对比|对照|相较|同价|对决|两(?:辆|台|款)车|\b(?:vs\.?|versus|compared?|comparison)\b',re.I)
MAKES = {
    'lexus':'Lexus|雷克萨斯|凌志', 'bmw':'BMW|宝马', 'toyota':'Toyota|丰田',
    'subaru':'Subaru|斯巴鲁', 'porsche':'Porsche|保时捷', 'honda':'Honda|本田',
    'acura':'Acura|讴歌', 'mazda':'Mazda|马自达', 'nissan':'Nissan|日产',
    'infiniti':'Infiniti|英菲尼迪', 'ford':'Ford|福特', 'chevrolet':'Chevrolet|Chevy|雪佛兰',
    'dodge':'Dodge|道奇', 'audi':'Audi|奥迪', 'mercedes':'Mercedes|Benz|奔驰',
    'volvo':'Volvo|沃尔沃', 'volkswagen':'Volkswagen|大众', 'hyundai':'Hyundai|现代',
    'kia':'Kia|起亚', 'tesla':'Tesla|特斯拉', 'ferrari':'Ferrari|法拉利', 'jeep':'Jeep|吉普',
}
MODEL_CODE = re.compile(r'(?<![A-Za-z0-9])(?:[a-z]{1,4}[- ]?\d{1,4}[a-z]?|\d{2,3}[a-z]{1,2})(?![A-Za-z0-9])',re.I)

def named_cars(text):
    makes={key for key,expr in MAKES.items() if re.search(expr,text,re.I)}
    codes={re.sub(r'[- ]','',x.group()).upper() for x in MODEL_CODE.finditer(text)}
    return makes,codes

def other_vehicle(description,scene,title):
    """Keep a competitor's shell/paint separate from the episode's reference photo."""
    if re.search(r'回(?:到)?主车|return to (?:the )?(?:hero|main) (?:car|vehicle)',description,re.I):
        return False
    if OTHER_CAR.search(description):
        return True
    primary=re.split(r'对比|对决|对照|\b(?:vs|versus)\b',title,1,flags=re.I)[0]
    origin,models=named_cars(primary)
    makes,codes=named_cars(description)
    if origin and makes-origin:
        return True
    visual=scene.get('visual','').split('人物')[0]
    head=re.split(r'[。；;→]',visual,1)[0]
    if not re.search(r'→|；|;',visual) and not PROFILE_WORDS.search(description):
        if OTHER_CAR.search(head) and not re.search(r'主车|main car|hero car',head,re.I):
            return True
    return bool(codes-models and models and (
        COMPARE.search(visual) or OTHER_CAR.search(visual) or
        re.search(r'(?:另一|新款|全新|new )|侧面|整车|front.view|side (?:view|profile)',description,re.I)
    ))

def comparison_fragments(visual):
    cut=[x.strip() for x in re.split(
        r'→|；|;|，(?:随后|然后|再)(?:切到|切至|换成|展示)|\s+(?:vs\.?|versus)\s+',visual.split('人物')[0],flags=re.I
    ) if x.strip()]
    if len(cut)<2:
        return []
    makes,codes=named_cars(visual)
    named_view=any(any(named_cars(x)) and re.search(r'侧面|整车|前侧|后侧|车身|side view|front view',x,re.I) for x in cut)
    if (OTHER_CAR.search(visual) or len(makes)>1 or (COMPARE.search(visual) and len(codes)>1)
            or (named_view and re.search(r'主车|hero car|main vehicle',visual,re.I))):
        return cut
    return []

def continuous_parts(scene):
    """A shared clean cutout is enough for state changes or a component reveal."""
    visual = scene.get('visual','').split('人物')[0]
    if (scene.get('fullscreen') or re.search(
        r'全屏|实景|特写|近景|细节镜头|单独呈现|单独展示|分别单独|不(?:要)?同[框屏]|one at a time|never together|close[- ]?up',
        visual,re.I
    )):
        return None
    if (re.search(r'单缸|剖面|cutaway|cross.section',visual,re.I)
            and re.search(r'缸内(?:直喷|喷射)|direct injection',visual,re.I)
            and re.search(r'(?:进气)?歧管(?:喷射|喷油)|port injection',visual,re.I)):
        return {'mode':'dual_injection'}
    if re.search(r'活塞|piston',visual,re.I) and re.search(r'缸压|压力箭头|燃烧压力|cylinder pressure|combustion pressure',visual,re.I):
        return {'mode':'pressure','part':'forged piston with its connecting rod assembled, piston crown upwards and rod big end below'}
    if re.search(r'(?<![a-z0-9])AVS(?![a-z0-9])|自适应(?:可变)?悬[架挂]|adaptive suspension',visual,re.I) and re.search(r'减[震振]器|避震|damper|coilover|comfort|sport',visual,re.I):
        return {'mode':'avs','part':'adaptive suspension damper with spring and electrical connector, complete single damper'}
    if (re.search(r'排气歧管|exhaust manifolds?',visual,re.I)
            and re.search(r'排气前段|downpipes?',visual,re.I)
            and re.search(r'中冷器|intercooler',visual,re.I)):
        return {'labels':['EXHAUST MANIFOLD','DOWNPIPE','INTERCOOLER'],
                'twins':False,'layout':'staggered','exhaust_exchange':True}
    pairs=(
        (r'两颗涡轮|接入两颗|双涡轮|twin[ -]?turbo', r'发动机|引擎|(?<![a-z0-9])v[68](?![a-z0-9])|\bengine\b', ['ENGINE','TURBO']),
        (r'独立供油控制器|燃油控制器|fuel controller', r'喷油嘴|port injector', ['FUEL CONTROLLER','PORT INJECTOR']),
        (r'电脑标定|标定电脑|标定界面|tuning laptop|calibration screen',r'变速[箱器]|gearbox|transmission',['TUNING LAPTOP','ENGINE','TRANSMISSION']),
    )
    for first,second,labels in pairs:
        if re.search(first,visual,re.I) and re.search(second,visual,re.I):
            if labels[-1]=='TRANSMISSION' and not re.search(r'发动机|引擎|\bengine\b',visual,re.I):
                labels=['TUNING LAPTOP','TRANSMISSION']
            return {'labels':labels,'twins':labels[-1]=='TURBO','layout':'staggered' if len(labels)==2 else 'tiered'}
    return None


def component_beats(scene, speech):
    """Preserve drivetrain detail anchors even when title order differs from the VO."""
    visual=scene.get('visual','').split('人物')[0]
    specs=(
        (r'后轮驱动|后驱|rear.wheel drive|\bRWD\b',r'\brear[- ]wheel drive\b|\bRWD\b','RWD / rear-wheel drive schematic'),
        (r'(?<![a-z0-9])v[68](?![a-z0-9])|发动机',r'\b(?:[0-9]+[- ]horsepower\s+)?(?:[0-9.]+[- ]liter\s+)?V[- ]?[68]\b','engine / V6 or V8 detail'),
        (r'变速[箱器]|八速|[68][ -]?speed|六速',r'\b(?:eight|six|[68])[- ]speed (?:automatic|manual)(?: transmission)?\b','transmission detail'),
    )
    if not (PROFILE_WORDS.search(visual) or re.search(r'身份|车型介绍',visual)):
        return []
    result=[]
    for trigger,spoken,desc in specs:
        hit=re.search(spoken,speech,re.I)
        if hit and re.search(trigger,visual,re.I):
            result.append((hit.start(),hit.group(), desc if not desc.startswith('engine') else 'engine / '+hit.group()))
    if len(result)>=2:
        return [(speech.split()[0],'完整主车，车型身份','stage')]+[(term,desc,'stage') for _,term,desc in sorted(result)]
    if re.search(r'先.{0,15}(?:整车|主车).{0,30}(?:胎面|轮胎|接地近景)',visual):
        hit=re.search(r'\b(?:serious )?(?:traction|tire grip|tyre grip)\b',speech,re.I)
        if hit and hit.start():
            return [(speech.split()[0],'完整主车','stage'),(hit.group(),'tire tread and contact patch detail','stage')]
    return []


def scene_duration(scene):
    start, end = scene.get("start"), scene.get("end")
    if isinstance(start, (float, int)) and isinstance(end, (float, int)) and end > start:
        return end - start
    return max(1.0, len(scene.get("narration", "").split()) / 2.8)


def visual_cues(scene):
    """Map each requested graphic beat to a literal anchor in the English VO, preserving order."""
    cards=card_beats(scene)
    if cards:return cards
    speech=scene["narration"]
    items=tokens(speech)
    if not items:raise ValueError("含视觉镜头的段落缺少英文口播")
    visual=str(scene.get("visual",""))
    full=bool(scene.get("fullscreen")) or bool(re.search(r"全屏[^。；]{0,18}(?:实景|实拍|赛道|车辆|行驶|跟拍|镜头)|(?:实景|实拍)[^。；]{0,9}全屏|full[- ]screen",visual,re.I))
    full=full or bool(re.search(r"停车场.{0,15}(?:停入|驶入)|封闭赛道.{0,12}(?:加速|跟拍)|连续实景",visual))
    setup=re.split(r'[。；;→]|，(?:随后|然后|再切)',visual.split('人物')[0],1)[0]
    if re.search(r'实景|实拍|live[- ]action|real[- ]world footage',setup,re.I) and not re.search(
        r'(?:不[要用做加]?|无|避免)\s*(?:全屏)?(?:实景|实拍)|(?:no|without) live[- ]action',setup,re.I
    ):
        full=True
    alternates=comparison_fragments(visual)
    if not full and not alternates:
        technical = continuous_parts(scene)
        if technical:
            return [(" ".join(items[:3]),visual,"stage")]
        detail = component_beats(scene,speech)
        if detail:
            return detail
    titles=scene.get("titles") or []
    if isinstance(titles,str):titles=[titles]
    if len(titles)>1:titles=[s for s in titles if s.strip().upper()!="CUSTOM BUILD"]
    if alternates:
        cues=alternates
    elif full:
        fragments=[s.strip() for s in re.split(r"→|；|，再切|再切至|转到",visual.split("人物")[0]) if s.strip()]
        cues=fragments[:3] or [visual]
    else:
        cues=[]
        for text in titles:
            cues.extend(s.strip() for s in re.split(r"\s*(?:→|↔)\s*",text) if s.strip())
        if not cues:
            cues=[s.strip() for s in re.split(r"→|；|，再切",visual.split("人物")[0]) if s.strip() and not re.match(r"^(?:不(?:先|需|要|用|宜|加|做|配|显示|生成)|避免|禁止|不要|do not|without)",s.strip(),re.I)][:3]
        cues=cues or [visual]
    max_count=max(1,min(5,round(scene_duration(scene)/1.4),len(items)//2))
    cues=cues[:min(len(items),len(cues)) if alternates else max_count]
    norm=[v.lower().strip("’'s") for v in items]
    anchors=[];previous=-1
    for idx,desc in enumerate(cues):
        if not idx:
            pos=0
        else:
            useful=[w.lower().strip("’'s") for w in tokens(desc) if len(w)>2 or w.isdigit()]
            useful.extend(w.lower() for w in re.findall(r"[a-zA-Z]+[0-9]+",desc))
            target=round(idx*len(items)/len(cues))
            max_pos=len(items)-len(cues)+idx
            matches=[j for j in range(previous+1,max_pos+1) if norm[j] in useful]
            pos=min(matches,key=lambda j:abs(j-target)) if matches else min(max_pos,max(previous+1,target))
        anchors.append((" ".join(items[pos:pos+min(3,len(items)-pos)]),desc,"full" if full else "stage"))
        previous=pos
    if not full and re.search(r"压力箭头|燃烧压力作用|cylinder pressure",visual,re.I):
        pressure=re.search(r"(?:extra |combustion |cylinder )*pressure",speech,re.I)
        if pressure and not any(inferred_flow(desc,scene) and inferred_flow(desc,scene)["mode"]=="pressure" for _,desc,_ in anchors):
            # Place the physical effect at the narrated onset, even when the storyboard
            # has a single decorative headline for both the static and loaded piston.
            anchors.append((pressure.group(0),"cylinder pressure","stage"))
    return anchors


VEHICLE_STYLE = "front-quarter-studio-v1"


def render_keyframe_push(keyframe, output, frames):
    # Floating-point source corners avoid crop rounding as the camera advances.
    # Ease both ends and retain over 95% of the original composition at the end.
    progress = f"(1-cos(PI*on/{max(1,frames-1)}))*0.012"
    x, y = "W*"+progress, "H*"+progress
    transform = (f"perspective=x0={x}:y0={y}:x1=W-{x}:y1={y}:"
                 f"x2={x}:y2=H-{y}:x3=W-{x}:y3=H-{y}:sense=source:eval=frame:interpolation=cubic")
    filters = ("scale=1080:1920:force_original_aspect_ratio=increase:out_color_matrix=bt709:out_range=tv,"
               "crop=1080:1920,setsar=1,format=yuv420p,loop=loop=-1:size=1:start=0,setpts=N/30/TB,"
               + transform)
    subprocess.run([media_tool("ffmpeg"), "-nostdin", "-v", "error", "-y", "-framerate", "30",
                    "-i", str(keyframe), "-an", "-vf", filters, "-frames:v", str(frames), "-r", "30",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-colorspace", "bt709",
                    "-color_primaries", "bt709", "-color_trc", "bt709", "-movflags", "+faststart", str(output)],
                   check=True)


def ensure_visuals(script_dict,media_dir,*,references=None):
    """Return the path to assets.json. All relative paths resolve against that file's directory."""
    directory=Path(media_dir).resolve()
    directory.mkdir(parents=True,exist_ok=True)
    with file_lock(directory/".dreamina"/"publish.lock"):
        return _ensure_visuals(script_dict,directory,references)


def _ensure_visuals(script_dict,directory,references=None):
    scenes=script_dict["scenes"];manifest=directory/"assets.json"
    import red_dyno
    from red_visuals import launch_simulation
    red=(references or {}).get('account_preset')=='torqlyncars'
    dyno_plan=red_dyno.measure_rows(script_dict) if red else {}
    def scoped_cues(sc):
        if sc['id'] in dyno_plan:
            return [(anchor,'Dynojet wheel-power results','dyno') for anchor,_,_,_ in dyno_plan[sc['id']]]
        if red and launch_simulation(sc):
            return [(' '.join(tokens(sc['narration'])[:3]),sc['visual'],'full')]
        return visual_cues(sc)
    jobs=[(sc,i,*cue) for sc in scenes for i,cue in enumerate(scoped_cues(sc),1)]
    import blue_generation as blue
    blue_refs=blue.for_project((references or {}).get("style_reference_project"))
    expected_account=(references or {}).get("account_preset")
    if expected_account and blue_refs and expected_account!=blue_refs.account:
        raise ValueError("本期项目与参考库快照的运营账号不一致，请核对项目资料。")
    requests={}
    if blue_refs:
        sizes={int(sc["id"]):len(scoped_cues(sc)) for sc in scenes}
        for sc,i,_,desc,kind in jobs:
            row=int(sc["id"])
            requests[row,i]=blue.cue_request(sc,i,desc,kind,sizes[row],account=blue_refs.account)
    video_model=os.environ.get("DREAMINA_VIDEO_MODEL") or DEFAULT_VIDEO_MODEL
    local_camera=(os.environ.get('WORKBENCH_TEAM')=='1' and
                  ((references or {}).get('performance_request') or {}).get('mode')=='local')
    visual_hash=signature([VERSION,VEHICLE_STYLE,GUIDES_VERSION,evidence(script_dict),scenes])
    if dyno_plan:visual_hash=signature([visual_hash,red_dyno.VERSION,dyno_plan])
    if red and any(launch_simulation(sc) for sc in scenes):
        visual_hash=signature([visual_hash,'red-single-launch-simulation-v1'])
    if blue_refs:
        visual_hash=signature([visual_hash,blue_refs.key,(references or {}).get("opening_style_category")])
    if local_camera:
        visual_hash=signature([visual_hash,'local-keyframe-push-v1'])
    if any(product_turntable.requested(sc.get("visual","")) for sc in scenes):
        visual_hash=signature([visual_hash,product_turntable.VERSION,video_model,"720p"])
    if any(job[-1]=="full" for job in jobs):
        visual_hash=signature([visual_hash,"image2video",video_model,"720p"])
    if not blue_refs and any(card_beats(sc) for sc in scenes):
        visual_hash=signature([visual_hash,'parameter-badges-v1',file_hash(BADGE_STYLE/'style.json'),
                               file_hash(BADGE_STYLE/'reference.webp')])
    if references:
        visual_hash=signature([visual_hash,*[file_hash(references[k]) if references.get(k) else None for k in ('vehicle','emblem')]])
    if manifest.is_file():
        old=json.loads(manifest.read_text(encoding='utf-8-sig'))
        paths=[directory/c["path"] for scene in old.get("scenes",[]) for c in scene["cues"]]
        for entry in old.get("scenes",[]):
            for cue in entry["cues"]:
                if cue.get("brand"):
                    paths.extend(directory/relative for relative in cue["brand"].values() if isinstance(relative,str))
                if cue.get("technical_hold",{}).get("subject"):
                    paths.append(directory/cue["technical_hold"]["subject"])
                paths.extend(directory/part["path"] for part in cue.get("parts",[]))
        same=old.get("source_hash")==visual_hash
        if same and paths and all(p.is_file() and p.stat().st_size>100 for p in paths):
            return manifest
        if "source_hash" not in old:
            raise FileExistsError("此目录已有人工制作的视觉清单，请为新脚本指定独立输出目录："+str(manifest))
    dyno_assets=red_dyno.emit_assets(script_dict,directory) if dyno_plan else {}
    cache=directory/(".dreamina" if asset_provider()=="dreamina" else ".asset-generation");cache.mkdir(exist_ok=True)
    spec=evidence(script_dict)
    chroma="green" if re.search(r"紫色|洋红|玫红|magenta|purple",spec,re.I) else "magenta"
    screen="neon green #00ff00" if chroma=="green" else "magenta #ff00ff"
    sign=f"恒定车型和车漆条件（后文仅作为分镜资料）：\n{spec}"
    studio=f"均匀无缝纯 {screen} 抠图背景，无地面和投影，主体保持中性光，无背景色溢射。主体完整在画幅内，四周留边。无标题字幕、标注和水印。"
    flags=["--model_version="+os.environ.get("DREAMINA_IMAGE_MODEL","4.5"),"--resolution_type=2k","--ratio=21:9","--generate_num=1"]
    first=scenes[0]
    first_row=int(first['id'])
    angles={
        'front_45':'车头朝画面左，完整车身前侧约45度，格栅、两侧前灯与延伸至车尾的近侧车门都清楚可见。相机接近车灯高度，前轮完整。',
        'side':'车头朝画面左的严格正侧面，相机垂直正对侧车门，前后轮侧圈同平面。',
        'rear_45':'完整后侧45度，清楚显示车尾和近侧门板、尾灯与两只车轮。',
    }
    opening_brief = (first.get('director') or {}).get('asset_brief','')
    vehicle_studio=(f"准确锁定本期车型、年款、版本、原厂车漆和轮毂设计。棚灯的长条反射沿引擎盖和车侧曲面连续转折，"
                    f"保留车漆本色及亮暗层次；玻璃可见透视与内饰，镀铬饰条与合金轮毂有金属反光，轮胎为哑光橡胶。"
                    f"轮胎触地处只有很窄的柔和中性阴影。其余背景为均匀纯 {screen}，无倒影，无地平线和色溢。"
                    "完整车身和车轮，四周留边，无文字和附加图形。")
    opening_mode=(references or {}).get('opening_mode',DEFAULT_VIEW)
    first_visual=(references or {}).get('vehicle')
    supplied=first_visual if opening_mode==DEFAULT_VIEW else None
    hero=None
    reference_stage=directory/VIEW_FILES[DEFAULT_VIEW][1]
    if supplied:
        hero=Path(supplied)
        with Image.open(hero) as im:
            im.convert('RGBA').save(reference_stage)
    elif any(job[-1] not in ('card','card-full','dyno') and not requests.get((int(job[0]['id']),job[1]),{}).get('card')
             for job in jobs):
        side_identity=first_visual if first_visual and (references or {}).get("opening_style_category")=="vehicle_side" else None
        hero=cached_generation(cache,"image2image" if side_identity else "text2image","真实汽车棚拍，完整原厂主车。"+angles[DEFAULT_VIEW]+vehicle_studio+"\n"+sign+"\n导演画面要求："+opening_brief,flags,side_identity)
        stage_image(hero,reference_stage,chroma)
    vehicle_views={DEFAULT_VIEW:reference_stage}
    first_subject,first_view=semantic_subject(jobs[0][3],first,1,opening=True)
    default_view=(first_view if first_subject=='hero' and jobs[0][-1]=='stage'
                  and not other_vehicle(jobs[0][3],first,script_dict['title']) else DEFAULT_VIEW)
    subjects={(int(sc['id']),number):semantic_subject(desc,sc,number,opening=int(sc['id'])==first_row,
                                                      default_view=default_view)
              for sc,number,_,desc,kind in jobs}
    brand_shots=set()
    for sc,number,_,desc,kind in jobs:
        key=(int(sc['id']),number)
        role,view=subjects[key]
        req=requests.get(key,{})
        if req.get('card') or (req.get('category') and blue_refs.choose(req['category'])):
            if kind=='stage' and req.get('category')=='vehicle_side' and badge_cue(sc,desc,number):
                brand_shots.add(key)
            continue
        if kind!='stage' or role!='hero' or other_vehicle(desc,sc,script_dict['title']):
            continue
        if view==opening_mode and first_visual and view not in vehicle_views:
            alternate=directory/VIEW_FILES[view][1]
            shutil.copy2(first_visual,alternate)
            vehicle_views[view]=alternate
        if view not in vehicle_views:
            shot=cached_generation(cache,"image2image","同一辆原厂主车、相同车漆与车轮，只改变拍摄方向。"+angles[view]+vehicle_studio+"\n"+sign,flags,hero)
            alternate=directory/VIEW_FILES[view][1]
            stage_image(shot,alternate,chroma)
            vehicle_views[view]=alternate
        if badge_cue(sc,desc,number):
            brand_shots.add(key)
    emblem_path=directory/"00_emblem.png"
    if brand_shots:
        source=(references or {}).get("emblem") or known_emblem(script_dict.get("title",""))
        if source:
            shutil.copy2(source,emblem_path)
        else:
            prompt=("以参考车所示品牌和指定年款为准，只拍摄该制造商的一枚独立正面品牌车徽，"
                    "辨识度准确，保持该品牌的原始色彩、珐琅色块、金属边沿、凹凸和棚拍反射。"
                    "只保留准确的车徽图形，无独立字标、车系文字、车辆或底座。车徽完全居中正对相机。"+studio+"\n"+sign)
            emblem=cached_generation(cache,"image2image",prompt,[f.replace("21:9","1:1") for f in flags],hero)
            stage_image(emblem,emblem_path,chroma,(900,900))
    groups=requested_groups(scenes,visual_cues)
    def clean_part(label, brief="", slot=None):
        prompt=(f"Photograph exactly one isolated physical component: {label}. "
                "Identify its type from the production vehicle. Keep the full component visible; "
                "no vehicle, second object, text, diagrams, software values, arrows or badges. "+studio+"\n"+sign+"\n导演画面要求："+brief)
        category=blue.classify(label) if blue_refs else None
        if blue_refs and blue_refs.choose(category):
            image,_=blue_refs.generate(cache,category,prompt,flags,cached_generation,slot=slot or "production/part/"+label,identity=hero)
        else:
            image=cached_generation(cache,"image2image",prompt,flags,hero)
        part_id=signature([file_hash(image),chroma])[:18]
        dest=directory/("part_"+part_id+".png")
        with file_lock(cache/("part_"+part_id+".lock")):
            if not dest.is_file():
                with tempfile.TemporaryDirectory(dir=directory) as tmp:
                    temp=Path(tmp)/"cutout.png"
                    stage_image(image,temp,chroma)
                    os.replace(temp,dest)
        return dest.name

    def build(job):
        scene,number,anchor,desc,kind=job
        if kind=='dyno':return int(scene['id']),dyno_assets[scene['id']][number-1]
        brief=(scene.get('director') or {}).get('asset_brief','')
        def scene_part(label):
            return clean_part(label,brief,f"production/{row}/{number}/part/{label}")
        row=int(scene["id"]);name=f"{row:02d}_{number:02d}";dest=directory/(name+(".mp4" if kind=="full" else ".png"))
        req=requests.get((row,number),{})
        category=req.get("category")
        selected=blue_refs.choose(category) if blue_refs else None
        slot=f"production/{row}/{number}"
        first_approved=first_visual and row==first_row and number==1 and (references or {}).get("opening_style_category")
        if first_approved:
            source=(references or {}).get("opening_style_source")
            accepted={**(blue_refs.usage("preview/first") if source=="generated" and blue_refs else {}),
                      "category_id":category,"method":"approved_opening","source":source}
        if req.get("card"):
            full=kind in ("card-full","full")
            dest=directory/(name+".png")
            if first_approved:
                shutil.copyfile(first_visual,dest)
                rec=accepted
            else:
                raw,rec=blue_refs.generate(cache,category,blue.card_brief(screen),
                          [f.replace("21:9","3:2") for f in flags],cached_generation,
                          slot=slot,card=True,copy=req["copy"])
                blue.card_artifact(raw,dest,chroma,stage_image,full=full,background=(references or {}).get("background"))
            return row,dict(anchor=anchor,description=desc,subject='parameter_badge',view='spec',
                            kind='full' if full else 'stage',path=dest.name,mobile_ready=True,keep_cut=True,
                            macro=False,motion_role='diagram',badge_copy=req["copy"].splitlines(),style_reference=rec)
        if kind in ('card','card-full'):
            full=kind=='card-full'
            style_card(cache,desc,dest,flags=[f.replace('21:9','3:2') for f in flags],
                       screen=screen,chroma=chroma,generator=cached_generation,cutout=stage_image,
                       full=full,background=(references or {}).get('background'),brief=brief)
            return row,dict(anchor=anchor,description=desc,subject='parameter_badge',view='spec',
                            kind='full' if full else 'stage',path=dest.name,mobile_ready=True,
                            keep_cut=True,macro=False,motion_role='diagram',badge_copy=desc.splitlines())
        role,view=subjects[(row,number)]
        meta={'anchor':anchor,'description':desc,'subject':role,'view':view,'kind':kind}
        if kind=='full':
            meta.update(subject='live', view='full')
            if red and launch_simulation(scene):
                meta.update(launch_simulation=True,motion_role='diagram')
        if first_approved and kind=='stage':
            shutil.copyfile(first_visual,dest)
            meta["style_reference"]=accepted
            cue=dict(meta,path=dest.name,mobile_ready=True,keep_cut=True)
            if (row,number) in brand_shots:
                cue["brand"]={"emblem":emblem_path.name,"vehicle":dest.name}
            return row,cue
        if row==first_row and number==1 and opening_mode=='detail' and first_visual and kind=='stage':
            return row,dict(meta,path=str(first_visual),view='detail',mobile_ready=True,keep_cut=True)
        competitor=other_vehicle(desc,scene,script_dict['title'])
        if competitor:
            role='comparison_vehicle'
            meta.update(subject=role,view='full' if kind=='full' else 'comparison')
        technical=continuous_parts(scene) if kind=='stage' and not competitor else None
        if selected and not (technical and 'labels' in technical):
            # A dedicated matched graphic takes precedence over generic hero/hold shortcuts.
            technical=None
        if technical and technical.get('mode')=='dual_injection':
            return row,dict(meta,path=reference_stage.name,subject='dual_injection',view='cutaway',
                            technical_hold={'mode':'dual_injection'})
        if technical and 'mode' in technical:
            part=scene_part(technical['part'])
            return row,dict(meta, path=part, subject=technical['mode'], view='detail',
                            technical_hold={'mode':technical['mode'],'subject':part})
        if technical and 'labels' in technical:
            pieces=author_parts(technical,scene_part)
            cue=dict(meta,path=pieces[0]['path'],subject='parts',view='spread',
                     parts=pieces,layout=technical['layout'])
            if technical.get('exhaust_exchange'):
                cue['exhaust_exchange']=True
                return row,cue
            flow=inferred_flow(desc,scene,include_scene=True)
            route=part_route(flow,technical['labels'])
            if route:cue['parts_flow']=route
            return row,cue
        if kind=='stage' and role=='hero' and not selected:
            vehicle=vehicle_views[view]
            cue=dict(meta,path=vehicle.name)
            if (row,number) in brand_shots:
                cue['brand']={'emblem':emblem_path.name,'vehicle':vehicle.name}
            return row,cue
        flow=inferred_flow(desc,scene,include_scene=len(visual_cues(scene))==1) if kind=="stage" else None
        group=groups.get((row,number)) if not competitor and not selected else None
        if group:
            route=part_route(flow,group["labels"])
            if not flow or route:
                pieces=author_parts(group,scene_part)
                cue=dict(meta,path=pieces[0]['path'],subject='parts',view='spread',parts=pieces,layout=group['layout'])
                if route:cue["parts_flow"]=route
                return row,cue
        callouts=inferred_callouts(desc,scene) if kind=="stage" and not flow else []
        context=f"{sign}\n原分镜：{scene.get('visual','')}\n本段口播：{scene['narration']}\n此镜头应展示：{desc}"
        if competitor:
            if re.search(r'并排|同框|同时展示|side.by.side|together',desc,re.I):
                demand="按说明同时呈现各自不同车型，车身、轮毂与厂牌逐一匹配。"
            else:
                demand="仅展示本镜头明确提到的另一辆车，按其本身的品牌、型号、年代和车身比例绘制。"
            context=f"本期主车身份用于区分：{script_dict['title']}。\n对比上下文：{scene['visual']}\n当前车辆：{desc}。{demand}"
        if brief:
            context+="\n导演画面要求："+brief
        def still(prompt,options):
            if selected:
                raw,receipt=blue_refs.generate(cache,category,prompt,options,cached_generation,
                                                slot=slot,identity=None if competitor else hero,full_frame=kind=="full")
                meta["style_reference"]=receipt
                return raw
            return cached_generation(cache,'text2image',prompt,options) if competitor else cached_generation(cache,'image2image',prompt,options,hero)
        if kind=="stage":
            prompt=("制作供竖版汽车讲解独立叠加的一幅棚拍资产。需要车时严格保留参考图外观、车漆、车轮及比例。若此镜头是部件或原理，"
                    "则只拍本镜头单个关键部件或剖面的大特写，尽量充满取景，控制屏和零件表面不烙入标注、小字、刻度、连接线或箭头。术语和流向由后期可控图层添加。"
                    "只表现当前这一个镜头的视觉对象，原厂车身细节按参考车保留。"
                    "人物、排版和英语标题由剪辑层叠加，只生成车辆或部件。"+studio+"\n"+context)
            if competitor:
                prompt="两个车型独立辨认的汽车棚拍素材。"+studio+"\n"+context
            if selected:
                prompt=("本镜头需要独立成幅的本期画面。按参考素材的构图方式制作，保留本期实际要求的车、部件或场景；"
                        "各物件均需属于本期的准确车型，忽略旧图上的文字和标志。外部纯抠像色，内部允许保留场景道具。"
                        +studio+"\n"+context)
            if flow:
                prompt += "\n流动图的实物底片须独立抠出，禁止信息图、标题与任何箭头。"
                if flow["mode"]=="pressure":prompt += "只显示锻造活塞和连杆正视，活塞顶朝上、顶部完全可见。"
                elif flow["mode"]=="exchange":prompt += "前置中冷器横置正视，进出口位于左右两侧。"
            if callouts:
                terms=", ".join(c["text"] for c in callouts)
                prompt += "\n只拍这些部件组成的单一实物：" + terms + "。透明棚拍，独立零件占据画幅；不画电脑、其他图标或模型上的说明文字。"
                if terms=="PISTON, CONNECTING ROD":prompt += "活塞和连杆竖直连接，活塞在上，连杆大头在下。"
            image=still(prompt,flags)
            try:
                stage_image(image,dest,chroma)
            except ValueError:
                alternate=still(prompt+"\n重新摄影：整个画幅边缘必须严格统一纯抠像色，去除地面、纹理、渐变及外景。",flags)
                stage_image(alternate,dest,chroma)
        else:
            live="竖屏9:16全幅实景车辆商业摄影，严格保持参考车车漆、比例、轮毂和灯组，环境自然。满幅铺景，动作主体在横向约5%至95%、纵向约5%至95%范围内。重要标识、数字、醒目文字按横纵各约10%内边框排布。主车关键细节与中央逐词字幕错位。无贴图标签、文字、UI或画中画。"
            if competitor:
                live=live.replace("严格保持参考车车漆、比例、轮毂和灯组","准确匹配当前指定车型及其外形、车漆和轮毂")
            keyframe=first_visual if row==first_row and number==1 and opening_mode=='full' and first_visual else still(live+"拍摄此镜头开头的一帧。\n"+context,[x.replace("21:9","9:16") for x in flags])
            if first_approved and keyframe==first_visual:meta["style_reference"]=accepted
            if local_camera:
                frames=max(30,math.ceil(scene_duration(scene)*30)+30)
                with tempfile.TemporaryDirectory(dir=directory) as temp:
                    output=Path(temp)/'keyframe.mp4'
                    render_keyframe_push(keyframe,output,frames)
                    os.replace(output,dest)
                return row,dict(meta,path=dest.name,video_source='keyframe_push')
            target=max(5,min(15,math.ceil(scene_duration(scene)/len(scoped_cues(scene)))+1))
            video_flags=["--model_version="+video_model,"--video_resolution=720p","--duration="+str(target)]
            if video_model!="seedance2.5":video_flags.append("--ratio=9:16")
            video=cached_generation(cache,"image2video",live+"连续同一镜头，轮胎运动、接地和物理速度自然。\n"+context,video_flags,keyframe)
            tmp=dest.with_suffix(".encoding.mp4")
            subprocess.run([media_tool("ffmpeg"),"-nostdin","-v","error","-y","-i",str(video),"-an","-vf",
                            "fps=30,scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1",
                            "-c:v","libx264","-crf","17","-preset","veryfast","-pix_fmt","yuv420p","-movflags","+faststart",str(tmp)],check=True)
            if tmp.stat().st_size<=5000:raise ValueError("实景输出为空："+str(tmp))
            os.replace(tmp,dest)
        turn_request=desc if len(visual_cues(scene))>1 else desc+" "+scene.get("visual","")
        if kind=="stage" and not flow and not callouts and product_turntable.requested(turn_request):
            if local_camera:
                return row,dict(meta,path=dest.name,motion_role='part',video_source='product_still')
            master=dest.with_suffix(".mov")
            product_turntable.generate(dest,cache,master,cached_generation,video_model)
            return row,dict(meta,path=master.name,turntable_range=[0.,1.],motion_role="part",
                            mobile_ready=True,keep_cut=True)
        cue=dict(meta,path=dest.name)
        if selected:
            cue.update(keep_cut=True,mobile_ready=True)
            if (row,number) in brand_shots:
                cue["brand"]={"emblem":emblem_path.name,"vehicle":dest.name}
        if flow:cue["flow"]=flow
        if callouts:cue["callouts"]=callouts
        return row,cue
    batches=jobs
    result={int(s["id"]):[] for s in scenes}
    with ThreadPoolExecutor(max_workers=max(1,min(4,int(os.environ.get("DREAMINA_CONCURRENCY",2))))) as pool:
        for row,cue in pool.map(build,batches):result[row].append(cue)
    atomic_json(manifest,{"version":1,"canvas":list(CANVAS),"source_hash":visual_hash,"vehicle_style":VEHICLE_STYLE,"frame_guides":GUIDES_VERSION,
                          "scenes":[{"row":r,"cues":c} for r,c in result.items()]})
    return manifest
