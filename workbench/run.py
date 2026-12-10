#!/usr/bin/env python3
"""Build a vertical car episode from a bilingual storyboard on this Mac."""
import argparse,hashlib,json,os,sys,subprocess,tempfile
from pathlib import Path
from import_script import read_script,write_script
from file_lock import file_lock
import director
from eleven_browser import speak
from align_words import align_file
from visual_provider import VEHICLE_STYLE, ensure_visuals
from editor import assemble
from motion_edit import apply_motion
from spacing_layout import balance_layout
from frame_guides import GUIDES_VERSION
from shotcut import media_tool,render_video

NARRATION_RATE=1.20
PACE_TAG=f'social-video-pipeline:narration-atempo={NARRATION_RATE:.2f}'
RED_PACE_POLICY='torqlyncars-skyler-original-to-1.20-v1'

def prepare_narration(source,folder,source_hash,*,require_original=False):
    """Return the edit-ready voice and the time ratio from the supplied recording."""
    comment=subprocess.check_output([
        media_tool('ffprobe'),'-v','error','-show_entries','format_tags=comment',
        '-of','default=noprint_wrappers=1:nokey=1',str(source)],text=True).strip()
    if require_original and comment.startswith('social-video-pipeline:narration-atempo='):
        raise ValueError('红帽需要原始 Skyler 录音及其官方时码。此输入已带变速标记，不能当作原始口播重复处理。')
    if comment==PACE_TAG:
        return source,1.0
    folder.mkdir(parents=True,exist_ok=True)
    output=folder/f'narration_{NARRATION_RATE:.2f}x_{source_hash[:16]}.wav'
    with tempfile.TemporaryDirectory(dir=folder) as staging:
        temp=Path(staging)/'voice.wav'
        subprocess.run([
            media_tool('ffmpeg'),'-nostdin','-v','error','-i',str(source),'-map','0:a:0',
            '-map_metadata','-1','-af',f'aresample=48000,atempo={NARRATION_RATE}',
            '-c:a','pcm_s24le','-metadata',f'comment={PACE_TAG}',str(temp)],check=True)
        os.replace(temp,output)
    return output,NARRATION_RATE

def account_voice_rate(presentation):
    # All current accounts target a 1.20x timeline, while Skyler's source stays untouched.
    return NARRATION_RATE

def is_red_preset(presentation):
    p=presentation or {}
    return p.get('account_preset')=='torqlyncars' or (p.get('director_account') or {}).get('preset')=='torqlyncars'

def digest(path):
    obj=hashlib.sha256()
    with Path(path).open('rb') as f:
        for buf in iter(lambda:f.read(1024*1024),b''):obj.update(buf)
    return obj.hexdigest()
def dump(path,data):
    tmp=path.with_suffix('.partial');tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2), encoding='utf-8');os.replace(tmp,path)
def checked_video(path,frames=None):
    cmd=[media_tool('ffprobe'),'-v','error','-show_streams','-of','json',str(path)]
    if not path.exists():return False
    try:s=json.loads(subprocess.check_output(cmd,stderr=subprocess.DEVNULL))['streams']
    except (subprocess.CalledProcessError,KeyError,ValueError):return False
    return any(v['codec_type']=='audio' for v in s) and any(v['codec_type']=='video' and v['width']==1080 and v['height']==1920 and v.get('r_frame_rate')=='30/1' and (not frames or int(v['nb_frames'])==frames) for v in s)

