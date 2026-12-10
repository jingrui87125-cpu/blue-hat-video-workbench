"""Balance finished headlines, artwork and spoken captions in the series timeline."""
import argparse
from bisect import bisect_right
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

import numpy as np
from PIL import Image

from motion_edit import anchors, assign, atomic_write, encode, positions, prop, read_timeline
from motion_style import source_size, STILLS
from shotcut import caption_measure_font, media_tool
from frame_guides import ACTION, TEXT

# These are ink-to-ink distances on the series' 1080 × 1920 canvas.
MIN_TITLE_GAP = 60
TARGET_GAP_DIFFERENCE = 20
RAMP_FRAMES = 7
FILL_COLORS = ((5, 119, 245), (255, 222, 0), (255, 246, 223), (255, 205, 96))


def read_pixels(path, frame, limit):
    if path.suffix.lower() in STILLS:
        with Image.open(path) as image:
            image.thumbnail((limit, limit * 3))
            return np.asarray(image.convert('RGBA'))
    width, height = source_size(path)
    w = min(width, limit)
    h = max(1, round(height * w / width))
    data = subprocess.check_output([
        media_tool('ffmpeg'), '-v', 'error', '-nostdin', '-ss', f'{frame/30:.9f}',
        '-i', str(path), '-an', '-vf', f'format=rgba,scale={w}:{h}:flags=area',
        '-frames:v', '1', '-pix_fmt', 'rgba', '-f', 'rawvideo', '-'])
    if len(data) != w * h * 4:
        raise ValueError(f'Cannot measure frame {frame} of {path}')
    return np.frombuffer(data, dtype=np.uint8).reshape(h, w, 4)


def finished_lines(job):
    # Read the fully typed artwork, including any rewrap performed by motion_edit.
    # Plate borders and shadows do not count as glyphs. The palette belongs to
    # the series' two typewriter styles in typewriter.py.
    image = read_pixels(job['path'], job['first'] + job['end'] - job['start'] - 1, 640)
    rgb = image[:, :, :3].astype(np.int16)
    fill = np.zeros(image.shape[:2], dtype=bool)
    for color in FILL_COLORS:
        fill |= np.max(np.abs(rgb - color), axis=2) < 28
    fill &= image[:, :, 3] >= 150
    rows = np.flatnonzero(fill.sum(axis=1) > max(2, .012 * image.shape[1]))
    bands = np.split(rows, np.flatnonzero(np.diff(rows) > 2) + 1)
    return sum(len(band) >= max(3, .08 * image.shape[0]) for band in bands)


def track_jobs(root, track, nodes, report, folder):
    jobs = []
    for start, end, entry, first in read_timeline(root, track):
        node = nodes[entry.get('producer')]
        affine, label = anchors(node)
        if affine is None:
            continue
        record = report[(start, end, label)]
        # Recover the input to this pass if a finished MLT is being adjusted again.
        # A prior motion rebuild can produce a different base, which takes precedence.
        original = affine.text
        if original == prop(node, 'series:spacing_result'):
            original = prop(node, 'series:spacing_input')
        jobs.append(dict(start=start, end=end, first=first, node=node, affine=affine, original=original,
                         path=folder/prop(node, 'resource'), label=label, record=record,
                         offsets=np.zeros(end-start), lines=None))
    return jobs


def subtitle_ink(root, nodes):
    result = []
    font = caption_measure_font()
    for start, end, entry, _ in read_timeline(root, 8):
        node = nodes[entry.get('producer')]
        if prop(node,'series:caption_top'):
            result.append((start,end,float(prop(node,'series:caption_top'))))
            continue
        text = node.find("filter[property='dynamictext']")
        if text is None:
            continue
        _, gy, _, gh, _ = positions(prop(text, 'geometry'))[-1][1]
        label = prop(text, 'argument')
        bbox = font.getbbox(label, anchor='ls')
        size = float(prop(text, 'size'))
        # The template's middle-aligned uppercase line has its baseline 0.35 em
        # under the text-box centre. MLT draws the outline around that glyph face.
        top = gy + gh/2 + .35*size + bbox[1]*size/100 - float(prop(text, 'outline', 0))/2
        affine, _ = anchors(node)
        if affine is not None:
            _, y, _, h, _ = positions(affine.text)[-1][1]
            top = y + top*h/1920
        result.append((start, end, top))
    return result


