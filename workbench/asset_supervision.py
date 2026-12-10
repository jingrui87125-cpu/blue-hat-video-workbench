"""Director's pre-edit inspection of the actual material supplied to an episode."""
import io
import json
import subprocess
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageOps
import director
from shotcut import media_tool

ASSET_TASK = """你是本期导演兼素材监制，当前阶段在剪辑之前。根据编号在实物画面中识别主车年款和硬顶轮廓、造型统一、部件类别、卡片可读性、IP身份与衣帽双手完整、明显漏抠和背景杂块。新人物始终遵从本期提供的IP图，原提案的人物颜色名不作约束。人物自然讲述即可，使用即梦原嘴，不检查逐字咬音。采样时刻以外的动作、声音和未知的机械型号不能凭图断言。只有明确实物错误才退回该编号，并写出具体制作动作；留待合成处理的文字、大小、动效和可选优化另列 notes。"""
ISSUE = director.object_schema({'asset_id':director.TEXT,'problem':director.TEXT,'fix':director.TEXT})
SCHEMA=director.object_schema({'summary':director.TEXT,'issues':{'type':'array','items':ISSUE},'notes':{'type':'array','items':director.TEXT}})

def sampled(path):
    path=Path(path)
    try:
        with Image.open(path) as image:
            return [image.convert('RGBA')]
    except (OSError,ValueError):
        output=subprocess.check_output([media_tool('ffprobe'),'-v','error','-show_entries','format=duration','-of','json',str(path)])
        duration=float(json.loads(output)['format']['duration'])
        frames=[]
        for fraction in (.18,.51,.82):
            output=subprocess.check_output([media_tool('ffmpeg'),'-nostdin','-v','error','-ss',str(duration*fraction),'-i',str(path),'-frames:v','1','-vf','scale=550:430:force_original_aspect_ratio=decrease','-c:v','png','-f','image2pipe','-'])
            frames.append(Image.open(io.BytesIO(output)).convert('RGBA'))
        return frames

def inspect(work, label, items, context, *, account=None):
    ids={k for k,_,_ in items}
    if not items:
        return {'summary':'','issues':[],'notes':[]}
    content=[{'type':'input_text','text':context}]
    if account:
        content.extend(director._project_references(account, ()))
    cols=2
    rows=(len(items)+cols-1)//cols
    sheet=Image.new('RGB',(cols*514,rows*220),'#e7e6e2')
    draw=ImageDraw.Draw(sheet)
    for i,(key,filepath,brief) in enumerate(items):
        frames=sampled(filepath)
        left=i%cols*514;top=i//cols*220
        draw.text((left+8,top+4),key,fill='#101418')
        width=500//len(frames)
        for j,frame in enumerate(frames):
            thumb=ImageOps.contain(frame,(width,187),Image.Resampling.LANCZOS)
            sheet.paste(thumb,(left+6+j*width+(width-thumb.width)//2,top+24+(187-thumb.height)//2),thumb)
        content.append({'type':'input_text','text':key+' '+brief})
    folder=Path(work)/'director';folder.mkdir(exist_ok=True,parents=True)
    sheet.save(folder/(label+'.jpg'),quality=94)
    content.append(director._picture(sheet,size=sheet.size))
    project=Path(work).parent.parent
    approved_car=project/'preview_assets/opening.png'
    reference_ip=project/'preview_assets/front.png'
    if approved_car.is_file():
        for key,path,brief in items:
            if Path(path).suffix.lower()=='.mp4' and brief.endswith('[实景视频]'):
                content.append({'type':'input_text','text':key+' 的新片中点放大图及本期核准车辆参考。请比对车身结构、座舱和车顶，不能以角度不同或缩图看不清作出型号错误结论。'})
                content.append(director._picture(sampled(path)[1]))
                with Image.open(approved_car) as frame:
                    content.append(director._picture(frame))
    if not account and reference_ip.is_file() and any(key.startswith('IP') for key,_,_ in items):
        content.append({'type':'input_text','text':'本期人物正面核准参考。'})
        with Image.open(reference_ip) as frame:
            content.append(director._picture(frame))

    def validate(result):
        if any(i['asset_id'] not in ids for i in result['issues']):
            raise ValueError('监制返回的素材编号不在本轮样张中。')
    return director._model_call(work,'asset_'+label,content,SCHEMA,validate,3500,account=account)

def production_assets(work,index,performance,context,*,account=None):
    manifest=Path(index)
    items=[];seen=set()
    for scene in json.loads(manifest.read_text(encoding='utf-8-sig'))['scenes']:
        for cue in scene['cues']:
            for name in [cue['path'],*[x['path'] for x in cue.get('parts',[])]]:
                if name in seen:continue
                detail=''
                if cue.get("style_reference") and cue.get("badge_copy"):
                    detail="；本期蓝帽牌面只允许以下内容，请核对数字、单位、测量口径和条件，有额外旧数值或品牌请指出："+" / ".join(cue["badge_copy"])
                seen.add(name);items.append(('A'+str(len(items)+1).zfill(2),manifest.parent/name,'镜头 '+str(scene['row'])+' / '+str(cue.get('anchor',''))+' / '+name+detail+(' [实景视频]' if cue.get('kind')=='full' and Path(name).suffix.lower()=='.mp4' else '')))
    if performance:
        clips=[('IP01',performance['path'],'本期人物主表演；黑色针织帽与酒红连帽衫以本期图为准' if not account and '针织帽' in context else '本期人物主表演'),*[(f'IP{i+2:02d}',p,'本期人物补充动作') for i,p in enumerate(dict.fromkeys(c['path'] for c in performance.get('additional_clips',[]))) if p!=performance.get('path')]]
        items.extend(clips)
    reports=[inspect(work,'batch_'+str(i//8+1).zfill(2),items[i:i+8],context,account=account) for i in range(0,len(items),8)]
    summary={'assets':[{'id':k,'file':str(p),'brief':b} for k,p,b in items],'reports':reports,'issues':[v for row in reports for v in row['issues']]}
    director._save(Path(work)/'director'/'素材监制.json',summary)
    return summary

