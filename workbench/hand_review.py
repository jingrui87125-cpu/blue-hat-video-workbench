"""Verify emphasis gestures in decoded frames of the exported movie."""
import json
import subprocess
from pathlib import Path

import numpy as np

from motion_edit import atomic_write
from shotcut import media_tool


def _read_hands(movie, start, end, fps, boxes, mouth, matte_rect=None):
    """Return the same 80-pixel hand windows for the master and registered alpha take."""
    ox,oy=0,0
    if matte_rect:
        ox,oy,rw,rh=matte_rect
        filters=[f'format=gbrap,premultiply=inplace=1,scale={rw}:{rh}:flags=area']
    else:
        filters=['scale=1080:1920:flags=area,format=gray']
    if len(boxes) > 1:
        filters[0] += f',split={len(boxes)}' + ''.join(f'[h{i}]' for i in range(len(boxes)))
    else:
        filters[0] += '[h0]'
    masks = []
    side = 80
    for i, (left, top, right, bottom) in enumerate(boxes):
        filters.append(f'[h{i}]crop={right-left}:{bottom-top}:{left-ox}:{top-oy}:exact=1,'
                       f'scale={side}:{side}:flags=area[w{i}]')
        yy, xx = np.mgrid[:side,:side]
        x = left + (xx+.5)*(right-left)/side
        y = top + (yy+.5)*(bottom-top)/side
        ml, mt, mr, mb = mouth
        pad = max(3, (mr-ml)*.2)
        face = (x>=ml-pad) & (x<=mr+pad) & (y>=mt-pad) & (y<=mb+pad)
        # A raised hand may be above the shoulders. Only cut the torso on its inward side.
        torso = (np.abs(x-(ml+mr)/2)<.7*(mr-ml)) & (y>mb)
        masks.append(~(face|torso))
    if len(boxes)>1:
        filters.append(''.join(f'[w{i}]' for i in range(len(boxes))) +
                       f'hstack=inputs={len(boxes)}[out]')
        output = '[out]'
    else:
        output = '[w0]'
    cmd = [media_tool('ffmpeg'), '-v','error','-nostdin','-ss',f'{start/fps:.9f}',
           '-i',str(movie),'-an','-filter_complex_threads','1',
           '-filter_complex',';'.join(filters),'-map',output,'-frames:v',str(end-start),
           '-threads','1','-pix_fmt','rgba' if matte_rect else 'gray','-f','rawvideo','-']
    raw = subprocess.check_output(cmd)
    channels=4 if matte_rect else 1
    if len(raw)!=(end-start)*side*side*len(boxes)*channels:
        raise ValueError(f'{start/fps:.2f} 秒处的手势抽帧数不完整。')
    shape=(end-start,side,side*len(boxes))
    samples = np.frombuffer(raw,np.uint8).reshape((*shape,4) if matte_rect else shape)
    return [(samples[:,:,i*side:(i+1)*side],mask) for i,mask in enumerate(masks)]


def _motion_pixels(reference, frame, mask):
    ref, image = reference.astype('int16'), frame.astype('int16')
    delta = image-ref
    # Global exposure or a sweep in the backdrop alone should not move an arm.
    delta -= int(np.median(delta[mask]))
    def edge(plane):
        x = np.abs(np.diff(plane,axis=1,prepend=plane[:,:1]))
        y = np.abs(np.diff(plane,axis=0,prepend=plane[:1]))
        return np.maximum(x,y)>17
    edge_pixels = (edge(ref) | edge(image)) & mask
    return (delta>22)&edge_pixels, (delta< -22)&edge_pixels


def _contour_motion(reference, frame, mask):
    """Count displaced, high-contrast outline pixels, in both light and dark directions."""
    return min(np.count_nonzero(s) for s in _motion_pixels(reference,frame,mask))/int(mask.sum())


def _at_level(frames, levels, left, right, peak, high, value=None):
    indices = list(range(left,right))
    if value is None:
        value = max(levels[indices]) if high else min(levels[indices],key=abs)
    group = [i for i in indices if levels[i]==value]
    group.sort(key=lambda i:abs(i-peak))
    return np.median(frames[sorted(group[:3])],axis=0).astype('uint8')


