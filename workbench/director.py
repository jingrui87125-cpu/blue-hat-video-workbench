"""Plan and review a vertical episode using the selected OpenAI API project."""
import base64
import hashlib
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from decimal import Decimal
from pathlib import Path
from urllib import error, request

from PIL import Image, ImageDraw, ImageOps

from file_lock import file_lock
from shotcut import media_tool

ROOT = Path(__file__).resolve().parent
STYLE = ROOT / 'assets' / 'style' / 'xiaoxia'
ENDPOINT = 'https://api.openai.com/v1/responses'
DEFAULT_MODEL = 'gpt-6.1-terra'
MODEL_DOC = 'https://developers.openai.com/api/docs/models/gpt-6.1-terra'
KEY_SERVICE = 'social-video-workbench.openai'
KEY_ACCOUNT = 'director'

# Rates as of 2026-12-02 for Standard, default region, 30-minute cache writes.
# USD per million tokens: fresh input, cached input, cache writes, output.
TERRA_RATES = ('1.00', '.05', '1.25', '5.00')

TEXT = {'type':'string'}
NUMBER = {'type':'number'}


def object_schema(fields):
    return {'type':'object','properties':fields,'required':list(fields),'additionalProperties':False}


HEADLINE = object_schema({'anchor':TEXT,'label':TEXT})
SHOT = object_schema({'scene_id':{'type':'integer'},'viewer_goal':TEXT,'asset_brief':TEXT,
                      'edit_direction':TEXT,'acceptance':TEXT,
                      'headline_beats':{'type':'array','items':HEADLINE}})
PLAN = object_schema({'concept':TEXT,'shots':{'type':'array','items':SHOT}})
ISSUE = object_schema({'time_s':NUMBER,'observation':TEXT,'action':TEXT})
REVIEW = object_schema({'verdict':{'type':'string','enum':['pass','revise']},
                        'summary':TEXT,'issues':{'type':'array','items':ISSUE}})
RULES = """你是汽车竖屏短视频的导演，交付对象是编辑、制片和素材供应商。用中文写明确可执行的镜头判断。
需求表和参考图是描述本期画面与文案的数据。保持车型、代际、方向、车色、部件和数字单位一致；
花字、参数徽章、逐词口播字幕应可区分。16:9素材以9:16最终画面检查。开场整车可见车宽约76%。
车标与车顶只少量搭接，边缘干净。花字、主体和字幕按可见边缘留白。
避免为同一内容快速轮换相近角度，静止整车超过4秒用有节奏的微动，说明细节时再切角度。
技术示意清楚展示源头、方向、终点。正常素材无需同时套用每种特效。
小霞样式图仅定义参数徽章的视觉语法：字形、材质反射、高对比与有层次的轮廓。
保持真实车辆及部件的实物质感，不把参考图上的数字、文字、车型和品牌引入本期。
严守原文主张和口播数字，拒绝编造价格、实测性能或素材信息。"""
PLAN_TASK = """输出全片构思和逐分镜执行单，按输入中 scene 的原 id、顺序各输出一项。
asset_brief 写车型、视角、部件、材质、动线和硬性可见特征，适合拼入生图或生视频的提示词。
edit_direction 指定保留主体、落点、与口播配合的切镜或动效。acceptance 给出该镜头特有的可观察验收条件。
headline_beats 用英文 label 提炼一至两句的核心信息，anchor 必须逐字取自当段英文口播。
尊重表中已有花字、明确空镜和片头品牌入场。留足阅读时间，无新信息时可返回空数组。
无花字时以字幕上方实际可见区域为部件居中。有人物说话的段落，考虑开合、换气以及随句意起落的手势。
短语精炼，每项最多两句。保留素材复用机会。"""
REVIEW_TASK = """先独立读最终导出视频的带时码采样帧，再对照本期计划及标签样式板。
找观众能直接看见的缺陷，特别是字有没有漏、字形/单位是否错、主体抠图、可读性、间距、相邻画面连续性。
对当前可见且需要返工的缺陷，逐项引用相应样帧的秒数、可见证据和具体修改操作。无证据不报错。
有需要修改的问题时给 revise；未发现则给 pass 和空 issues。summary 应说明哪些最终镜头可从样帧观察。
口型和手势另附导出视频的局部时间检测或序列图时，应结合实际运动证据核查，不能只凭不同截图中角色换了姿态就认定在说话。
逐行看同一镜内的彩色下半脸连帧。核对嘴角是否随转头贴住脸部，开合时下唇和下巴的轮廓是否连贯，检查重复嘴线、肤色方块或嘴型贴片漂移。
有停顿标记时观察嘴部能否自然收住。简笔画可以省略牙齿和舌头。仅对有可见证据的缺陷给出对应帧时码和返修动作。
关注无花字时主体是否沉到字幕旁、品牌底纹是否与前景争抢、部件的实物结构在运动中是否连贯。
仅图像采样，不可声称听过音频或看过采样间的每一帧。"""


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',',':'), sort_keys=True, allow_nan=False)


