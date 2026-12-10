"""Recover a straight-alpha, ink-preserving matte from a full-body performance."""
import json
import os
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from product_turntable import video_frames
from shotcut import media_tool

WIDTH, HEIGHT, FPS, FRAMES = 720, 1280, 30, 270
MATTE_VERSION = 'screen-ink-v3'


def rim_samples(image):
    """Neutral pale pixels on the OUTSIDE of nearby dark lines; never samples white eyes/teeth."""
    a = np.asarray(image.getchannel('A'))
    rgb = np.asarray(image)[:, :, :3]
    amin = np.asarray(image.getchannel('A').filter(ImageFilter.MinFilter(3)))
    lum = rgb.max(axis=2)
    neutral = (lum - rgb.min(axis=2)) < 47
    ys, xs = np.nonzero((amin < 60) & (a >= 24) & (lum > 113) & neutral)
    ink = np.full(len(ys), 255, dtype='uint8')
    # Work only on the perimeter. Check the actual source so a naturally white
    # shirt or an interior highlight is not mistaken for an old white backing.
    for step in (1, 2):
        for dx, dy in ((1,0),(-1,0),(0,1),(0,-1),(1,1),(1,-1),(-1,1),(-1,-1)):
            x = np.clip(xs + dx*step, 0, a.shape[1]-1)
            y = np.clip(ys + dy*step, 0, a.shape[0]-1)
            val = lum[y,x]
            np.minimum(ink, np.where((a[y,x] >= 178) & neutral[y,x], val, 255), out=ink)
    select = (ink < 98) & (lum[ys,xs].astype('int16') - ink > 78)
    return ys[select], xs[select], ink[select], amin


def _extreme(array, radius, operation):
    """Square grayscale erosion/dilation, separable in x and y."""
    result = array
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (radius, radius)
        padded = np.pad(result, pad, mode='edge')
        result = result.copy()
        for offset in range(2 * radius + 1):
            window = (slice(offset, offset + array.shape[axis]) if axis == 0 else slice(None),
                      slice(offset, offset + array.shape[axis]) if axis == 1 else slice(None))
            operation(result, padded[window], out=result)
    return result


def _inset_ink(dst):
    alpha = dst[:, :, 3].copy()
    # A radius-two disk. A square footprint overcuts a diagonal by nearly
    # another pixel, which becomes visible on a pointed fringe or a tilted arm.
    contracted = _extreme(alpha, 1, np.minimum)
    padded = np.pad(alpha, 2, mode='edge')
    h, w = alpha.shape
    for dy, dx in ((0, 2), (2, 0), (2, 4), (4, 2)):
        np.minimum(contracted, padded[dy:dy+h, dx:dx+w], out=contracted)
    # A 9 px opening finds the body of a broad contour. Anything thinner
    # (individual strands, narrow limbs and fingertip ends) keeps its coverage.
    broad = _extreme(_extreme(alpha, 4, np.minimum), 4, np.maximum)
    thin = (alpha >= 96) & (broad < 96)
    protect = Image.fromarray(np.uint8(thin) * 255).filter(ImageFilter.MaxFilter(3))
    keep = np.asarray(protect.filter(ImageFilter.BoxBlur(1)), dtype=np.float32) / 255
    final = np.rint(contracted + (alpha - contracted) * keep).astype('uint8')
    # Carry the existing ink just inside the new silhouette. Blind erosion of
    # a 2 px black outline would expose the skin or shirt fill on light plates.
    light = dst[:, :, :3].max(axis=2)
    donor = (alpha >= 125) & (contracted < 155) & (light < 106)
    new_border = (final > 8) & (_extreme(final, 2, np.minimum) < 140) & (keep < .5)
    ys, xs = np.nonzero(new_border & (light > 88))
    rgb = dst[:, :, :3].copy()
    best = light[ys, xs].astype('int16') - 24
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            yy = (ys + dy).clip(0, alpha.shape[0] - 1)
            xx = (xs + dx).clip(0, alpha.shape[1] - 1)
            value = light[yy, xx]
            use = donor[yy, xx] & (value < best)
            dst[ys[use], xs[use], :3] = rgb[yy[use], xx[use]]
            best[use] = value[use]
    dst[:, :, 3] = final