def _measure_event(regions, levels, start, peak, end):
    # The nearest quiet frames before and after an event are within this same held pose.
    before_l = max(0,start-3)
    before_r = min(start+4,peak)
    after_l = max(peak+1,end-6)
    after_r = min(len(levels),end+3)
    high_l, high_r = max(start,peak-2), min(end,peak+4)
    if before_r<=before_l or after_r<=after_l or high_r<=high_l:
        return False, []
    # A cut can begin on an anticipatory dip, with no fully resting frame until
    # the release. Compare equal low-intensity poses on both sides of the accent.
    shared = set(levels[before_l:before_r]).intersection(levels[after_l:after_r])
    rest_level = min(shared,key=abs) if shared else None
    scores = []
    for frames, mask in regions:
        if mask.sum()<256:
            continue
        before = _at_level(frames,levels,before_l,before_r,start,False,rest_level)
        accent = _at_level(frames,levels,high_l,high_r,peak,True)
        after = _at_level(frames,levels,after_l,after_r,end-1,False,rest_level)
        outward = _contour_motion(before,accent,mask)
        release = _contour_motion(after,accent,mask)
        rest_drift = _contour_motion(before,after,mask)
        # Correct action has a discernible excursion and both rests resemble one another.
        excursion = min(outward,release)
        visible = bool(excursion >= .0025 and excursion > rest_drift*1.45+.0006)
        scores.append(dict(outward=round(outward,5),release=round(release,5),
                           rest_drift=round(rest_drift,5),visible=visible))
    return any(score['visible'] for score in scores), scores


def _matched_hand(source, screen, base_mask, first, last):
    from PIL import Image, ImageFilter
    source_pair=source[[first,last]]
    alpha=source_pair[:,:,:,3].astype('float32')/255
    outside=base_mask&(alpha.max(axis=0)<.04)
    bg=float(np.median(screen[[first,last]][:,outside])) if outside.any() else 180.
    grey=source_pair[:,:,:,:3] @ np.asarray([.299,.587,.114],dtype='float32')
    gray=np.clip(grey+(1-alpha)*bg,0,255).round().astype('uint8')
    ink=Image.fromarray((alpha.max(axis=0)>.09).astype('uint8')).filter(ImageFilter.MaxFilter(3))
    mask=base_mask & np.asarray(ink,dtype=bool)
    if mask.sum()<32:
        return 0,0,0
    src=_motion_pixels(gray[0],gray[1],mask)
    actual=_motion_pixels(screen[first],screen[last],mask)
    # Count signed displacement on identical pixels in both passes. An unrelated
    # change in the background or noise from encoding cannot satisfy the comparison.
    ns=min(int(s.sum()) for s in src); na=min(int(s.sum()) for s in actual)
    if ns<6:
        return 0,na/base_mask.sum(),0
    matched=[]
    for wanted,seen in zip(src,actual):
        nearby=Image.fromarray(seen.astype('uint8')).filter(ImageFilter.MaxFilter(3))
        matched.append(np.count_nonzero(wanted&np.asarray(nearby,dtype=bool))/max(1,int(wanted.sum())))
    return ns/base_mask.sum(),na/base_mask.sum(),min(matched)