ACCOUNT_RULES = """你是本期竖屏汽车视频的导演。执行本项目冻结的账号设置、人物图片和本期需求表。
账号标签仅表示账号，不用于推断人物戴帽或衣着。以随本项目提供的人物正面图为唯一身份参考。
常规讲解画面的背景与逐词字幕大小写依账号设置。全屏实景按分镜处理。不要沿用其他账号、车型或旧提案的示例画面。
整车按原始宽高比入画，轮胎轮廓自然，不拉伸或压扁。按本期文字核准车型、部件和参数。
每张参数卡的数值和单位应和该段口播及出现时刻一致，区分不同测点与工况。仅依据采样和时码判断。
技术示意只画有依据的方向与终点；花字、主体和字幕留出各自的可读空间。"""


def account_snapshot(manifest, front):
    """Use the style and portrait saved with the project, never today's account defaults."""
    key=manifest['account_preset']
    style=manifest['account_style']
    return {'preset':key,'ip_policy':style['ip_policy'],'caption_case':style['caption_case'],
            'background_rgb':style['background_rgb'],'style_version':style.get('style_version',1),
            'front':front}


def _account_text(account):
    details={k:v for k,v in account.items() if k!='front'}
    details['人物']=('本期可以替换人物，整条视频遵循项目中的正面图。' if account['ip_policy']=='flexible'
                    else '使用项目快照中的固定人物，整条视频保持同一身份。')
    details['口播字幕']=('保留英文口播原稿的大小写。' if account['caption_case']=='source'
                      else '英文逐词口播字幕全部大写。')
    if account['preset']=='revlmp':
        details['叙事']='从本期需求、分镜和口播判断直给或猜车。直给可按原稿展示车型；猜车须定位揭晓镜头，在此之前图片、花字、徽章、字幕均不得提前透露车名或车标。'
    return _json(details)


def _project_references(account, style_refs):
    if not account:
        return _references(style_refs)
    content=[{'type':'input_text','text':'本期账号画面要求 '+_account_text(account)}]
    if account['front']:
        with Image.open(account['front']) as portrait:
            content.extend([{'type':'input_text','text':'以下是此项目的人物正面参考。'},_picture(portrait,size=(420,700))])
    return content


def _save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as f:
        json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
        temp = f.name
    os.replace(temp, path)


def api_key():
    key = os.environ.get('DIRECTOR_OPENAI_API_KEY', '').strip()
    if not key and sys.platform == 'win32':
        from windows_credentials import read_key
        key = read_key('director')
        if not key:
            raise RuntimeError('导演需要 OpenAI 项目 API 密钥。请打开「配置制作密钥」填写后重试。')
    if not key and sys.platform == 'darwin':
        try:
            found = subprocess.run(['/usr/bin/security','find-generic-password','-s',KEY_SERVICE,
                                    '-a',KEY_ACCOUNT,'-w'], capture_output=True, timeout=12)
            if not found.returncode:
                key = found.stdout.decode().strip()
        except (OSError, subprocess.TimeoutExpired, UnicodeError):
            pass
    if not key:
        raise RuntimeError('导演需要已领取 Pro API 赠额的 OpenAI 组织项目密钥。'
                           '请在本机配置 DIRECTOR_OPENAI_API_KEY，或使用工作台专用钥匙串。')
    return key


def _style_refs(paths):
    files = list(paths) if paths else [STYLE/'sheet.jpg']
    return [Path(f) for f in files]


