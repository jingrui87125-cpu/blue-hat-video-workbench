"""Prepare a reusable, identity-conditioned three-beat performance for a workbench project."""
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile

from PIL import Image, ImageOps

from file_lock import file_lock
from visual_provider import atomic_json, cached_generation, file_hash, signature, DEFAULT_VIDEO_MODEL
from toookens_media import provider as image_provider


SHEET_PROMPT = """Create a clean character expression model sheet for the EXACT single illustrated host in the reference.
Six evenly sized head-and-shoulders views, two rows and three columns: neutral speaking, warm smile,
enthusiastic open-mouth emphasis, curious raised eyebrows, surprised, confident agreement.
Keep face geometry, hair, hat, outfit, color palette, outlines and age identical in every view.
Front view, both eyes and mouth clearly readable, plain off-white background. No text, labels, scenery or props."""

PERFORMANCE_PROMPT = """图1是唯一人物身份与全身站位参考。图2只参考同一人物的表情与手势。输出单人固定机位9秒连续表演。
头顶、双手和鞋始终完整入画；面对观众，足底牢牢停在图1位置，所有动作沿用图1的人物大小、服饰、画法和比例。
背景从头到尾纯色绿幕 #00FF00，光照均匀，无阴影、文字、道具及第二个人。自然活泼的汽车讲解员维持目光交流。
0–3秒：嘴巴在动、正在说话，双手自然摆放讲解，眨眼和轻呼吸。
3–6秒：自信点头、双手打开，嘴巴保持说话状态。
6–9秒：切换成单手向上指引，做引导手势，嘴巴保持说话状态，另一只手自然放松。
用人物原画的嘴角和口腔自然讲述，短促换气时自然收嘴，避免一张嘴等距反复开合。手势出手干脆，落点留一瞬，手臂自然收回再衔接下一动作。每个三秒段开始、结束时回到相近的自然站姿。手、眼、眉、嘴随动作自然过渡；同一个长镜头，脚不走动，镜头无推拉、平移、切换。
只出现图1中的一个全身人物；表情集绝不作为拼贴或第二角色出现。"""


def _write_image(path, image):
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.png', delete=False) as f:
        image.save(f, format='PNG')
    os.replace(f.name,path)