def clean_alpha_contour(image, inset=True):
    """Decontaminate straight alpha. Apply the two-pixel inset once at output size."""
    image = image.convert('RGBA')
    alpha = image.getchannel('A')
    if alpha.getextrema()[0] == 255:
        return image
    bounds = alpha.getbbox()
    if bounds is None:
        return image
    l,t,r,b = bounds
    box = max(0,l-3), max(0,t-3), min(image.width,r+3), min(image.height,b+3)
    patch = image.crop(box)
    dst = np.asarray(patch).copy()
    if inset:
        _inset_ink(dst)
        patch = Image.fromarray(dst)
    ys, xs, ink, _ = rim_samples(patch)
    # Straight-alpha color decontamination keeps the ink dark on either light
    # or dark backgrounds. Insetting alpha alone leaves a pale, antialiased line.
    dst[ys,xs,:3] = ink[:,None]
    image.paste(Image.fromarray(dst),box[:2])
    return image


def key_green(frame, *, finish=True):
    """Remove a green screen while recovering translucent, dark cartoon outlines."""
    f = np.asarray(frame, dtype=np.int16)
    height, width = f.shape[:2]
    mx, my = max(2, width//40), max(2, height//40)
    corners = np.concatenate([f[y:y+my, x:x+mx].reshape(-1, 3)
        for y in (0, height-my) for x in (0, width-mx)])
    bg = np.median(corners, axis=0)
    bg_dominance = bg[1]-max(bg[0], bg[2])
    if bg_dominance < 52:
        raise ValueError('绿幕画面四角缺少一致的绿色，无法提取人物。')
    r, g, b = f.transpose(2, 0, 1)
    dominance = g - np.maximum(r, b)
    opacity = np.clip((bg_dominance-12-dominance)/(bg_dominance-16), 0, 1).astype('float32')
    # Use unassociated RGB for the saved alpha. Captured green in antialiased black
    # strokes otherwise desaturates the ink when the host is layered onto gray.
    a = np.maximum(opacity, .055)
    rgb = np.empty_like(frame)
    for ch in (0, 2):
        rgb[:,:,ch] = np.clip((f[:,:,ch]-(1-opacity)*bg[ch])/a, 0, 255).astype('uint8')
    green = np.clip((g-(1-opacity)*bg[1])/a, 0, 255)
    rgb[:,:,1] = np.minimum(green, np.maximum(rgb[:,:,0], rgb[:,:,2]).astype('int16')+3).astype('uint8')
    matte = Image.fromarray(np.dstack((rgb, np.uint8(opacity*255+.5))))
    return clean_alpha_contour(matte, inset=False) if finish else matte


def landmarks(image):
    alpha = np.asarray(image.getchannel('A'))
    core = alpha > 155
    rows = np.flatnonzero(core.sum(axis=1) >= 2)
    cols = np.flatnonzero(core.sum(axis=0) >= 2)
    if rows.size < alpha.shape[0]*.32 or cols.size < alpha.shape[1]*.08:
        raise ValueError('画面没有可辨识的完整站立人物。')
    left, right, top, bottom = cols[0], cols[-1]+1, rows[0], rows[-1]+1
    foot = np.flatnonzero(core[max(top, bottom-round((bottom-top)*.03)):bottom].sum(axis=0) >= 1)
    if not len(foot):
        raise ValueError('未找到角色双脚。')
    return [int(left), int(top), int(right), int(bottom), float((foot[0]+foot[-1])/2)]


def key_performance(source, destination, *, beats=3):
    if not 1 <= beats <= 5 or not isinstance(beats,int):
        raise ValueError('每段绿幕素材需要 1 至 5 个三秒动作。')
    frames = 3*FPS*beats
    source, destination = Path(source), Path(destination)
    probe = json.loads(subprocess.check_output([media_tool('ffprobe'), '-v', 'error',
        '-select_streams','v:0','-show_entries','stream=width,height:format=duration','-of','json',str(source)]))
    stream = probe['streams'][0]
    if abs(stream['width']/stream['height'] - WIDTH/HEIGHT) > .018:
        raise ValueError('绿幕人物需要 9:16 画幅。')
    if float(probe['format']['duration']) < 3*beats-.04:
        raise ValueError(f'绿幕素材不足 {beats} 个连续的 3 秒表演段。')
    positions, torso_heights, hand_masks = [], [], [[] for _ in range(beats)]
    for index,frame in enumerate(video_frames(source,360,640,FPS)):
        if index >= frames:
            continue
        subject = key_green(frame, finish=False)
        bounds = landmarks(subject)
        positions.append(bounds)
        # A raised fingertip may become the topmost pixel while the scale of
        # the body stays fixed. Measure the central head-to-shoes span as well.
        _, top, _, bottom, center = bounds
        h = bottom - top
        half = max(2, round(.12*h))
        central = np.asarray(subject.getchannel('A'))[:, max(0, round(center)-half):round(center)+half]
        solid = np.flatnonzero((central > 155).sum(axis=1) >= max(3, round(.065*h)))
        torso_heights.append(bottom-int(solid[0]) if solid.size else h)
        # Measure hands separately from talking lips. Use settled samples, registered
        # to the character and with the face and center of the shirt excluded.
        if index%90 in range(38,75,6):
            _, top, _, bottom, center = bounds
            h = bottom-top
            roi = subject.getchannel('A').crop((round(center-.55*h),round(top+.31*h),
                                                 round(center+.55*h),round(top+.81*h)))
            mask = np.asarray(roi.resize((128,64),Image.Resampling.BOX)) > 54
            mask[:,52:76] = False
            hand_masks[index//90].append(mask)
    if len(positions) < frames:
        raise ValueError('丢失绿幕动作帧。')
    settled = [np.median(samples, axis=0) > .5 for samples in hand_masks]
    hand_changes = [round(float(np.mean(a != b)), 4) for a,b in zip(settled,settled[1:])]
    # An outside silhouette cannot distinguish a held gesture from fingers
    # moving across the shirt. Keep the measurements available for the review.
    similar_pairs = [[i + 1, i + 2] for i, change in enumerate(hand_changes) if change < .001]
    points = np.asarray(positions, dtype=float)*2
    if np.any(points[:,0]<2) or np.any(points[:,1]<2) or np.any(points[:,2]>WIDTH-2) or np.any(points[:,3]>HEIGHT-2):
        raise ValueError('绿幕角色碰到画边，请核查手、头或脚是否缺失。')
    heights = points[:,3]-points[:,1]
    torso_heights = np.asarray(torso_heights) * 2
    body_span = np.diff(np.percentile(torso_heights, (2, 98)))[0]
    if np.ptp(heights) > np.median(heights)*.15 and body_span > np.median(torso_heights)*.15:
        raise ValueError('绿幕角色大小变化超过 15%，请核查机位与动作。')
    # A single scale holds the head size steady across all three gestures. The
    # output anchor follows a median-filtered shoe position, leaving expressive nods intact.
    filtered = np.asarray([np.median(points[max(0,i-2):i+3,3:5],axis=0) for i in range(frames)])
    reach = max(np.max(filtered[:,1]-points[:,0]), np.max(points[:,2]-filtered[:,1]))
    scale = min(1048/np.median(heights), 335/reach, 1152/np.max(filtered[:,0]-points[:,1]))
    w, h = round(WIDTH*scale), round(HEIGHT*scale)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        candidate=Path(temp)/'alpha.mov'
        command=[media_tool('ffmpeg'),'-v','error','-nostdin','-f','rawvideo','-pix_fmt','rgba',
                 '-s',f'{WIDTH}x{HEIGHT}','-r',str(FPS),'-i','pipe:0','-an','-c:v','qtrle','-pix_fmt','argb','-threads','2',str(candidate)]
        with subprocess.Popen(command,stdin=subprocess.PIPE) as output:
            for i, frame in enumerate(video_frames(source,WIDTH,HEIGHT,FPS)):
                if i>=frames:
                    continue
                subject=key_green(frame)
                if (w,h)!=subject.size:
                    subject=subject.resize((w,h),Image.Resampling.LANCZOS)
                feet_y,feet_x=filtered[i]
                stage=Image.new('RGBA',(WIDTH,HEIGHT))
                stage.paste(subject,(round(WIDTH/2-feet_x*scale),round(1160-feet_y*scale)))
                output.stdin.write(stage.tobytes())
            output.stdin.close()
            if output.wait():
                raise RuntimeError('透明人物片段未能写入。')
        os.replace(candidate,destination)
    names = ['neutral','confident_open','guide'] if beats == 3 else [f'gesture_{i+1}' for i in range(beats)]
    return {'source':str(source),'path':str(destination),'frames':frames,'fps':FPS,'size':[WIDTH,HEIGHT],
            'alpha':'argb','matte_version':MATTE_VERSION,'beats':[[3*i,3*(i+1),key] for i,key in enumerate(names)],
            'raw_height_range_px':[round(min(heights)),round(max(heights))],
            'central_height_range_px':[int(torso_heights.min()),int(torso_heights.max())],
            'arm_silhouette_change':hand_changes,'similar_hand_silhouette_beats':similar_pairs,
            'foot_anchor':[WIDTH//2,1160],'scale':round(scale,6)}