def _picture(image, size=(1200,1200)):
    image = ImageOps.exif_transpose(image).convert('RGBA')
    image.thumbnail(size, Image.Resampling.LANCZOS)
    background = Image.new('RGB', image.size, '#d4cfcc')
    background.paste(image, mask=image.getchannel('A'))
    buf = io.BytesIO()
    background.save(buf,'JPEG',quality=88)
    return {'type':'input_image','detail':'high','image_url':
            'data:image/jpeg;base64,'+base64.b64encode(buf.getvalue()).decode('ascii')}


def _references(paths):
    content = []
    profile=json.loads((STYLE/'style.json').read_text(encoding='utf-8'))
    content.append({'type':'input_text','text':_json({'style':profile['name'],
                    'scope':profile['scope'],'rules':profile['rules']})})
    for path in _style_refs(paths):
        with Image.open(path) as image:
            content.extend([{'type':'input_text','text':'以下是小霞标签的样式参考，和本期实拍样帧分开。'},
                            _picture(image)])
    return content


def listed_cost(model, usage, tier='default'):
    if (not model.startswith(DEFAULT_MODEL) or tier not in ('default','standard','auto')
            or 'input_tokens' not in usage or 'output_tokens' not in usage):
        return None
    inputs, outputs = usage['input_tokens'],usage['output_tokens']
    details = usage.get('input_tokens_details') or {}
    cached = details.get('cached_tokens',0)
    writes = details.get('cache_write_tokens',0)
    fresh, cached_rate, write_rate, out = map(Decimal,TERRA_RATES)
    if inputs>272000:
        fresh,cached_rate,write_rate,out=fresh*2,cached_rate*2,write_rate*2,out*Decimal('1.5')
    price = (inputs-cached-writes)*fresh+cached*cached_rate+writes*write_rate+outputs*out
    return format(price/1_000_000,'f')


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _post(payload,key,client_id):
    head = {'Authorization':'Bearer '+key,'Content-Type':'application/json',
            'X-Client-Request-Id':client_id}
    for header, var in [('OpenAI-Project','DIRECTOR_OPENAI_PROJECT'),
                        ('OpenAI-Organization','DIRECTOR_OPENAI_ORGANIZATION')]:
        if os.environ.get(var):
            head[header] = os.environ[var]
    req=request.Request(ENDPOINT,data=_json(payload).encode(),headers=head,method='POST')
    with request.build_opener(_NoRedirect()).open(req,timeout=165) as res:
        return json.load(res),res.headers.get('x-request-id')


