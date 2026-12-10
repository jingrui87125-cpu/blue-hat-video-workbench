"""Compare decoded mouth motion to the voice-driven timeline before publishing an MP4."""
from pathlib import Path
import json
import subprocess
import numpy as np
from PIL import Image, ImageDraw
from shotcut import media_tool
from motion_edit import atomic_write


def _decoded_mouth(movie, part, fps):
    start, end = part['start'], part['end']
    tracked = part.get('mouth_rects')
    if tracked is not None and len(tracked) != end-start:
        raise ValueError('跟踪口部坐标的帧数不一致。')
    boxes = [tuple(map(round, rect)) for rect in (tracked or [part['rect']])]
    if any(not (0 <= x < r <= 1080 and 0 <= y < b <= 1920) for x,y,r,b in boxes):
        raise ValueError('口部检测框超出成片。')
    left,top = min(r[0] for r in boxes),min(r[1] for r in boxes)
    width,height = max(r[2] for r in boxes)-left,max(r[3] for r in boxes)-top
    crop=f'format=gray,crop={width}:{height}:{left}:{top}:exact=1'
    if not tracked:
        crop+=',scale=48:32:flags=area'
    cmd=[media_tool('ffmpeg'),'-nostdin','-v','error','-ss',f'{start/fps:.9f}',
         '-i',str(movie),'-an','-frames:v',str(end-start),'-vf',crop,
         '-threads','1','-pix_fmt','gray','-f','rawvideo','-']
    pixels=np.frombuffer(subprocess.check_output(cmd),np.uint8)
    dims=(height,width) if tracked else (32,48)
    if pixels.size!=(end-start)*dims[0]*dims[1]:
        raise ValueError(f'{start/fps:.2f} 秒处的口型抽帧数不完整。')
    source=pixels.reshape(-1,*dims)
    if not tracked:
        return source
    # Stabilise the mouth region before measuring a moving head. Size and origin
    # follow the retargeted mouth on every frame of the actual composite.
    frames=[]
    for frame,(x,y,r,b) in zip(source,boxes):
        local=Image.fromarray(frame[y-top:b-top,x-left:r-left])
        frames.append(np.asarray(local.resize((48,32),Image.Resampling.BOX)))
    return np.stack(frames)


def inspect_presenter(movie, work):
    work = Path(work)
    plan = json.loads((work / 'presenter_lips.json').read_text(encoding='utf-8'))
    native = plan.get('mouth_mode') == 'native'
    if native:
        issues,rows=_inspect_native(movie,work,plan)
    else:
        issues,rows=_inspect_voiced(movie,work,plan)
    from hand_review import inspect_hands
    hands=inspect_hands(movie,work)
    issues.extend(hands['issues'])
    from presenter_matte_review import inspect_matte
    matte=inspect_matte(movie,work)
    issues.extend(matte['issues'])
    report=dict(verdict='revise' if issues else 'pass',segments=rows,issues=issues,
                hand_events=hands['hand_events'],visible_hand_events=hands['visible_hand_events'],
                matte_checked_frames=matte['checked_frames'],matte_verdict=matte['verdict'],
                mouth_mode='native' if native else 'voice_driven')
    if native:
        report['native_sampled_frames']=sum(r['sampled_frames'] for r in rows)
        report['untracked_hand_beats']=len(hands.get('untracked_hand_beats',[]))
    else:
        report.update(expected_changes=sum(r['expected_changes'] for r in rows),
                      visible_at_changes=sum(r['visible_at_changes'] for r in rows))
    atomic_write(work/'presenter_lips_review.json',json.dumps(report,ensure_ascii=False,indent=2).encode())
    return report


