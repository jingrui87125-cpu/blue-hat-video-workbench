"""Render a confirmed local workbench project with the series production engine."""
import argparse
import filecmp
import hashlib
import json
import os
import sys
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from PIL import Image
from align_words import align, exact_timestamps, tokens
from import_script import read_script
from shotcut import media_tool

ROOT = Path(__file__).resolve().parent


def local_voice(work, script):
    """Reuse only an aligned, 1.20× WAV whose source matches this ledger and narration."""
    if not work:
        return None, None
    work=Path(work)
    if not all((work/name).is_file() for name in ('script.json','production.json','words.json')):
        return None,None
    prior=json.loads((work/'script.json').read_text(encoding='utf-8'))
    if [s['narration'] for s in prior['scenes']] != [s['narration'] for s in script['scenes']]:
        return None,None
    state=json.loads((work/'production.json').read_text(encoding='utf-8'))
    if state.get('narration_rate')!=1.2 or not state.get('voice'):
        return None,None
    voice=work.parent/'媒体'/'口播'/f"narration_1.20x_{state['voice'][:16]}.wav"
    stamps=work/'words.json'
    old=json.loads(stamps.read_text(encoding='utf-8'))
    if not voice.is_file() or not exact_timestamps(tokens(script),old):
        return None,None
    return voice,stamps


def bundled_media(script):
    """Match recordings by narration and footage by the entire parsed storyboard."""
    voice = timing = visuals = None
    narration = [scene['narration'] for scene in script['scenes']]
    for brief in sorted((ROOT / 'trial-kits').glob('*/brief.docx')):
        try:
            reference = read_script(brief)
        except (OSError, ValueError, BadZipFile, ParseError):
            continue
        if [scene['narration'] for scene in reference['scenes']] != narration:
            continue
        kit = brief.parent
        index = kit / 'visuals' / 'assets.json'
        # Editors can rename the uploaded document without changing the project brief.
        if not visuals and index.is_file() and {**script, 'source_file': brief.name} == reference:
            visuals = index
        recording, stamps = kit / 'voice.mp3', kit / 'words.json'
        if not voice and recording.is_file() and stamps.is_file():
            try:
                # Without an audio fallback align() accepts only exact, ordered and valid word times.
                align(script, audio=None, timestamps=stamps)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
                continue
            voice, timing = recording, stamps
        if voice and visuals:
            break
    return voice, timing, visuals


def production_media(project, inputs, assets, script):
    if inputs.get('fresh_media') or inputs.get('account_preset'):
        audio = (project / inputs['audio']).resolve(strict=True) if inputs.get('audio') else None
        timing = (project / inputs['timestamps']).resolve(strict=True) if inputs.get('timestamps') else None
        index=project/'production'/'媒体'/'本期画面'/'assets.json'
        return audio, timing, index if index.is_file() else None
    kit_voice, kit_timing, kit_visuals = bundled_media(script)
    visuals = assets.get('visual_manifest')
    if kit_visuals and not (visuals and Path(visuals).is_file()):
        visuals = kit_visuals
    if inputs.get('audio'):
        audio = (project / inputs['audio']).resolve(strict=True)
        timing = (project / inputs['timestamps']).resolve(strict=True) if inputs.get('timestamps') else None
        if not timing and kit_voice and filecmp.cmp(audio, kit_voice, shallow=False):
            timing = kit_timing
    else:
        audio, timing = local_voice(assets.get('existing_work'), script)
        if not audio and not (project / 'production' / '媒体' / '口播' / 'narration.mp3').is_file():
            audio, timing = kit_voice, kit_timing
    return audio, timing, visuals


def cropped_mouth_box(original, prepared, rect):
    if rect is None:
        return None
    with Image.open(prepared) as image:
        crop = image.info.get('upload_crop')
    if not crop:
        # Existing workbench previews can precede crop metadata.
        from workbench_preview import prepare_cutout
        prepare_cutout(original, prepared)
        with Image.open(prepared) as image:
            crop = image.info['upload_crop']
    w, h, l, t, r, b = json.loads(crop)
    x0, y0, x1, y1 = rect
    x0, y0 = max(l, x0*w), max(t, y0*h)
    x1, y1 = min(r, x1*w), min(b, y1*h)
    if min(x1-x0, y1-y0) < 2:
        raise ValueError(f'{original.name} 的嘴部框位于人物外或太小，请重新框选。')
    return [round(v, 12) for v in ((x0-l)/(r-l), (y0-t)/(b-t), (x1-l)/(r-l), (y1-t)/(b-t))]