def caption_top(rows, start, end):
    # Use the upper quartile of caption ink (by exposure). A one-frame word or
    # a short fitted label should not cause a visible change of position.
    values = Counter()
    for left, right, top in rows:
        overlap = min(end, right) - max(start, left)
        if overlap > 0:
            values[round(top)] += overlap
    if not values:
        return None
    count = sum(values.values())
    seen = 0
    for value, weight in sorted(values.items()):
        seen += weight
        if seen >= count*.25:
            return value


def single_lift(upper, lower):
    # Keep a clear visual association with the headline and give breathing room
    # to the spoken word. Short, upright objects can already fill the upper gap.
    if upper < 95 or upper - lower < 50:
        return 0
    return max(0, round(min(upper-MIN_TITLE_GAP, (upper-lower-TARGET_GAP_DIFFERENCE)/2)))


def tier_bounds(job, start, end, subtitle):
    # A continuous graphic can contain a second assembly below the presenter.
    # Measure the first assembly specifically, ignoring fine connecting lines.
    frame = job['first'] + (start+end)//2 - job['start']
    rgba = read_pixels(job['path'], frame, 540)
    alpha = rgba[:, :, 3] >= 25
    _, y, _, height, _ = positions(job['original'])[-1][1]
    ys = y + np.arange(alpha.shape[0]) * height / alpha.shape[0]
    band = np.flatnonzero((alpha.sum(1) > max(3, alpha.shape[1]*.025)) & (ys < subtitle-5))
    if not band.size:
        return None
    return round(ys[band[0]]), round(ys[band[-1]]+height/alpha.shape[0])


def intervals(job, titles):
    start, end = job['start'], job['end']
    # Editorial source trims and title cues can disagree by one frame at a cut.
    # Snap those boundaries to the shot, never animate a one-frame layout change.
    hits = []
    for title in titles:
        a, b = max(start, title['start']), min(end, title['end'])
        if b-a <= 1:
            continue
        hits.append((a, b, title))
    if hits:
        a, b, title = hits[0]
        if a-start <= 3:
            hits[0] = (start, b, title)
        a, b, title = hits[-1]
        if end-b <= 3:
            hits[-1] = (a, end, title)
    cursor = start
    for a, b, title in hits:
        if a > cursor:
            yield cursor, a, None
        yield a, b, title
        cursor = b
    if end > cursor:
        yield cursor, end, None


def hold_matching_poses(job, rows):
    """Keep the same object at one height across similarly sized single-line labels."""
    # A short typing pause between two labels on the same rotating part is
    # not a new shot. Keep its centre stable while the lettering changes.
    for before, middle, after in zip(rows,rows[1:],rows[2:]):
        if (middle.get('layout')=='standalone' and middle['end']-middle['start']<=24
                and before['lines']==after['lines']==1
                and abs(before['picture_dy']-after['picture_dy'])<=24):
            dy=round((before['picture_dy']+after['picture_dy'])/2)
            delta=dy-middle['picture_dy']
            middle.update(picture_dy=dy,upper_gap=middle['upper_gap']+delta,
                          lower_gap=middle['lower_gap']-delta,layout='between_titles')
            job['offsets'][middle['start']-job['start']:middle['end']-job['start']]=dy
    i = 0
    while i < len(rows):
        group = [rows[i]]
        j = i+1
        while j < len(rows) and group[0]['picture_dy'] and rows[j]['picture_dy'] and abs(
                group[0]['picture_dy']-rows[j]['picture_dy']) <= 8:
            group.append(rows[j])
            j += 1
        if len(group) > 1:
            start, end = group[0]['start'], group[-1]['end']
            dy = round(sum(r['picture_dy']*(r['end']-r['start']) for r in group)/(end-start))
            job['offsets'][start-job['start']:end-job['start']] = dy
            for row in group:
                row['picture_dy'] = dy
        i = j