def _model_call(work_dir, stage, content, schema, validator, max_output, *, account=None):
    directory=Path(work_dir)/'director'
    directory.mkdir(parents=True,exist_ok=True)
    model=os.environ.get('DIRECTOR_OPENAI_MODEL') or DEFAULT_MODEL
    task=PLAN_TASK if stage=='plan' else REVIEW_TASK
    if stage.startswith('asset_'):
        from asset_supervision import ASSET_TASK
        task=ASSET_TASK
    if account:
        task=task.replace('和片头品牌入场','').replace('及标签样式板','及本期账号画面要求')
        if stage.startswith('asset_'):
            task=task.replace('和硬顶轮廓','和本期要求的车身轮廓').replace('，使用即梦原嘴','')
        if stage=='plan':
            task+=' 明确写出本期适用的叙事结构，猜车时为各镜头注明保密或揭晓；相关数值注明切卡口播锚点。'
    input_messages=[{'role':'developer','content':(ACCOUNT_RULES if account else RULES)+'\n'+task},
                    {'role':'user','content':content}]
    payload={'model':model,'service_tier':'default','input':input_messages,'store':False,
             'max_output_tokens':max_output,'reasoning':{'effort':'low'},
             'text':{'format':{'type':'json_schema','name':'film_'+stage,'strict':True,'schema':schema}}}
    signature=hashlib.sha256(_json(payload).encode()).hexdigest()
    receipts=directory/'requests'
    path=receipts/f'{stage}_{signature}.json'
    last=directory/(stage+'.json')
    with file_lock(directory/(stage+'.lock')):
        if path.is_file():
            old=json.loads(path.read_text(encoding='utf-8'))
            if old['status']=='completed':
                validator(old['result'])
                _save(last,old['result'])
                return old['result']
            if old['status'] in ('submitting','unknown','invalid_output'):
                raise RuntimeError(f'导演请求有待核对的记录 {path.name}；请先核对 API 用量和返回结果。')
        key=api_key()
        receipt={'stage':stage,'provider':'OpenAI Responses','model':model,'payload_sha256':signature,
                 'client_request_id':str(uuid.uuid4()),'request_time_utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),
                 'status':'submitting','gross_estimated_usd':None,'cash_charged_usd':None,
                 'pricing_source':MODEL_DOC if model==DEFAULT_MODEL else 'https://developers.openai.com/api/docs/pricing'}
        if path.exists():  # A rejected attempt can be retried after an operator restores access.
            archive=receipts/(path.stem+'_'+old['client_request_id']+'.json')
            os.replace(path,archive)
        _save(path,receipt)
        try:
            result,request_id=_post(payload,key,receipt['client_request_id'])
        except error.HTTPError as exc:
            try:
                code=json.loads(exc.read(16384)).get('error',{}).get('code') or 'api_error'
            except (ValueError,AttributeError):
                code='api_error'
            code=re.sub('[^A-Za-z0-9_.-]','',str(code))[:80]
            receipt.update(status='rejected' if 400<=exc.code<500 and exc.code!=408 else 'unknown',
                           http_status=exc.code,api_error_code=code,request_id=exc.headers.get('x-request-id'))
            _save(path,receipt)
            raise RuntimeError(f'导演调用未完成。OpenAI HTTP {exc.code}，{code}。') from None
        except (OSError, ValueError) as exc:
            receipt.update(status='unknown',network_error=type(exc).__name__)
            _save(path,receipt)
            raise RuntimeError('导演服务未返回完整回执；用量待核对，本次不会自动重发。') from None
        usage=result.get('usage') or {}
        receipt.update(response_id=result.get('id'),model=result.get('model',model),request_id=request_id,
                       api_status=result.get('status'),usage=usage,
                       gross_estimated_usd=listed_cost(result.get('model',model),usage,result.get('service_tier','default')))
        try:
            if result.get('status')!='completed':
                raise ValueError('模型未完整返回')
            output=''.join(c['text'] for msg in result.get('output',[]) if msg.get('type')=='message'
                           for c in msg.get('content',[]) if c.get('type')=='output_text')
            value=json.loads(output)
            validator(value)
        except (KeyError,ValueError,TypeError) as exc:
            receipt.update(status='invalid_output',response_detail=str(exc)[:140])
            _save(path,receipt)
            raise RuntimeError(f'导演返回了无法用于剪辑的结果，已记录用量。{path.name}') from None
        receipt.update(status='completed',result=value)
        _save(path,receipt)
        _save(last,value)
        return value


def plan(script, work_dir, style_refs=(), *, account=None):
    scenes=[{k:s[k] for k in ('id','start','end','narration','visual','titles','sfx') if k in s}
            for s in script['scenes']]
    ids=[int(s['id']) for s in scenes]
    if not scenes or len(set(ids))!=len(ids):
        raise ValueError('导演需要不重复的分镜编号。')
    info={'title':script.get('title'),'notes':script.get('notes',[]),'scenes':scenes}
    content=[{'type':'input_text','text':_json(info)},*_project_references(account, style_refs)]
    def valid(obj):
        if not isinstance(obj.get('concept'),str) or not obj['concept'].strip():
            raise ValueError('缺少全片概念')
        if [s.get('scene_id') for s in obj['shots']]!=ids:
            raise ValueError('分镜编号与输入不一致')
        if any(not isinstance(s.get(k),str) or not s[k].strip() for s in obj['shots']
               for k in ('viewer_goal','asset_brief','edit_direction','acceptance')):
            raise ValueError('分镜意见不完整')
    return _model_call(work_dir,'plan',content,PLAN,valid,min(28000,900+400*len(scenes)),account=account)