def alternate_figures(project, inputs, prepared_front, *, with_mouth_boxes=False):
    from workbench_preview import prepare_cutout
    choices=[prepared_front]
    # Uploaded or generated performances carry their own face and body. Only still-image
    # animation uses calibrated mouth boxes or builds synthetic poses from the references.
    if inputs.get('performance_video') or inputs.get('performance_mode','dreamina')!='local':
        return (choices, [None]) if with_mouth_boxes else choices
    annotations = inputs.get('mouth_boxes', {})
    front = inputs['front']
    boxes = [cropped_mouth_box(project/front, prepared_front, annotations.get(front))]
    with Image.open(prepared_front) as im:
        ratio=im.width/im.height
    target=project/'production'/'work'/'人物立绘'
    for field in ('poses','expressions'):
        for i,value in enumerate(inputs.get(field,[])):
            original=project/value
            out=prepare_cutout(original,target/f'{field}_{i}.png')
            with Image.open(out) as im:
                # Face sheets and multi-pose sheets remain references; a whole pose must
                # have proportions consistent with the approved front image.
                compatible=.48*ratio <= im.width/im.height <= min(1.3,ratio*1.75)
                if compatible and im.getchannel('A').getextrema()[0]==0:
                    # A complete vertical transparent gutter separates columns on a sheet.
                    cols=im.getchannel('A').point(lambda x:255 if x>=40 else 0).resize((im.width,1),Image.Resampling.BOX)
                    longest=run=0
                    visible=cols.getbbox()
                    samples=cols.crop(visible).tobytes() if visible else ()
                    for level in samples:
                        run=0 if level else run+1
                        longest=max(longest,run)
                    compatible=longest < max(4,im.width*.055)
                if compatible and field=='expressions':
                    # Broad, square head-only expression files aren't body poses.
                    compatible = im.height>=im.width*1.35
                if compatible:
                    choices.append(out)
                    boxes.append(cropped_mouth_box(original, out, annotations.get(value)))
                else:
                    print(f'IP 参考资料已保留（未编入全身人物轨）：{original.name}',flush=True)
    return (choices, boxes) if with_mouth_boxes else choices


