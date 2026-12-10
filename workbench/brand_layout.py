"""Lay out a separate manufacturer emblem behind its vehicle in the 1080×1920 timeline."""
import hashlib
import json
from frame_guides import ACTION, TEXT
import os
from pathlib import Path
import re
import tempfile

from PIL import Image


BRAND_ASSETS = Path(__file__).parent / "assets/brands"
EMBLEM = re.compile(r"车标|车徽|品牌标志|品牌徽标|(?:brand|car|manufacturer)\s+(?:logo|emblem|badge)|\blogo\b|\bemblem\b", re.I)
VEHICLE = re.compile(r"主车|整车|车身|车子|车辆|车顶|原厂外观|前[侧方]?\s*45|完整.{0,18}(?:车|SUV|sedan)|(?:车标|车徽)\s*[与和＋+]\s*车|\b(?:vehicle|car|sedan|SUV)\b",re.I)
NEGATED = re.compile(r"(?:不(?:用|加|要|显示|出现|放|展示)?|没有|无|去掉|omit |without |no )\s*(?:品牌)?(?:突出|任何)?\s*(?:车标|车徽|logo|emblem)",re.I)


def badge_cue(scene, description, number):
    """A trim badge close-up and a manufacturer's logo/car portrait are separate shots."""
    text = scene.get("visual", "").split("人物")[0]
    for clause in re.split(r"[。；;]|，再切|→", text if number == 1 else description):
        if _emblem_pair(clause):
            return True
    return False


def _emblem_pair(text):
    if not (EMBLEM.search(text) and VEHICLE.search(text)) or NEGATED.search(text):
        return False
    detail = re.search(r"F\s*SPORT|尾标|轮毂标|徽标特写|车标特写|badge close.?up",text,re.I)
    return not detail or bool(re.search(r"上方|背后|车后|整车[＋+]|定格|整体甩入|behind|above the",text,re.I))


def known_emblem(title):
    """Use a series asset only if the production title identifies a single matching make."""
    hits=[key for key,pattern in (("lexus",r"雷克萨斯|凌志|\bLexus\b"),("bmw",r"宝马|\bBMW\b"))
          if re.search(pattern,title,re.I)]
    if len(hits)!=1:
        return None
    # A comparison title may mention a supported marque as the competing vehicle.
    if re.search(r"\b(?:vs|versus|Toyota|Subaru|Honda|Acura|Mazda|Nissan|Infiniti|Ford|Chevrolet|Dodge|Porsche|Audi|Mercedes|Volvo|Polestar|Volkswagen|Hyundai|Kia)\b|对比|对决|比较|丰田|斯巴鲁|本田|讴歌|马自达|日产|福特|保时捷|奥迪|奔驰|沃尔沃",title,re.I):
        return None
    path=BRAND_ASSETS/(hits[0]+".png")
    return path if path.is_file() else None


VEHICLE_ALPHA_FLOOR = 16


def _trim(path, *, alpha_floor=1):
    with Image.open(path) as original:
        image=original.convert("RGBA")
    alpha=image.getchannel("A")
    bounds=alpha.getbbox()
    if bounds and alpha_floor>1:
        visible=alpha.point(lambda a:255 if a>=alpha_floor else 0).getbbox()
        # Tune width to perceptible paint and wheels; preserve the complete grounding shadow vertically.
        bounds=(visible[0],bounds[1],visible[2],bounds[3]) if visible else None
    if bounds is None:
        raise ValueError(f"车标或主车素材没有可见内容：{path}")
    return image.crop(bounds)


def trim_vehicle(path):
    """Exclude practically transparent margins when sizing; retain soft shadows inside."""
    return _trim(path,alpha_floor=VEHICLE_ALPHA_FLOOR)


def _width(image, width):
    size=(width,max(1,round(width*image.height/image.width)))
    return image.convert("RGBa").resize(size,Image.Resampling.LANCZOS).convert("RGBA")


# Finished-frame coordinates for the 1080 × 1920 series template.
BADGE_SAFE_TOP = TEXT[1]
CAR_BASELINE = 848
BADGE_ROOF_OVERLAP = .15