def _natural_events(movie, shot, fps, project):
    """A filmed open palm can stay open. Track motion where the actual source moves."""
    observations=[]
    for event in shot.get('hand_events',[]):
        a,b=event['start'],event['end']
        if not shot['start']<=a<b<=shot['end']:
            raise ValueError('表演动作超出对应分镜。')
        rects=event.get('rects',shot.get('hand_rects',[]))
        if any(not(0<=l<r<=1080 and 0<=t<bot<=1920) for l,t,r,bot in rects):
            raise ValueError('表演手部框超出成片。')
        regions=_read_hands(movie,a,b,fps,rects,shot['rect']) if rects else []
        if 'matte_track' not in shot or 'matte_rect' not in shot:
            raise ValueError('逐帧手势验收缺少注册后的透明人物轨位置信息。')
        alpha_regs=_read_hands(project/shot['matte_track'],a-shot['start'],b-shot['start'],fps,
                               rects,shot['rect'],matte_rect=shot['matte_rect']) if rects else []
        # Thin or covered hands may produce no usable source pixels in the estimated
        # hand window. Such an interval cannot support a claim about film visibility.
        source_identifiable=any(
            mask.sum()>=200 and (frames[len(frames)//2,:,:,3][mask]>100).sum()>=32
            for frames,mask in alpha_regs)
        silhouette=False
        for frames,mask in regions:
            if mask.sum()<200:
                continue
            frame=frames[len(frames)//2].astype('int16')
            edges=np.maximum(np.abs(np.diff(frame,axis=0,prepend=frame[:1])),
                             np.abs(np.diff(frame,axis=1,prepend=frame[:,:1])))
            if (edges[mask]>18).mean()>=.007:
                silhouette=True
        samples=[]
        for step in event.get('motion_samples',[]):
            first,last=step['start']-a,step['end']-a
            if not 0<=first<last<b-a:
                raise ValueError('原始表演抽样与成片时码不符。')
            changes=[_matched_hand(src,frames,mask,first,last)
                     for (frames,mask),(src,_) in zip(regions,alpha_regs) if mask.sum()>=200]
            significant=any(q>=.0025 for q,_,_ in changes)
            moved=any(q>=.0025 and v>=q*.5 and overlap>=.5 for q,v,overlap in changes)
            chosen=max(changes,key=lambda entry:entry[0],default=(0,0,0))
            samples.append(dict(frame=step['end'],source_amount=round(float(chosen[0]),5),
                                screen_amount=round(float(chosen[1]),5),signed_overlap=round(float(chosen[2]),5),
                                expected_motion=significant,observed_motion=moved))
        observations.append(dict(beat=event.get('beat_index',a//90),key=event['key'],start=a,end=b,silhouette=silhouette,
                                 source_identifiable=bool(source_identifiable),samples=samples))
    return observations


def inspect_hands(movie, work_dir):
    work = Path(work_dir)
    plan = json.loads((work/'presenter_lips.json').read_text(encoding='utf-8'))
    fps = plan['fps']
    if fps != 30:
        raise ValueError('手势检测需要 30 帧工程。')
    issues, measured, natural = [], [], []
    from presenter_matte_review import resolve_matte_tracks
    resolve_matte_tracks(work,[s for s in plan['segments'] if s.get('performance')])
    for shot in plan['segments']:
        start, end = shot['start'], shot['end']
        if not 0<=start<end<=plan['frame_count']:
            raise ValueError('手势检测区间无效。')
        if shot.get('performance'):
            natural.extend(_natural_events(movie,shot,fps,work.parent))
            continue
        events = shot.get('hand_events',[])
        boxes = [tuple(map(round,box)) for box in shot.get('hand_rects',[])]
        for x,y,r,b in boxes:
            if not (0<=x<r<=1080 and 0<=y<b<=1920):
                raise ValueError('手部检测框超出成片。')
        if not events:
            if sum(plan['voiced'][start:end]) >= fps and end-start >= 1.5*fps:
                issues.append(dict(time_s=round(start/fps,3),observation='持续口播的可见人物没有可核实的手势事件。',
                                   action='核对人物姿势、手部轮廓及随词手势时码。'))
            continue
        levels = np.asarray(shot['hand_levels'])
        if len(levels)!=end-start:
            raise ValueError('手势动作强度数量与分镜帧数不匹配。')
        regions = _read_hands(movie,start,end,fps,boxes,shot['rect']) if boxes else []
        for event in events:
            a,p,b = (event[k] for k in ('start','peak','end'))
            if not start<=a<p<b<=end:
                raise ValueError('手势事件超出对应人物分镜。')
            visible, scores = _measure_event(regions,levels,a-start,p-start,b-start)
            measured.append(dict(peak_frame=p,time_s=round(p/fps,3),word=event.get('word',''),
                                 pose=shot['pose'],visible=visible,hands=scores))
            if not visible:
                issues.append(dict(time_s=round(p/fps,3),observation='未在对应重音前后看到手部抬起并回落。',
                                   action='核对手框、动作幅度、人物轨遮挡与重音对齐。'))
    # A cut on a camera/part layer may split a single three-second performance beat.
    # Combine its evidence, without ever scoring the edit cut itself as hand movement.
    holds=0
    short_spans=0
    untracked=[]
    for index in sorted({r['beat'] for r in natural}):
        pieces=[r for r in natural if r['beat']==index]
        if sum(r['end']-r['start'] for r in pieces)<9:
            short_spans+=1
            continue
        if plan.get('mouth_mode')=='native' and not any(r['source_identifiable'] for r in pieces):
            untracked.append(dict(beat=index,start=pieces[0]['start'],key=pieces[0]['key'],
                                  reason='原动作未定位到可测的手部区域'))
            continue
        samples=[s for r in pieces for s in r['samples'] if s['expected_motion']]
        seen=sum(s['observed_motion'] for s in samples)
        hold=not samples
        visible=any(r['silhouette'] for r in pieces) and (hold or seen>=.5*len(samples))
        if hold:
            holds+=1
        frame=min(r['start'] for r in pieces)
        measured.append(dict(beat=index,key=pieces[0]['key'],time_s=round(frame/fps,3),
                             mode='held_pose' if hold else 'continuous_motion',visible=visible,
                             expected_motion_intervals=len(samples),visible_motion_intervals=seen,segments=pieces))
        if not visible:
            issues.append(dict(time_s=round(frame/fps,3),observation='手部定姿轮廓不可见。' if hold else
                               '成片手部未呈现原表演在此动作中的连续变化。',
                               action='复核对应动作素材、手区位置及成片人物轨的遮挡或冻结。'))
    report = dict(verdict='revise' if issues else 'pass',issues=issues,hand_events=len(measured),
                  natural_beats=len({r['beat'] for r in natural}),held_pose_beats=holds,
                  short_unassessed_beats=short_spans,untracked_hand_beats=untracked,
                  visible_hand_events=sum(row['visible'] for row in measured),events=measured)
    atomic_write(work/'presenter_hands_review.json',json.dumps(report,ensure_ascii=False,indent=2).encode())
    return report