def smooth_offsets(values):
    """Add short transitions only inside the affected interval. Lock zero and cut poses."""
    values = values.copy()
    changes = list(np.flatnonzero(np.diff(values) != 0) + 1)
    edges = [0, *changes, len(values)]
    for i, edge in enumerate(changes, 1):
        a, b = values[edge-1], values[edge]
        # Approach the higher-magnitude pose inside that pose's own interval.
        if abs(b) > abs(a):
            n = min(RAMP_FRAMES, (edges[i+1]-edge)//2)
            first = edge
        else:
            n = min(RAMP_FRAMES, (edge-edges[i-1])//2)
            first = edge-n
        if n:
            for j in range(n):
                t = (j+1)/(n+1)
                values[first+j] = a + (b-a)*t*t*(3-2*t)
    return values


def apply_offsets(job):
    offsets = job['offsets']
    original = job['original']
    result = original
    if np.any(offsets):
        rows = positions(original)
        if np.all(offsets == offsets[0]):
            for _, rect in rows:
                rect[1] += offsets[0]
            result = encode(rows)
        else:
            # Generated projects use linear affine keys. Preserve each existing
            # pose and sample its exact path where a vertical adjustment needs a key.
            rows = [(int(key[:-1]) if key else 0, rect) for key, rect in rows]
            keys = [k for k, _ in rows]
            first_filter = int(next(effect for effect in job['node'].findall('filter')
                               if effect.find("property[@name='transition.rect']") is not None).get('in', '0'))
            first = job['first'] - first_filter
            v = smooth_offsets(offsets)
            changed = np.flatnonzero(np.abs(np.diff(v)) > .0001)
            ticks = sorted(set(keys) | {first, first+len(v)-1}
                           | {first+int(t)+k for t in changed for k in (0, 1)})
            output = []
            for f in ticks:
                i = max(0, bisect_right(keys, f)-1)
                rect = np.array(rows[i][1])
                if i+1 < len(keys) and f > keys[i]:
                    rect += (np.array(rows[i+1][1])-rect)*(f-keys[i])/(keys[i+1]-keys[i])
                rect[1] += v[min(len(v)-1, max(0, f-first))]
                output.append((f'{f}=', rect))
            result = encode(output)
    affine = job['affine']
    if result != original:
        assign(job['node'], 'series:spacing_input', original)
        assign(job['node'], 'series:spacing_result', result)
    else:
        for name in ('series:spacing_input', 'series:spacing_result'):
            element = job['node'].find(f"property[@name='{name}']")
            if element is not None:
                job['node'].remove(element)
    affine.text = result


def fit_headline(title, pictures, folder):
    """Use one stable type size over all the shots sharing this reveal."""
    from typewriter import title_movie
    node = title['node']
    if prop(node, 'series:title_lane') or prop(node, 'series:custom_title'):
        return
    style, _, label = title['label'].partition('·')
    style, label = style.strip(), label.strip()
    if style not in ('B','C') or not label:
        return
    overlaps = [p for p in pictures if min(title['end'],p['end'])-max(title['start'],p['start']) >= 2]
    if not overlaps:
        return
    top = min(p['record']['settled_ink'][1] for p in overlaps)
    room = top - TEXT[1] - 38
    if room < 125 or any(p['record']['settled_ink'][3] > 960 for p in overlaps):
        return
    path = folder / title['record']['source']
    meta = path.with_suffix('.json')
    if not meta.is_file():
        return
    data = json.loads(meta.read_text(encoding='utf-8-sig'))
    if data.get('qualifier') or data.get('sweep_frames') or data.get('metal'):
        return
    duration = max(data.get('duration', 0), title['first']+title['end']-title['start'])
    movie, info = title_movie(folder/'媒体/自适应花字',label,style,duration,fit_height=room)
    width, height = info['width'], info['height']
    # Fourteen pixels of alpha surround the finished text. Anchor the bottom to the image.
    y = top - 38 - height + 14
    title['original'] = encode([('',[(1080-width)/2, y, width, height, 1])])
    assign(node,'resource',movie.relative_to(folder).as_posix())
    title.update(path=movie, lines=len(info['lines']), fitted_bottom=top-38, rows=info['lines'])


def balance_layout(project, output=None):
    project = Path(project).resolve(strict=True)
    output = Path(output).resolve() if output else project
    root = ET.parse(project).getroot()
    folder = project.parent
    base = json.loads((folder/'work/参考动效.json').read_text(encoding='utf-8-sig'))
    report = {(c['start'], c['end'], c['label']): c for c in base['clips']}
    nodes = {n.get('id'): n for n in root if n.get('id')}
    titles = track_jobs(root, 6, nodes, report, folder)
    pictures = track_jobs(root, 4, nodes, report, folder)
    captions = subtitle_ink(root, nodes)
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda title: fit_headline(title,pictures,folder), titles))
        fixed = [t for t in titles if t['lines'] is None]
        for title, lines in zip(fixed, pool.map(finished_lines, fixed)):
            title['lines'] = lines
    measurements = []
    for picture in pictures:
        first_measurement = len(measurements)
        role = picture['record']['role']
        _, top, _, bottom = picture['record']['settled_ink']
        for start, end, title in intervals(picture, titles):
            lines = title['lines'] if title else None
            row = dict(start=start, end=end, picture=picture['label'], title=title['label'] if title else None,
                       lines=lines, picture_dy=0, title_dy=0)
            measurements.append(row)
            if title and 'fitted_bottom' in title:
                subtitle = caption_top(captions,start,end)
                if role == 'opening' and subtitle is not None and not prop(picture['node'],'series:approved_placement'):
                    lift = max(0, min(34, round((top-title['fitted_bottom']-subtitle+bottom)/2)))
                    picture['offsets'][:] = -lift
                    row['picture_dy'] = -lift
                row.update(layout='adaptive', rows=title['rows'], upper_gap=top-title['fitted_bottom']+row['picture_dy'],
                           lower_gap=subtitle-bottom-row['picture_dy'] if subtitle is not None else None)
                continue
            if prop(picture['node'],'series:approved_placement') or role not in ('car', 'group', 'part', 'diagram'):
                continue
            subtitle = caption_top(captions, start, end)
            if subtitle is None:
                continue
            # For a standalone part the usable upper field belongs to the product,
            # even when a title shares only a different portion of the same shot.
            if title is None and role in ('part','car','diagram') and end-start>=18 and bottom < subtitle + 6:
                usable_top = (ACTION[1] + TEXT[1]) / 2
                offset = min(0, round((usable_top + subtitle - top - bottom) / 2))
                picture['offsets'][start-picture['start']:end-picture['start']] = offset
                row.update(picture_dy=offset, upper_gap=round(top+offset-usable_top),
                           lower_gap=round(subtitle-bottom-offset), layout='standalone')
                continue
            if lines != 1:
                continue
            title_bottom = title['record']['settled_ink'][3]
            dual_tier = bottom > subtitle+100
            bounds = tier_bounds(picture, start, end, subtitle) if dual_tier else (top, bottom)
            if bounds is None:
                continue
            upper, lower = bounds[0]-title_bottom, subtitle-bounds[1]
            lift = single_lift(upper, lower)
            row.update(upper_gap=upper, lower_gap=lower, dual_tier=dual_tier)
            if dual_tier:
                # The lower assembly and the through-line must retain their own
                # registration. Take some slack out of the upper text lane instead.
                down = min(34, lift)
                if down:
                    lo, hi = max(0, start-title['start']), min(len(title['offsets']), end-title['start'])
                    title['offsets'][lo:hi] = down
                    row['title_dy'] = down
            elif lift:
                picture['offsets'][start-picture['start']:end-picture['start']] = -lift
                row['picture_dy'] = -lift
        hold_matching_poses(picture, measurements[first_measurement:])
    for job in pictures+titles:
        apply_offsets(job)
    stream = BytesIO()
    ET.ElementTree(root).write(stream, encoding='utf-8', xml_declaration=True)
    if output.parent != folder:
        # Relative Shotcut resources resolve against the chosen output's parent.
        # Allow a prepared project folder (copied or linked media), not a broken export.
        for node in nodes.values():
            for field in ('resource', 'series:source'):
                res = prop(node, field)
                if res and (folder/res).is_file() and not (output.parent/res).is_file():
                    raise FileNotFoundError(f'Output folder is missing project media: {res}')
    audit = dict(frames=base['frames'], titles=len(titles), intervals=measurements,
                 transition_frames=RAMP_FRAMES)
    atomic_write(output, stream.getvalue())
    atomic_write(output.parent/'work/花字构图.json',
                 (json.dumps(audit, indent=2, ensure_ascii=False)+'\n').encode('utf-8'))
    return audit


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path)
    parser.add_argument('--output', type=Path, help='Write a revised timeline beside its project media.')
    args = parser.parse_args()
    result = balance_layout(args.project, args.output)
    print(f"{result['titles']} 处花字，已调整 {sum(bool(s['picture_dy'] or s['title_dy']) for s in result['intervals'])} 个构图区间。")