def run(source,output_dir=None,visuals=None,audio=None,timestamps=None,prepare_only=False,rebuild=False,*,
        presentation=None,director_enabled=False):
    source=Path(source).resolve(strict=True)
    dest=(Path(output_dir) if output_dir else source.parent/(source.stem+'_制作')).resolve()
    dest.mkdir(parents=True,exist_ok=True)
    work=dest/'work';work.mkdir(exist_ok=True)
    with file_lock(work/'production.lock',wait=False):
        final_link=dest/'final_video.txt'
        candidate_record=work/'director'/'candidate.json'
        if not prepare_only:
            final_link.unlink(missing_ok=True)
            candidate_record.unlink(missing_ok=True)
        data=read_script(source)
        signature=hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        state_path=work/'production.json'
        state=json.loads(state_path.read_text(encoding='utf-8-sig')) if state_path.is_file() else {}
        # Retain old outputs when the source is revised. A separate working directory keeps old paid jobs reproducible.
        if state.get('script') not in (None,signature):
            revised=dest/('修订_'+signature[:8])
            try:
                result=run(source,revised,visuals,audio,timestamps,prepare_only,rebuild,
                           presentation=presentation,director_enabled=director_enabled)
            except BlockingIOError:
                raise
            except Exception:
                revised_record=revised/'work/director/candidate.json'
                if director_enabled and not prepare_only and revised_record.is_file():
                    candidate=json.loads(revised_record.read_text(encoding='utf-8'))
                    candidate['movie']=str((revised/candidate['movie']).relative_to(dest))
                    candidate_record.parent.mkdir(parents=True,exist_ok=True)
                    dump(candidate_record,candidate)
                raise
            if not prepare_only:final_link.write_text(str(result)+'\n', encoding='utf-8')
            return result
        write_script(source,work)
        state.update(script=signature)
        key=hashlib.sha256()
        for file in sorted(Path(__file__).parent.glob('*.py')):key.update(file.read_bytes())
        build_id=key.hexdigest()
        director_plan=None
        plan_hash=None
        account=(presentation or {}).get('director_account')
        if director_enabled:
            print('导演正在规划本期分镜和素材要求。',flush=True)
            director_plan=director.plan(data,work,account=account)
            plan_hash=hashlib.sha256(json.dumps(director_plan,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
            by_id={s['scene_id']:s for s in director_plan['shots']}
            for scene in data['scenes']:
                scene['director']=by_id[scene['id']]
        out=dest/(source.stem+'_成片.mp4')
        current_audio=Path(audio).resolve() if audio else None
        voice_rate=account_voice_rate(presentation)
        red=is_red_preset(presentation)
        pace_policy=RED_PACE_POLICY if red else None
        if red and (not current_audio or not timestamps):
            raise ValueError('红帽口播只能从已锁定的原始 Skyler 录音及其时间戳生成。')
        reuse_export=(not rebuild and not prepare_only and current_audio is None
                      and visuals is None and timestamps is None and state.get('completed')
                      and state.get('director_enabled',False)==director_enabled
                      and state.get('director_plan_hash')==plan_hash
                      and state.get('presentation')==(presentation['signature'] if presentation else None)
                      and state.get('code')==build_id and state.get('narration_rate')==voice_rate
                      and state.get('pace_policy')==pace_policy)
        if reuse_export and checked_video(out,state.get('frames')):
            if not director_enabled or state.get('reviewed_movie_hash')==digest(out):
                final_link.write_text(str(out)+'\n', encoding='utf-8')
                print('已验证并复用成片',out,flush=True)
                return out
        state.update(code=build_id,completed=False,presentation=presentation['signature'] if presentation else None,
                     director_enabled=director_enabled,director_plan_hash=plan_hash,reviewed_movie_hash=None)
        dump(state_path,state)
        print('1/5  已读取',len(data['scenes']),'段分镜。',flush=True)
        voice_dir=dest/'媒体/口播'
        source_voice=current_audio or voice_dir/'narration.mp3'
        if not audio:speak(work/'narration.txt',source_voice)
        if not source_voice.is_file():raise FileNotFoundError(source_voice)
        voice_sig=digest(source_voice)
        narration,timing_rate=prepare_narration(source_voice,voice_dir,voice_sig,require_original=red)
        words_file=work/'words.json'
        stamp_sig=digest(timestamps) if timestamps else None
        same_alignment=(state.get('voice')==voice_sig and state.get('alignment_text')==signature and
                        state.get('timing_rate')==timing_rate and state.get('pace_policy')==pace_policy and
                        (not timestamps or stamp_sig==state.get('alignment_timestamps')))
        if words_file.is_file() and same_alignment:
            words=json.loads(words_file.read_text(encoding='utf-8-sig'))
        else:
            state.pop('alignment_text',None)
            dump(state_path,state)
            words=align_file(work/'script.json',source_voice,work,timestamps,playback_rate=timing_rate,require_elevenlabs=red)
            state['alignment_timestamps']=stamp_sig
        state.update(voice=voice_sig,alignment_text=signature,timing_rate=timing_rate,
                     pace_policy=pace_policy,narration_rate=voice_rate);dump(state_path,state)
        print(f'2/5  口播按 {voice_rate:.2f} 倍速制作，已匹配 {len(words)} 个词。',flush=True)
        if presentation and presentation.get('performance_request'):
            from presenter_provider import prepare_performance
            performance=prepare_performance(presentation['performance_request'], work, words)
            if performance:
                presentation={**presentation,'performance':performance}
        stored=state.get('custom_visuals') if state.get('custom_visuals_director',False)==director_enabled else None
        if presentation and presentation.get('fresh_media'):
            stored=None
        if visuals:
            index=Path(visuals).resolve()
            state.update(custom_visuals=str(index),custom_visuals_director=director_enabled)
        elif stored and Path(stored).is_file():index=Path(stored)
        else:
            images=dest/'媒体'/('导演画面' if director_enabled else '画面')
            index=ensure_visuals(data,images,references=presentation)
        if visuals or (stored and Path(stored).is_file()):
            supplied=json.loads(index.read_text(encoding='utf-8-sig'))
            if not presentation and supplied.get('source_hash') and (supplied.get('vehicle_style')!=VEHICLE_STYLE or
                                                supplied.get('frame_guides')!=GUIDES_VERSION):
                # Rebuild an earlier automatic angle pack without rewriting the supplied index.
                index=ensure_visuals(data,dest/'媒体'/('导演自动画面' if director_enabled else '自动画面'))
        state.update(visuals_manifest=str(index));dump(state_path,state)
        print('3/5  车辆、部件和场景已就绪。',flush=True)
        if director_enabled and presentation and presentation.get('fresh_media'):
            from asset_supervision import production_assets
            print('导演正在监制本期新生成的实际素材。',flush=True)
            report=production_assets(work,index,presentation.get('performance'),data['title']+'。本期上传的新人物参考优先，逐项检查实际可见错误。',account=account)
            if report['issues']:
                first=report['issues'][0]
                raise RuntimeError(f"素材监制退回 {len(report['issues'])} 项，{first['asset_id']}：{first['fix']} 见 work/director/素材监制.json。")
        mlt=dest/(source.stem+'_时间线.mlt')
        details=assemble(data,words,narration,index,mlt,presentation=presentation)
        apply_motion(mlt)
        balance_layout(mlt)
        print('4/5  已生成',details['shots'],'个画面段和',len(details['titles']),'处花字。',flush=True)
        if prepare_only:return mlt
        needs_presenter=bool(presentation and (presentation.get('portraits') or presentation.get('front')))
        movie=dest/(source.stem+'_待审.mp4') if director_enabled or needs_presenter else out
        render_video(mlt,movie)
        if not checked_video(movie,details['frames']):raise RuntimeError('导出参数或帧数与项目不一致。')
        local_review=None
        if needs_presenter:
            from presenter_review import inspect_presenter
            local_review=inspect_presenter(movie,work)
            if local_review['verdict']!='pass':
                candidate_record.parent.mkdir(parents=True,exist_ok=True)
                dump(candidate_record,dict(movie=str(movie.relative_to(dest)),verdict='revise',
                     summary='人物在说话时的局部动作未通过成片复核。',issues=local_review['issues']))
                raise RuntimeError('人物动作需要修正。待审片与逐段检测结果已保存。')
        if director_enabled:
            candidate_record.parent.mkdir(parents=True,exist_ok=True)
            candidate={'movie':str(movie.relative_to(dest)),'verdict':'pending',
                       'summary':'视频已渲染，正在等待导演审片。','issues':[]}
            dump(candidate_record,candidate)
            print('导演正在按时码抽帧检查待审片。',flush=True)
            try:
                feedback=director.review(movie,director_plan,work,presenter_audit=local_review,account=account)
            except Exception as exc:
                candidate.update(verdict='error',summary='导演审片未完成。'+str(exc))
                dump(candidate_record,candidate)
                raise RuntimeError(candidate['summary']) from exc
            candidate.update(feedback)
            dump(candidate_record,candidate)
            if feedback['verdict']!='pass':
                raise RuntimeError('导演要求修改，待审稿已保存。'+feedback['summary'])
            state['reviewed_movie_hash']=digest(movie)
            candidate_record.unlink(missing_ok=True)
        if movie!=out:
            os.replace(movie,out)
        state.update(completed=True,frames=details['frames']);dump(state_path,state)
        final_link.write_text(str(out)+'\n', encoding='utf-8')
        print('5/5  成片已导出',out,flush=True);return out
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('table',type=Path);p.add_argument('--output-dir',type=Path)
    p.add_argument('--visuals',type=Path,help='复用人工精修的 assets.json');p.add_argument('--audio',type=Path,help='使用已配好的完整英文口播')
    p.add_argument('--timestamps',type=Path,help='与输入口播对应的 ElevenLabs 逐字符时间戳');p.add_argument('--prepare-only',action='store_true',help='只生成可编辑工程')
    p.add_argument('--rebuild',action='store_true',help='重新装配和渲染，继续复用匹配的语音和视觉源')
    p.add_argument('--director',action='store_true',help='用导演规划素材并审查导出视频，审片通过后发布')
    a=p.parse_args()
    try:run(a.table,a.output_dir,a.visuals,a.audio,a.timestamps,a.prepare_only,a.rebuild,director_enabled=a.director)
    except KeyboardInterrupt:sys.exit(130)
    except Exception as exc:print('制作中断：'+str(exc),file=sys.stderr,flush=True);sys.exit(1)