def brand_stack(vehicle, emblem=None, title=False, *, max_car_width=820):
    """Fit the emblem above the visible roof; reserve a separate horizontal lane for a CTA."""
    from math import ceil

    car_width = min(max_car_width, max(1, round(566 * vehicle.width / vehicle.height)))
    if emblem is not None:
        # Tall vehicles may otherwise consume the entire safe region.
        min_badge_height = min(110, car_width * .72 * emblem.height / emblem.width)
        headroom = ceil(min_badge_height * (1 - BADGE_ROOF_OVERLAP))
        car_width = min(car_width, max(1, int((CAR_BASELINE - BADGE_SAFE_TOP - headroom)
                                               * vehicle.width / vehicle.height)))
    car = _width(vehicle, car_width)
    car_xy = ((1080 - car.width) // 2, CAR_BASELINE - car.height)
    if emblem is None:
        return car, car_xy, None, None, None

    roof_mask = car.getchannel("A").point(lambda a: 255 if a >= VEHICLE_ALPHA_FLOOR else 0)
    roof = car_xy[1] + roof_mask.getbbox()[1]
    max_height = max(1, ceil((roof - BADGE_SAFE_TOP) / (1 - BADGE_ROOF_OVERLAP)))
    badge_width = min(round(car_width * (.50 if title else .72)),
                      max(1, round(max_height * emblem.width / emblem.height)))
    badge = _width(emblem, max(1, badge_width))
    badge_top = max(BADGE_SAFE_TOP, roof - round(badge.height * (1 - BADGE_ROOF_OVERLAP)))
    badge_left = (1080 - badge.width) // 2
    title_rect = None
    if title:
        # Keep the badge over the car and leave readable room to its left.
        badge_left = TEXT[2] - 2 - badge.width
        tw, th = title if isinstance(title, (tuple, list)) else (614, 168)
        title_room = max(1, min(141, roof - BADGE_SAFE_TOP - 8))
        scale = min(1, (badge_left - TEXT[0] - 18) / tw, title_room / th)
        w, h = max(1, round(tw * scale)), max(1, round(th * scale))
        title_top = max(BADGE_SAFE_TOP, min(315 - h // 2, roof - h - 8))
        title_rect = [TEXT[0], title_top, w, h]
    return car, car_xy, badge, (badge_left, badge_top), title_rect


def save_brand_layers(target, car, car_xy, badge, badge_xy):
    """Keep the foreground registration available to the motion pass, including on a shared project."""
    sidecar=target.with_suffix('.layers.json')
    with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
        def store_layer(image, xy, suffix):
            path=target.with_suffix('.'+suffix+'.png')
            if not path.is_file():
                pending=Path(scratch)/path.name
                image.save(pending)
                os.replace(pending,path)
            return {'path':path.name,'box':[int(xy[0]),int(xy[1]),image.width,image.height]}
        data=store_layer(car,car_xy,'car')
        if badge is not None:
            data['underlay']=store_layer(badge,badge_xy,'badge')
        pending=Path(scratch)/sidecar.name
        pending.write_text(json.dumps(data,ensure_ascii=False), encoding='utf-8')
        os.replace(pending,sidecar)


def prepare_brand(path, cue, asset_dir, cache, scene, *, opening=False, closing=False, has_title=False):
    """Return (transparent group, absolute screen rectangle, optional title rectangle)."""
    if cue.get("kind","stage") != "stage" or cue.get("mobile_ready"):
        return None
    path=Path(path)
    brand=cue.get("brand")
    if brand:
        if not brand.get('emblem'):
            return None
        emblem_path=Path(asset_dir)/brand["emblem"]
        supplied=cue.get('vehicle') or brand.get('vehicle')
        if isinstance(supplied,dict):
            supplied=supplied.get('path')
        vehicle_path=Path(asset_dir)/supplied if supplied else path
    else:
        # Early Lexus manifests baked the undersized badge into these two PNGs.
        # Rebuild from the matching source photographs if they travel with that asset.
        stem=re.sub(r"^[a-f0-9]{12}_","",path.stem)
        if stem not in ("01_open","17_close") or not badge_cue(scene,"",1):
            return None
        parts=path.parent/"部件"
        emblem_path=parts/"badge.png"
        vehicle_path=canonical_profile(cue,path,asset_dir,scene)
        if not (emblem_path.is_file() and vehicle_path and vehicle_path.is_file()):
            return None
    emblem,vehicle=_trim(emblem_path),trim_vehicle(vehicle_path)
    if opening or closing:
        car, (car_left, car_top), badge, (badge_left, badge_top), title_rect = brand_stack(
            vehicle, emblem, title=has_title)
    else:
        # In-story brand cards keep the series layout and their right-hand title lane.
        top = BADGE_SAFE_TOP
        car_width = min(820, round((848 - top) / (vehicle.height / vehicle.width
                        + .713 * .722 * emblem.height / emblem.width)))
        car = _width(vehicle, max(1, car_width))
        badge = _width(emblem, max(1, round(car_width * .722)))
        reveal = round(badge.height * .713)
        badge_top = max(top, round((848 + top - max(badge.height, reveal + car.height)) / 2))
        car_top = badge_top + reveal
        car_left = max(ACTION[0],(457 if has_title else 540) - car.width // 2)
        badge_left = max(TEXT[0],(422 if has_title else 540) - badge.width // 2)
        title_rect = None
        if has_title:
            x = max(650, badge_left + badge.width + 12)
            tw, th = has_title if isinstance(has_title, (tuple, list)) else (614, 168)
            scale = min((TEXT[2] - x) / tw, 121 / th, 1)
            title_rect = [x, TEXT[1]+4, max(1, round(tw * scale)), max(1, round(th * scale))]
    x, y = min(car_left, badge_left), min(car_top, badge_top)
    group_width = max(car_left + car.width, badge_left + badge.width) - x
    group_height = max(car_top + car.height, badge_top + badge.height) - y
    rect = [x, y, group_width, group_height]
    badge_xy = (badge_left - x, badge_top - y)
    car_xy = (car_left - x, car_top - y)
    digest=hashlib.sha256(b"brand-roof-spacing-v1")
    digest.update(bytes([VEHICLE_ALPHA_FLOOR]))
    for source in (emblem_path,vehicle_path):
        digest.update(hashlib.sha256(source.read_bytes()).digest())
    digest.update(str((rect,badge_xy,car_xy)).encode())
    cache=Path(cache);cache.mkdir(parents=True,exist_ok=True)
    target=cache/("brand_"+digest.hexdigest()[:20]+".png")
    if not target.exists():
        result=Image.new("RGBA",(group_width,group_height))
        result.alpha_composite(badge,badge_xy)
        result.alpha_composite(car,car_xy)
        with tempfile.TemporaryDirectory(dir=cache) as scratch:
            temp=Path(scratch)/"composite.png"
            result.save(temp)
            os.replace(temp,target)
    if opening or closing:
        save_brand_layers(target,car,car_xy,badge,badge_xy)
    return target,rect,title_rect


DEFAULT_VIEW = 'front_45'
VIEW_FILES = {
    'front_45': ('front.png', '00_front_45.png'),
    'side': ('side.png', '00_side.png'),
    'rear_45': ('rear.png', '00_rear_45.png'),
}
LEGACY_CAR_STEMS = {'01_open', '01_sleeper', '02_identity', '09_output', '14_side', '14_rear', '14_front', '17_close'}


def first_setup(scene):
    return re.split(r'[。；;→]|，(?:再|随后|接着|然后|后半)', scene.get('visual', '').split('人物')[0], 1)[0]


def explicit_view(text):
    """Return a requested shot, leaving a plain whole-car description unspecified."""
    text = re.sub(r'(?:不要|不用|不做|避免|无)\s*(?:全屏)?(?:实拍|实景|近景|局部|特写|(?:纯|正)?侧面)|(?:without|no) (?:close[- ]?up|live[- ]action|side (?:view|profile))', '', text, flags=re.I)
    for view, pattern in (
        ('full', r'全屏|实拍|实景|full[- ]?screen|live[- ]action'),
        ('detail', r'特写|近景|局部|(?:车身|底盘|动力系统)透视|透视(?:动力|底盘|引擎|发动机|传动|机械|结构)|剖面|剖视|close[- ]?up|detail shot|cutaway|cross[- ]section'),
        ('rear_45', r'后(?:侧面?|方)?\s*(?:45|四十五)|后侧(?:视角|面)|rear.{0,12}(?:45|three[- ]quarter|3/4)'),
        ('front_45', r'前(?:侧面?|方)?\s*(?:45|四十五)|前侧(?:视角|面)|(?:车头|格栅).{0,10}(?:和|及|与|、)侧面|front.{0,12}(?:45|three[- ]quarter|3/4)'),
        ('side', r'正侧|侧面|侧视|side[ -](?:profile|view|on)|(?<![a-z])profile view'),
    ):
        if re.search(pattern,text,re.I):
            return view
    return None


def opening_view(scene):
    return explicit_view(first_setup(scene)) or DEFAULT_VIEW


def canonical_profile(cue, path, asset_dir, scene):
    """Resolve the same isolated vehicle used for the opening, returns and closing."""
    if cue.get('kind', 'stage') != 'stage' or cue.get('mobile_ready'):
        return None
    if any(cue.get(key) for key in ('parts', 'flow', 'callouts', 'technical_hold', 'parts_flow', 'detail')):
        return None
    role = cue.get('subject')
    if role not in (None, 'hero', 'vehicle', 'main_vehicle') or cue.get('view') in ('detail', 'closeup', 'cutaway', 'full'):
        return None
    path, directory = Path(path), Path(asset_dir)
    brand = cue.get('brand') or {}
    vehicle = cue.get('vehicle') or brand.get('vehicle')
    if isinstance(vehicle, dict):
        vehicle = vehicle.get('path')
    if vehicle:
        candidate = directory / vehicle
    else:
        stem = re.sub(r'^[a-f0-9]{12}_', '', path.stem)
        source_aliases={'00_side','00_reference','00_front_45','00_rear_45','side','profile','rear','front'}
        if stem in LEGACY_CAR_STEMS or stem in source_aliases:
            # 14_side etc. are IDs from an older flattened layout. Only an actual
            # shot direction (or a hand-authored view) selects the side photograph.
            view = cue.get('view') or explicit_view(cue.get('description','')) or opening_view(scene)
            if view not in VIEW_FILES:
                return None
            part, generated = VIEW_FILES[view]
            candidates=[path.parent/'部件'/part, directory/'部件'/part, directory/'parts'/part,
                        path.parent/generated, directory/generated]
            if stem in source_aliases:
                matching={Path(part).stem,Path(generated).stem}
                if view=='side':
                    matching.update(('00_reference','profile'))
                if stem in matching:
                    candidates.insert(0,path)
                candidates.extend((path.parent/part,directory/part))
            candidate=next((p for p in candidates if p.is_file()),None)
            if candidate is None and stem in source_aliases:
                raise FileNotFoundError(f"整车镜头需要 {view} 的抠图。请补充 {generated} 或在画面清单的 vehicle 字段指定底图：{path.parent}")
            if candidate is None:
                return None
        elif role or brand or cue.get('view') in VIEW_FILES:
            candidate = path
        else:
            return None
    if candidate.suffix.lower() not in ('.png', '.webp', '.tif', '.tiff') or not candidate.is_file():
        return None
    with Image.open(candidate) as image:
        if not cue.get('allow_rectangular_vehicle') and image.convert('RGBA').getchannel('A').getextrema()[0] == 255:
            return None
    return candidate


def opening_assets(cue, path, asset_dir, cache, scene, *, frames, badge_until):
    """Bake a single held angle at 76% net body width, above the subtitle lane."""
    from functools import lru_cache
    import subprocess
    import numpy as np
    from shotcut import media_tool

    car_path = canonical_profile(cue, path, asset_dir, scene)
    if not car_path or frames < 1 or opening_view(scene) in ('detail', 'full'):
        return None
    directory, cache, path = Path(asset_dir), Path(cache), Path(path)
    brand = cue.get('brand') or {}
    emblem_path = directory / brand['emblem'] if brand.get('emblem') else None
    if emblem_path is None and badge_cue(scene, str(cue.get('description', '')), 1):
        choices = (path.parent/'部件/badge.png', directory/'部件/badge.png',
                   directory/'parts/badge.png', directory/'00_emblem.png')
        emblem_path = next((p for p in choices if p.is_file()), None)
    if emblem_path and not emblem_path.is_file():
        raise FileNotFoundError(emblem_path)
    badge_until = max(0, min(frames, int(badge_until if badge_until is not None else frames)))
    emblem = _trim(emblem_path) if emblem_path and badge_until else None
    max_w=846 if cue.get('torqlyn_power_hook') else 820
    car, (car_x, car_top), badge, badge_xy, _ = brand_stack(trim_vehicle(car_path), emblem,max_car_width=max_w)
    rect = [0, ACTION[1] - 1, 1080, 850 - (ACTION[1] - 1)]
    car_y = car_top - rect[1]
    cache.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(b'single-car-opening-guides-2026-v2')
    key.update(bytes([VEHICLE_ALPHA_FLOOR]))
    for p in (car_path, emblem_path):
        if p:
            key.update(hashlib.sha256(p.read_bytes()).digest())
    key.update(str((frames, badge_until,max_w,'complete-first-frame' if cue.get('torqlyn_power_hook') else 'slide')).encode())
    target = cache / ('opening_' + key.hexdigest()[:20] + '.mov')
    save_brand_layers(target,car,(car_x,car_y),badge,(badge_xy[0],badge_xy[1]-rect[1]) if badge is not None else None)
    if target.is_file():
        return target, rect
    fade = min(9, badge_until // 3) if badge_until < frames and not cue.get('torqlyn_power_hook') else 0
    shine_start = min(81, badge_until // 2)
    shine = badge is not None and badge_until >= 48
    if shine:
        original = np.asarray(badge)
        yy, xx = np.indices((badge.height, badge.width))
        diagonal = xx + .36 * (yy - badge.height / 2)
    shifts = () if cue.get('torqlyn_power_hook') else (-108, -78, -44, -18, 0, 7, 6, 2)
    @lru_cache(maxsize=4)
    def pixels(shift, has_badge, glint, opacity):
        frame = Image.new('RGBA', tuple(rect[2:]))
        if has_badge:
            stamp = badge
            if glint >= 0:
                center = -170 + glint / 15 * (badge.width + 340)
                delta = diagonal - center
                level = .48*np.exp(-.5*(delta/22)**2) + .11*np.exp(-.5*(delta/58)**2)
                data = original.copy()
                data[:,:,:3] = (original[:,:,:3] + (255-original[:,:,:3])*level[:,:,None]).astype('uint8')
                stamp = Image.fromarray(data)
            if opacity < 1:
                stamp = stamp.copy()
                stamp.putalpha(badge.getchannel('A').point(lambda a: round(a*opacity)))
            frame.alpha_composite(stamp, (badge_xy[0] + shift, badge_xy[1] - rect[1]))
        frame.alpha_composite(car, (car_x+shift, car_y))
        return frame.tobytes()
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        out = Path(tmp)/'opening.mov'
        args = [media_tool('ffmpeg'), '-v','error','-y','-f','rawvideo','-pix_fmt','rgba',
                '-s',f'{rect[2]}x{rect[3]}','-r','30','-i','pipe:0','-an','-c:v','qtrle','-g','120',
                '-pix_fmt','argb','-threads','1',str(out)]
        with subprocess.Popen(args, stdin=subprocess.PIPE) as encoder:
            try:
                for f in range(frames):
                    opacity = min(1, max(0,(badge_until-f)/fade)) if fade else 1
                    glint = f-shine_start if shine and shine_start <= f <= shine_start+15 else -1
                    encoder.stdin.write(pixels(shifts[f] if f<len(shifts) else 0,
                                               badge is not None and f < badge_until, glint, opacity))
            finally:
                encoder.stdin.close()
            if encoder.wait():
                raise RuntimeError('整车开场渲染失败')
        os.replace(out,target)
    return target, rect