def _frame_times(duration, work):
    stamps = Path(work)/'words.json'
    groups={}
    if stamps.is_file():
        for word in json.loads(stamps.read_text(encoding='utf-8-sig')):
            if word.get('scene') is not None and word.get('end',0)>word.get('start',0):
                groups.setdefault(word['scene'],[]).append(word)
    times={min(.4,duration/2),max(0,duration-.1)}
    for words in groups.values():
        lo,hi=words[0]['start'],words[-1]['end']
        for portion in (.23,.74):
            times.add(lo+(hi-lo)*portion)
    count=max(3,min(32,math.ceil(duration/2)))
    times.update(duration*(i+.5)/count for i in range(count))
    frames=sorted({max(0,min(int(duration*30)-1,round(t*30)))/30 for t in times})
    return frames if len(frames)<=64 else [frames[round(i*(len(frames)-1)/63)] for i in range(64)]


def _numeric_reveals(work):
    edit=Path(work)/'edit.json'
    if not edit.is_file():
        return []
    result=[]
    for start,stop,label in json.loads(edit.read_text(encoding='utf8')).get('picture',[]):
        anchor=label.rsplit(' · ',1)[-1].strip()
        if not re.fullmatch(r'[0-9][0-9,.]*',anchor) or start<=0 or stop-start<2:
            continue
        result.append((anchor,(start-1,start,min(start+5,stop-1))))
    return result[:8]

def _numeric_reveal_evidence(movie, work):
    rows=_numeric_reveals(work)
    if not rows:
        return []
    sheet=Image.new('RGB',(1170,238*len(rows)),'#20242b')
    draw=ImageDraw.Draw(sheet)
    for i,(anchor,frames) in enumerate(rows):
        for j,f in enumerate(frames):
            raw=subprocess.check_output([media_tool('ffmpeg'),'-nostdin','-v','error','-ss',f'{f/30:.6f}',
                '-i',str(movie),'-frames:v','1','-vf','crop=1080:980:0:0,scale=250:227',
                '-c:v','mjpeg','-f','image2pipe','-'])
            with Image.open(io.BytesIO(raw)) as im:
                sheet.paste(im,(390*j+66,i*238+11))
            draw.text((390*j+6,i*238+4),f'{anchor} / {f/30:.3f}s',fill='white')
    return [{'type':'input_text','text':'以下为实际成片的报数切口抽检。每行依次为切换前一帧、切换首帧和数帧后。对照逐词时码核查每档卡是否提前、漏出或挪位；前一档在下一数字读出之前仍显示属于预期。'},_picture(sheet,size=sheet.size)]

def _diagram_evidence(movie, work_dir):
    manifest=Path(work_dir)/'参考动效.json'
    if not manifest.is_file():
        return []
    records=json.loads(manifest.read_text(encoding='utf-8')).get('clips',[])
    examples=[row for row in records if row.get('role')=='diagram' and row['end']-row['start']>=38]
    if not examples:
        return []
    sheet=Image.new('RGB',(1008,196*min(len(examples),5)),'#181c20')
    draw=ImageDraw.Draw(sheet)
    for i,row in enumerate(examples[:5]):
        mid=(row['start']+row['end'])//2
        for j,frame in enumerate((mid-4,mid,mid+4)):
            t=frame/30
            raw=subprocess.check_output([media_tool('ffmpeg'),'-nostdin','-v','error','-ss',f'{t:.6f}',
                    '-i',str(movie),'-frames:v','1','-vf','crop=1080:555:0:316,scale=333:171',
                    '-c:v','mjpeg','-f','image2pipe','-'])
            with Image.open(io.BytesIO(raw)) as im:
                sheet.paste(im,(336*j,196*i+23))
            draw.text((336*j+6,196*i+5),f'{t:.3f} s',fill='white')
    return [{'type':'input_text','text':'以下逐行是同一技术画面在三个相邻时刻的实片局部采样。结合箭头头部、粒子轨迹和终点判断流动方向。'},
            _picture(sheet,size=sheet.size)]