def produce(project, *, prepare_only=False, director_enabled=False):
    from eleven_browser import CLI
    from run import run
    project=Path(project).resolve(strict=True)
    inputs=json.loads((project/'manifest.json').read_text(encoding='utf-8'))
    ready_file=project/'preview_assets.json'
    if not ready_file.is_file():
        raise ValueError('请先生成并确认首镜预览。')
    assets=json.loads(ready_file.read_text(encoding='utf-8'))
    if not assets.get('ready'):
        raise ValueError('首镜仍有待补素材。请补齐并重新预览，然后制作成片。')
    media_tool('ffmpeg')
    media_tool('ffprobe')
    if not prepare_only:
        media_tool('melt')
    task=project/'production'
    brief=(project/inputs['brief']).resolve(strict=True)
    script=read_script(brief)
    if inputs.get('account_preset')=='torqlyncars':
        from red_skyler import project_voice
        _,_,index=production_media(project,{**inputs,'audio':None,'timestamps':None},assets,script)
        audio,timing=project_voice(script,project)
    else:
        audio, timing, index = production_media(project, inputs, assets, script)
    offline_voice = os.environ.get('WORKBENCH_LOCAL_VOICE')
    if not audio and offline_voice:
        from local_narration import synthesize_with_timing
        audio, timing = synthesize_with_timing(project, script, offline_voice)
    if not audio and not (task/'媒体/口播/narration.mp3').is_file() and not CLI.is_file():
        raise RuntimeError('新口播需要 Tabbit CLI 和已登录 ElevenLabs 的浏览器。请安装并配置 TABBIT_CLI，或在工作台上传完整英文口播。')
    settings={'fresh_media': bool(inputs.get('fresh_media')), 'account_preset': inputs.get('account_preset'),
              'caption_case': (inputs.get('account_style') or {}).get('caption_case','upper')}
    for name in ('vehicle','emblem','front','background'):
        settings[name]=(project/assets[name]).resolve(strict=True) if assets.get(name) else None
    if inputs.get('account_preset'):
        from director import account_snapshot
        settings['director_account']=account_snapshot(inputs,settings['front'])
    settings['opening_mode']=assets.get('mode','front_45')
    if inputs.get('account_preset') in ('revlmp','torqlyncars'):
        from blue_generation import for_project
        blue=for_project(project)
        if blue:
            settings.update(account_preset=inputs.get("account_preset"),style_reference_project=str(project),opening_style_category=assets.get('opening_style_category'),
                            opening_style_source=assets.get('opening_style_source'))
    settings['first_has_title']=bool(assets.get('title'))
    for name in ('subtitle_font_path','title_font_path'):
        settings[name]=(project/inputs[name]).resolve(strict=True) if inputs.get(name) else None
    settings['subtitle_font_path']=settings['subtitle_font_path'] or ROOT/'assets/template/RobotoCondensed-Black.ttf'
    settings['subtitle_size']=int(inputs.get('subtitle_size',110))
    settings['title_size']=int(inputs.get('title_size',108))
    settings['series_title']=settings['title_font_path'] is None and settings['title_size']==108
    settings['portraits'], settings['mouth_boxes'] = alternate_figures(
        project, inputs, settings['front'], with_mouth_boxes=True)
    settings['performance_request']={
        'mode':inputs.get('performance_mode','dreamina'),'project_id':project.name,
        'uploaded':str((project/inputs['performance_video']).resolve(strict=True)) if inputs.get('performance_video') else None,
        'front':str(settings['front']),'expressions':[str((project/p).resolve(strict=True)) for p in [*inputs.get('expressions',[]),*(inputs.get('poses',[]) if settings['fresh_media'] else [])]],
        'additional':[
            {'path':str((project/p).resolve(strict=True)),'intent':role}
            for p,role in zip(inputs.get('action_clips',[]),inputs.get('action_roles',[]),strict=True)],
        'library':str((project/'production'/'媒体'/'人物生成' if settings['fresh_media'] else project.parent/'.人物动作库')),
    }
    digest=hashlib.sha256(json.dumps(inputs,sort_keys=True,ensure_ascii=False).encode())
    if inputs.get('account_preset') and not settings['fresh_media']:
        from account_presets import _root
        settings['performance_request']['library'] = str(_root(project.parent, inputs['account_preset']) / '.人物动作库')
    for source in [*settings['portraits'],*(settings[k] for k in ('vehicle','emblem','background','subtitle_font_path','title_font_path') if settings[k])]:
        digest.update(source.read_bytes())
    request=settings['performance_request']
    approved=inputs.get('approved_performance')
    if approved and settings['fresh_media']:
        request['approved_master']=str((project/approved).resolve(strict=True))
        from visual_provider import file_hash
        digest.update(file_hash(request['approved_master']).encode())
    for source in [*request['expressions'],request['uploaded'],*(clip['path'] for clip in request['additional'])]:
        if source:
            from visual_provider import file_hash
            digest.update(file_hash(source).encode())
    if settings.get("style_reference_project"):
        digest.update(blue.key.encode("ascii"))
    settings['signature']=digest.hexdigest()
    if audio:
        print('使用与本表英文口播相符的本地音频。',flush=True)
    if index:
        print('使用与本表分镜相符的本地画面清单。',flush=True)
    try:
        return run(brief,task,visuals=index,audio=audio,timestamps=timing,prepare_only=prepare_only,
                   presentation=settings,director_enabled=director_enabled)
    except BlockingIOError as exc:
        raise RuntimeError('该项目正在制作，请等待当前任务完成。') from exc
    except FileNotFoundError as exc:
        if exc.filename and 'dreamina' in str(exc.filename).casefold():
            raise RuntimeError('此分镜需要新实景视频。请安装并登录即梦 CLI，或提供已有实景素材。') from exc
        raise


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project',type=Path)
    parser.add_argument('--prepare-only',action='store_true')
    parser.add_argument('--director',action='store_true',help='在素材制作前规划分镜，导出后由导演审片')
    args=parser.parse_args()
    try:
        print(produce(args.project,prepare_only=args.prepare_only,director_enabled=args.director),flush=True)
    except Exception as exc:
        print('制作中断：'+str(exc),file=sys.stderr,flush=True)
        sys.exit(1)