def _figure_one(front, target):
    from presenter_chroma import clean_alpha_contour
    with Image.open(front) as src:
        figure=clean_alpha_contour(src,inset=False)
    bounds=figure.getchannel('A').getbbox()
    if not bounds:
        raise ValueError('IP 正面图中未见人物。')
    figure=ImageOps.contain(figure.crop(bounds),(602,1048),Image.Resampling.LANCZOS)
    stage=Image.new('RGBA',(720,1280),'#00ff00')
    stage.alpha_composite(figure,((720-figure.width)//2,1160-figure.height))
    _write_image(target,stage.convert('RGB'))


def _expression_sheet(images, target):
    if len(images)==1:
        with Image.open(images[0]) as im:
            _write_image(target,ImageOps.exif_transpose(im).convert('RGBA'))
        return
    strips=[]
    for path in images:
        with Image.open(path) as im:
            frame=ImageOps.exif_transpose(im).convert('RGB')
            if frame.width < 2.2*frame.height:
                break
            strips.append(ImageOps.contain(frame,(1500,540),Image.Resampling.LANCZOS))
    if len(strips)==len(images):
        canvas=Image.new('RGB',(max(x.width for x in strips),sum(x.height for x in strips)),'#ffffff')
        y=0
        for piece in strips:
            canvas.paste(piece,((canvas.width-piece.width)//2,y))
            y+=piece.height
        _write_image(target,canvas)
        return
    cols=math.ceil(math.sqrt(len(images))); rows=math.ceil(len(images)/cols)
    side=max(112,min(420,1920//max(cols,rows)))
    canvas=Image.new('RGB',(cols*side,rows*side),'#f7f6f2')
    for i,path in enumerate(images):
        with Image.open(path) as im:
            cell=ImageOps.contain(ImageOps.exif_transpose(im).convert('RGBA'),(side-8,side-8),Image.Resampling.LANCZOS)
        canvas.paste(cell,((i%cols)*side+(side-cell.width)//2,(i//cols)*side+(side-cell.height)//2),cell)
    _write_image(target,canvas)


def _stage_receipt(job, project_id, role):
    owner=job/'owner.json'
    if not owner.is_file():
        atomic_json(owner,{'project':project_id})
    own=json.loads(owner.read_text())['project']==project_id
    line={'role':role,'owner_project':own,'accounting':'本项目请求' if own else '复用素材库'}
    receipts=sorted(job.rglob('job.json'),key=lambda p:p.stat().st_mtime)
    if receipts:
        entry=json.loads(receipts[-1].read_text(encoding='utf-8-sig'))
        line.update({k:entry[k] for k in ('provider','model','state','task_id','submit_id','request_id','error',
                    'estimated_amount','settled_amount','currency','settled_currency','settled_credits','cost_source') if k in entry})
    if not own:
        line.update(project_increment_cny='0',project_increment_credits=0)
    return line


def _finished_stage(job, project_id, role, previous, had_media):
    current=_stage_receipt(job,project_id,role)
    same_request=any(previous.get(key) and previous[key]==current.get(key)
                     for key in ('submit_id','task_id','request_id'))
    if had_media or same_request or not current['owner_project']:
        current.update(reused_request=True,run_increment_cny='0',run_increment_credits=0)
    return current


def _copy_portable(source, target):
    target.parent.mkdir(parents=True,exist_ok=True)
    if target.is_file() and file_hash(source)==file_hash(target):
        return
    with tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as sink, Path(source).open('rb') as stream:
        shutil.copyfileobj(stream,sink)
    os.replace(sink.name,target)


# Five adjacent gestures form one camera take. Each group moves from a neutral pose
# through different discourse intents and ends near neutral for the next transition.
ACTION_GROUPS = (
    (('inspect','歪头观察，掌心托起再指向掌心'),
     ('compare','向左和右轮流摊手比较两个选择'),
     ('explain','一手摊开，另一手用手指分两步解释'),
     ('celebrate','赞同地点头，再在胸前轻握拳强调'),
     ('invite','手掌向观众打开，挑眉等待回应')),
    (('explain','食指在空中轻描弧线，另一手停在腰侧'),
     ('invite','带着询问的微笑，将一只手轻伸向观众'),
     ('celebrate','双手略抬，露出惊喜神情再轻点头'),
     ('inspect','略向前倾，眯眼观察后举指指出关键'),
     ('compare','两手在不同高度依次比划，视线随手切换')),
    (('compare','先示意近处，再将手拉开比划差距'),
     ('inspect','抬手示意稍等，再仔细看向指尖'),
     ('invite','先用拇指轻指自己，再掌心向外邀请'),
     ('explain','一手竖起食指，另一手掌侧向配合讲解'),
     ('celebrate','轻握拳上举，微笑展开手掌恢复讲解')),
)

INTENT_WORDS = {
    'invite':r'\b(?:would you|will you|your pick|comment|choose|what do you|what would)\b',
    'compare':r'\b(?:than|instead|versus|but|difference|compared|whereas|either)\b',
    'inspect':r'\b(?:check|look|see|detail|hear|notice|closer|inside|tread|inspect)\b',
    'celebrate':r'\b(?:power|impressive|love|faster|great|awesome|fun|exciting|gain)\b',
}


def _intent(words, beat):
    line=' '.join(w.get('spoken') or w.get('word') or w.get('text','')
                  for w in words if beat*3 <= w['start'] < (beat+1)*3).lower()
    return next((intent for intent, pattern in INTENT_WORDS.items() if re.search(pattern,line)), 'explain')


def _uploaded_actions(request,work):
    clips=[]
    for i,item in enumerate(request.get('additional',[])):
        source=Path(item['path'])
        key='extra_'+item['intent']+'_'+str(i+1)
        dest=work.parent/'媒体'/'人物表演'/(key+source.suffix.lower())
        _copy_portable(source,dest)
        clips.append({'key':key,'path':str(dest.resolve()),'offset':0,'intent':item['intent']})
    return clips


def _plan(words,beats,clips):
    # Prefer the least recently seen suitable performance; let every new gesture
    # appear before reusing that same gesture once again.
    last={}
    uses={}
    result=[]
    for i in range(3,beats):
        semantic=_intent(words,i)
        previous=result[-1]['key'] if result and result[-1]['start_frame']==(i-1)*90 else None
        choices=[c for c in clips if c['key']!=previous]
        if not choices:
            continue
        selected=min(choices,key=lambda c:(uses.get(c['key'],0),c['intent']!=semantic,last.get(c['key'],-1)))
        key=selected['key']
        result.append({'start_frame':i*90,'key':key})
        last[key]=i
        uses[key]=uses.get(key,0)+1
    return result


def _bank_prompt(actions):
    directions='\n'.join(f'{i*3}–{(i+1)*3}秒：{action}，保持说话。' for i,(_,action) in enumerate(actions))
    return (f'图1是唯一人物身份和全身站位参考，图2提供同一人物的表情与手势。制作{max(4,3*len(actions))}秒连续讲解。'
        '机位、比例、衣服和足底位置固定，头顶、双手和鞋均完整入画；单人全身，纯色均匀绿幕 #00FF00。'
        '汽车讲解员语流轻快，保留角色原画嘴和下颌，连贯说话，短暂停顿自然收口。手势起落干脆，每次强调后放松，拍尾顺势回到与下一拍相近的站姿。'
        '保持图1原有手指、线条和衣帽造型。无摄影机运动、阴影、字幕、水印、道具或附加图形。\n'+directions)


def _take_job(identity, hashes, prompt, beats):
    model=os.environ.get('DREAMINA_VIDEO_MODEL') or DEFAULT_VIDEO_MODEL
    flags=['--model_version='+model,'--ratio=9:16','--video_resolution=720p','--duration='+str(max(4,3*beats))]
    key=signature([3,*hashes,prompt,flags])[:24]
    return identity/('动作_'+key),flags


def _generate_take(identity, references, hashes, prompt, beats, project_id, role, report, save):
    from presenter_chroma import MATTE_VERSION, key_performance
    job,flags=_take_job(identity,hashes,prompt,beats)
    job.mkdir(parents=True,exist_ok=True)
    alpha=job/('表演_透明_'+MATTE_VERSION+'.mov')
    with file_lock(job/'stage.lock'):
        previous=_stage_receipt(job,project_id,role)
        had_media=alpha.is_file()
        try:
            if not had_media:
                print('正在准备'+role+'。',flush=True)
                raw=cached_generation(job,'multimodal2video',prompt,flags,references)
                quality=key_performance(raw,alpha,beats=beats)
                atomic_json(job/'绿幕检测.json',quality)
        finally:
            report['stages'].append(_finished_stage(job,project_id,role,previous,had_media))
            save()
    return alpha


def _cached_prefix(identity,hashes,actions,needed):
    # A shorter episode can use the first beats of an existing longer take.
    # A longer episode can likewise keep a paid prefix and commission only the rest.
    for count in range(len(actions),0,-1):
        job,_=_take_job(identity,hashes,_bank_prompt(actions[:count]),count)
        if any(job.glob('表演_透明*.mov')):
            return count
        for ledger in job.glob('.dreamina/*/job.json'):
            saved=json.loads(ledger.read_text(encoding='utf-8-sig'))
            if saved.get('file') and (ledger.parent/saved['file']).is_file():
                return count
            if saved.get('state') in ('pending','submitting'):
                return count
    return min(len(actions),needed)


def _available_beats(source):
    import subprocess
    from shotcut import media_tool
    info=json.loads(subprocess.check_output([media_tool('ffprobe'),'-v','error','-select_streams','v:0',
              '-show_entries','stream=duration:format=duration','-of','json',str(source)]))
    duration=info['streams'][0].get('duration') or info['format']['duration']
    return int((float(duration)+.04)//3)


def prepare_performance(request, work, words=()):
    """Upload wins over generation. Paid stages have separate shared locks and receipts."""
    work=Path(work)
    receipt=work/'presenter_provider.json'
    report={'mode':request['mode'],'state':'preparing','stages':[]}
    def save():
        atomic_json(receipt,report)
    beat_count=math.ceil(max((w['end'] for w in words),default=0)/3)
    def result(path,chroma,clips):
        target=work.parent/'媒体'/'人物表演'/('三拍动作'+Path(path).suffix.lower())
        _copy_portable(path,target)
        if request.get('approved_master') and not request.get('uploaded'):
            approved=Path(request['approved_master']).resolve(strict=True)
            if _available_beats(approved)<3:
                raise ValueError('监制返修的主动作未覆盖原有三拍。')
            target=work.parent/'媒体'/'人物表演'/('监制核准三拍'+approved.suffix.lower())
            _copy_portable(approved,target)
            report['approved_master']=str(target.relative_to(work.parent))
        if chroma=='auto' and beat_count>3:
            for beat in range(3,min(beat_count,_available_beats(target))):
                clips.append({'key':f'uploaded_{beat+1}','path':str(target.resolve()),'offset':beat*3,'intent':'explain'})
        optional={}
        if clips:
            optional={'additional_clips':clips,'beat_plan':_plan(words,beat_count,clips)}
        report.update(state='ready',media=target.relative_to(work.parent).as_posix(),
                      additional_actions=len(optional.get('additional_clips',[])))
        save()
        return {'path':str(target.resolve()),'beat_seconds':3,'chroma':chroma,**optional}
    save()
    try:
        if request.get('uploaded'):
            report.update(mode='uploaded',project_increment_cny='0',project_increment_credits=0)
            return result(Path(request['uploaded']),'auto',_uploaded_actions(request,work))
        if request['mode']=='local':
            report.update(state='ready',project_increment_cny='0',project_increment_credits=0)
            save()
            return None
        front=Path(request['front'])
        faces=[Path(p) for p in request.get('expressions',[])]
        library=Path(request['library'])
        identity=library/('IP_'+file_hash(front)[:24]);identity.mkdir(parents=True,exist_ok=True)
        figure=identity/'图1.png'
        with file_lock(identity/'figure.lock'):
            if not figure.exists():
                _figure_one(front,figure)
        generator=image_provider() if not faces else 'uploaded'
        face_key=signature([4,generator,SHEET_PROMPT,os.environ.get('TOOOKENS_IMAGE_MODEL','gpt-image-2'),
                            [file_hash(p) for p in faces]])[:24]
        sheet_job=identity/('表情_'+face_key);sheet_job.mkdir(parents=True,exist_ok=True)
        sheet=sheet_job/'图2.png'
        with file_lock(sheet_job/'stage.lock'):
            if faces:
                if not sheet.is_file():
                    _expression_sheet(faces,sheet)
                report['stages'].append({'role':'表情集','provider':'上传','state':'ready',
                                       'project_increment_cny':'0','project_increment_credits':0})
            else:
                previous=_stage_receipt(sheet_job,request['project_id'],'表情集')
                had_media=sheet.is_file()
                try:
                    if not had_media:
                        print('正在按 IP 正面图生成同身份表情集。',flush=True)
                        generated=cached_generation(sheet_job,'image2image',SHEET_PROMPT,['--ratio=1:1'],figure)
                        _expression_sheet([generated],sheet)
                finally:
                    report['stages'].append(_finished_stage(sheet_job,request['project_id'],'表情集',previous,had_media))
                    save()
        references=[figure,sheet]
        hashes=[file_hash(p) for p in references]
        clips=_uploaded_actions(request,work)
        alpha=_generate_take(identity,references,hashes,PERFORMANCE_PROMPT,3,request['project_id'],'双图动作',report,save)
        needed=max(0,beat_count-3-len(clips))
        for group_index,group in enumerate(ACTION_GROUPS,1):
            if not needed:
                break
            start=0
            with file_lock(identity/f'续演_{group_index}.lock'):
                while start<len(group) and needed:
                    count=_cached_prefix(identity,hashes,group[start:],needed)
                    actions=group[start:start+count]
                    role=f'双图续演 {group_index}.{start+1}'
                    take=_generate_take(identity,references,hashes,_bank_prompt(actions),count,request['project_id'],role,report,save)
                    target=work.parent/'媒体'/'人物表演'/(role+'.mov')
                    _copy_portable(take,target)
                    for i,(intent,_) in enumerate(actions[:needed]):
                        clips.append({'key':f'gesture_{group_index}_{start+i+1}','path':str(target.resolve()),
                                      'offset':3*i,'intent':intent})
                    needed-=min(needed,count)
                    start+=count
        return result(alpha,'alpha',clips)
    except Exception as exc:
        report.update(state='failed',error=str(exc)[:800])
        save()
        raise