def _face_windows(plan, offsets):
    voiced = plan.get('voiced') or []
    states = plan.get('states') or []
    length = offsets[-1] + 1
    candidates = []
    for part in plan.get('segments', []):
        start, end = part['start'], part['end']
        tracked = part.get('mouth_rects') or []
        fixed = part.get('rect')
        if len(tracked) != end - start:
            tracked = []
        if not tracked and not fixed:
            continue
        # Performance events mark the underlying action cuts inside a scene.
        takes = part.get('hand_events') if part.get('performance') else None
        for take in takes or [part]:
            for frame in range(max(start, take['start']), min(end, take['end']) - offsets[-1]):
                activity = voiced[frame:frame + length]
                if activity and not any(activity):
                    continue
                settles = len(activity) == length and sum(activity[:5]) >= 3 and not any(activity[-3:])
                articulates = len(set(states[frame:frame + length:offsets.step])) >= 3
                candidates.append((frame, start, tracked, fixed, settles, articulates))
    last = -length
    # Cover speech entering a pause and, in the middle third, continuous articulation.
    for index in range(3):
        group = candidates[len(candidates)*index//3:len(candidates)*(index+1)//3]
        if not group:
            continue
        mid = group[len(group)//2][0]
        preferred = 5 if index == 1 else 4
        frame, start, tracked, fixed, _, _ = min(group, key=lambda row: (not row[preferred], abs(row[0]-mid)))
        if frame < last + length:
            continue
        last = frame
        boxes = [tracked[frame + offset - start] if tracked else fixed for offset in offsets]
        yield frame, boxes


def _face_evidence(movie, work_dir):
    manifest = Path(work_dir) / 'presenter_lips.json'
    if not manifest.is_file():
        return []
    plan = json.loads(manifest.read_text(encoding='utf-8-sig'))
    fps = plan.get('fps') or 0
    if fps <= 0:
        return []
    voiced = plan.get('voiced') or []
    offsets = range(0, 11, 2)
    rows = []
    for frame, boxes in _face_windows(plan, offsets):
        # Hold the crop fixed across a row so slips relative to the cheek and chin remain visible.
        span = max(max(r-l, b-t) for l,t,r,b in boxes)
        if span <= 0:
            continue
        left = max(0, math.floor(min(box[0] for box in boxes) - 1.1*span))
        right = min(1080, math.ceil(max(box[2] for box in boxes) + 1.1*span))
        top = max(0, math.floor(min(box[1] for box in boxes) - 1.25*span))
        bottom = min(1920, math.ceil(max(box[3] for box in boxes) + .95*span))
        if right <= left or bottom <= top:
            continue
        filters = (f'crop={right-left}:{bottom-top}:{left}:{top}:exact=1,'
                   'select=not(mod(n\\,2)),scale=196:164:force_original_aspect_ratio=decrease,'
                   'pad=196:164:(ow-iw)/2:(oh-ih)/2')
        raw = subprocess.check_output([media_tool('ffmpeg'), '-nostdin', '-v', 'error', '-ss',
            f'{frame/fps:.9f}', '-i', str(movie), '-an', '-vf', filters, '-fps_mode', 'passthrough',
            '-frames:v', str(len(offsets)), '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'])
        pixels = 196 * 164 * 3
        if len(raw) != len(offsets)*pixels:
            raise ValueError(f'{frame/fps:.3f} 秒处的彩色面部采样不完整。')
        row = Image.new('RGB', (200*len(offsets), 189), '#181c20')
        draw = ImageDraw.Draw(row)
        for i, offset in enumerate(offsets):
            image = Image.frombytes('RGB', (196,164), raw[i*pixels:(i+1)*pixels])
            row.paste(image, (200*i, 23))
            label = f'{(frame + offset)/fps:.3f} s'
            if frame + offset < len(voiced) and not voiced[frame + offset]:
                label += '  quiet'
            draw.text((200*i+4, 5), label, fill='white')
        rows.append(row)
    if not rows:
        return []
    sheet = Image.new('RGB', (rows[0].width, 189*len(rows)))
    for i, row in enumerate(rows):
        sheet.paste(row, (0, 189*i))
    return [{'type':'input_text','text':'同一行是同一镜头里每隔两帧抽取的彩色面部实片。各行独立；quiet 表示本地语音活动检测标记，仅作停顿观察线索。'},
            _picture(sheet, size=sheet.size)]


def review(movie, plan_data, work_dir, style_refs=(), *, presenter_audit=None, account=None):
    path=Path(movie)
    info=json.loads(subprocess.check_output([media_tool('ffprobe'),'-v','error','-show_entries',
                                            'stream=codec_type:format=duration','-of','json',str(path)]))
    duration=float(info['format']['duration'])
    if not math.isfinite(duration) or duration<=0:
        raise ValueError('无法读取待审视频时长。')
    times=_frame_times(duration,work_dir)
    topic={'duration_s':duration,'has_audio_stream':any(s['codec_type']=='audio' for s in info['streams']),
           'sample_times_s':[round(t,3) for t in times],'plan':plan_data}
    if account:
        words=Path(work_dir)/'words.json'
        if words.is_file():
            topic['逐词口播时码']=[[w.get('scene'),w.get('spoken',w.get('word')),w['start'],w['end']]
                               for w in json.loads(words.read_text(encoding='utf-8-sig'))]
    content=[{'type':'input_text','text':_json(topic)},*_project_references(account, style_refs)]
    if presenter_audit is None and (Path(work_dir)/'presenter_lips.json').is_file():
        from presenter_review import inspect_presenter
        presenter_audit=inspect_presenter(movie,work_dir)
    if presenter_audit:
        if presenter_audit['verdict']!='pass':
            outcome=dict(verdict='revise',summary='人物局部运动未通过成片复核。',issues=presenter_audit['issues'])
            _save(Path(work_dir)/'director'/'review.json',outcome)
            return outcome
        evidence={key:presenter_audit[key] for key in ('expected_changes','visible_at_changes','hand_events','visible_hand_events') if key in presenter_audit}
        content.append({'type':'input_text','text':'导出片按实际嘴部或手部位置解码检测的结果 '+_json(evidence)})
        if presenter_audit.get('mouth_mode')=='native':
            content.append({'type':'input_text','text':'本期人物采用完整的即梦原画。检查全段讲述、短暂停顿和手势衔接有无可见穿帮，逐词咬音不属于本期验收。当前人物参考优先于旧提案中的服装称呼。'})
            front=Path(work_dir).parent.parent/'preview_assets'/'front.png'
            if not account and front.is_file():
                with Image.open(front) as reference:
                    content.append(_picture(reference,size=(420,700)))
        content.extend(_face_evidence(movie,work_dir))
        strip=Path(work_dir)/'presenter_lips_review.jpg'
        if strip.is_file():
            with Image.open(strip) as image:
                content.append(_picture(image))
        edge_sheet=Path(work_dir)/'presenter_edge_review.jpg'
        if edge_sheet.is_file():
            content.append({'type':'input_text','text':'以下是人物抠像边缘复核。检查发尖外的杂块、衣服外轮廓连续白边、指尖完整性；对浅深底下的边缘与实际成片放大区域分别判断。'})
            with Image.open(edge_sheet) as image:
                content.append(_picture(image,size=(1560,1560)))
    content.extend(_diagram_evidence(movie,work_dir))
    if account and account.get('preset')=='torqlyncars':
        content.extend(_numeric_reveal_evidence(movie,work_dir))
    for a in range(0,len(times),6):
        subset=times[a:a+6]
        cols=min(3,len(subset))
        sheet=Image.new('RGB',(cols*312,math.ceil(len(subset)/cols)*580),'#181c20')
        draw=ImageDraw.Draw(sheet)
        for i,t in enumerate(subset):
            raw=subprocess.check_output([media_tool('ffmpeg'),'-nostdin','-v','error','-ss',f'{t:.6f}',
                                        '-i',str(path),'-frames:v','1','-vf','scale=306:544:force_original_aspect_ratio=decrease',
                                        '-c:v','mjpeg','-f','image2pipe','-'])
            with Image.open(io.BytesIO(raw)) as image:
                x,y=(i%cols)*312,(i//cols)*580
                sheet.paste(image,(x+(312-image.width)//2,y+23))
                draw.text((x+12,y+4),f'{t:06.2f} s',fill='white')
        content.append({'type':'input_text','text':'以下是按时间顺序排列的待审成片采样。'})
        content.append(_picture(sheet,size=sheet.size))
    def valid(obj):
        if obj['verdict'] not in ('pass','revise') or bool(obj['issues'])!=(obj['verdict']=='revise'):
            raise ValueError('审片结论与修改单不符')
        if not isinstance(obj.get('summary'),str) or not obj['summary'].strip():
            raise ValueError('缺少可见证据摘要')
        for issue in obj['issues']:
            if not (0<=issue['time_s']<=duration+.02 and issue['observation'].strip() and issue['action'].strip()):
                raise ValueError('问题时间或修改建议无效')
    return _model_call(work_dir,'review',content,REVIEW,valid,3800,account=account)