def _inspect_voiced(movie,work,plan):
    states, voiced, fps = plan['states'], np.asarray(plan['voiced'], dtype=bool), plan['fps']
    if len(states) != plan['frame_count'] or len(voiced) != len(states) or fps != 30:
        raise ValueError('口型时码与工程帧数不匹配。')
    words = json.loads((work / 'words.json').read_text(encoding='utf-8'))
    spoken = np.zeros(len(states), dtype=bool)
    for word in words:
        spoken[max(0, round(word['start'] * fps)):round(word['end'] * fps)] = True
    issues, samples, rows = [], [], []
    for part in plan['segments']:
        start, end = int(part['start']), int(part['end'])
        if end <= start or not 0 <= start < end <= len(states):
            raise ValueError('口型检测区间无效。')
        frames = _decoded_mouth(movie,part,fps)
        labels = np.asarray(states[start:end]); activity = voiced[start:end]
        # Compression can produce tiny changes on a completely static drawing.
        # Count only visible contour changes over a material fraction of the mouth.
        diff = np.abs(np.diff(frames.astype('int16'),axis=0))
        movement = (diff > 18).mean(axis=(1,2)) >= .012
        changed = labels[1:] != labels[:-1]
        matched = np.zeros(len(labels), dtype=bool)
        if len(movement):
            matched[1:] = movement
        row = dict(start=start, end=end, pose=part['pose'], expected_changes=int(changed.sum()),
                   visible_at_changes=int((movement & changed).sum()), voiced_frames=int(activity.sum()))
        rows.append(row)
        # Check sliding windows too: a long frozen passage cannot hide behind a busy opening.
        for off in range(0, max(1,len(labels)-17), 18):
            a, b = off, min(len(labels),off+42)
            if b-a < 18 or spoken[start+a:start+b].sum()<12:
                continue
            expect = changed[a:b-1]; seen = movement[a:b-1]
            active = activity[a:b].sum()
            if (active<2 and spoken[start+a:start+b].sum() >= 24) or (active>=9 and (
                (b-a>=27 and expect.sum()<2) or (expect.sum()>=2 and (seen & expect).sum()<.55*expect.sum()))):
                issues.append(dict(time_s=round((start+a)/fps,3),observation='口播时段在人物嘴部检测不到与语音时码相符的可见开合。',action='核对嘴框、人物轨遮挡和口型素材后重新渲染。'));break
        quiet = (~activity[1:]) & (~activity[:-1]) & (labels[1:]=='rest') & (labels[:-1]=='rest')
        quiet_motion=movement
        if part.get('rest_region') is not None:
            # A full-open mouth box also captures the chin and nose during head turns.
            # Measure closed holds at the actual authored lip and corners. Opening and
            # voiced changes above are still evaluated over the full aperture.
            a,b,c,d=part['rest_region']
            if not (0<=a<c<=1 and 0<=b<d<=1):
                raise ValueError('闭口检测区域无效。')
            h,w=frames.shape[1:]
            l,t,r,bt=round(a*w),round(b*h),round(c*w),round(d*h)
            held=diff[:,t:max(t+1,bt),l:max(l+1,r)]
            quiet_motion=(held>18).mean(axis=(1,2))>=.012
        if quiet.sum()>=8 and quiet_motion[quiet].mean()>.35:
            issues.append(dict(time_s=round(start/fps,3),observation='停顿时，嘴部仍在连续运动。',action='核对静音阈值和闭口保持。'))
        if len(samples)<5 and len(labels)>12 and changed.sum()>=2:
            unique=[]
            for index in range(1,len(labels)):
                if labels[index] not in {t[1] for t in unique} and (matched[index] or not unique):
                    unique.append((index,labels[index]));
                if len(unique)==4:break
            if len(unique)>=2:
                samples.append([(Image.fromarray(frames[i]).resize((100,68),Image.Resampling.BILINEAR),
                                  f'{(start+i)/fps:.2f}s {state}') for i,state in unique])
    if samples:
        strip=Image.new('RGB',(480,92*len(samples)),'#283138');draw=ImageDraw.Draw(strip)
        for r,group in enumerate(samples):
            for c,(image,label) in enumerate(group):
                strip.paste(image,(c*120,r*92));draw.text((c*120,r*92+69),label,fill='white')
        strip.save(work/'presenter_lips_review.jpg',quality=91)
    return issues, rows

def _inspect_native(movie,work,plan):
    """Compare opaque face pixels in the emitted native actor track to the same film frames."""
    from presenter_matte_review import _decode, resolve_matte_tracks
    fps=plan['fps']; issues=[]; rows=[]; examples=[]
    if fps!=30:
        raise ValueError('原画表演需以 30 帧/秒导出。')
    resolve_matte_tracks(work,plan['segments'])
    for part in plan['segments']:
        start,end=part['start'],part['end']
        if not 0<=start<end<=plan['frame_count']:
            raise ValueError('人物原画时码超出成片。')
        rect=part['matte_rect']; x,y,w,h=rect
        offsets=sorted({0,(end-start)//2,end-start-1})
        track=_decode(work.parent/part['matte_track'],0,offsets,fps,rect,track=True)
        film=_decode(movie,start,offsets,fps,rect,track=False)
        checked=0;differences=[];row=[]
        try:
            for offset,src,actual in zip(offsets,track,film):
                tracked=part.get('mouth_rects')
                l,t,r,b=tracked[offset] if tracked else part['rect']
                box=max(0,l-x),max(0,t-y),min(w,r-x),min(h,b-y)
                if box[0]>=box[2] or box[1]>=box[3]:
                    continue
                original=np.asarray(src.crop(box)).astype('int16')
                rendered=np.asarray(actual.crop(box)).astype('int16')
                opaque=original[:,:,3]>245
                if opaque.sum()<24:
                    continue
                # RGB of antialiased cartoon lines changes a little after YUV compression.
                # Require a substantial mismatch across opaque pixels before flagging occlusion.
                mismatch=np.max(np.abs(original[:,:,:3]-rendered[:,:,:3]),axis=2)>44
                differences.append(float(mismatch[opaque].mean()))
                checked+=1
                if differences[-1]>.42:
                    issues.append(dict(time_s=round((start+offset)/fps,3),
                        observation='成片中人物面部与对应原动作轨的大块不透明区域不一致。',
                        action='对照同帧原动作与成片，复核人物轨位置和前景遮挡。'))
                if len(examples)<4:
                    margin=max(10,r-l)
                    facebox=(max(0,box[0]-margin),max(0,box[1]-margin),min(w,box[2]+margin),min(h,box[3]+margin))
                    face=actual.crop(facebox)
                    face.thumbnail((154,110),Image.Resampling.LANCZOS)
                    row.append((face,(start+offset)/fps))
        finally:
            track.close();film.close()
        if row:
            examples.append(row)
        rows.append(dict(start=start,end=end,pose=part['pose'],sampled_frames=checked,
                         max_face_difference=round(max(differences,default=0),4)))
    output=work/'presenter_lips_review.jpg'
    if examples:
        sheet=Image.new('RGB',(3*158,len(examples)*133),'#263239')
        label=ImageDraw.Draw(sheet)
        for i,row in enumerate(examples):
            for j,(face,ts) in enumerate(row):
                sheet.paste(face,(j*158,i*133))
                label.text((j*158+2,i*133+111),f'{ts:.3f} s   native',fill='white')
        sheet.save(output,quality=92)
    else:
        output.unlink(missing_ok=True)
    return issues,rows
