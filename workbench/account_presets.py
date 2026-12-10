"""Local, versioned account character presets. Projects own a copy of their inputs."""
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from PIL import Image
from file_lock import file_lock


# Flat corner colors sampled from regular (non-fullscreen) shots in two and three
# archived episodes respectively. The blue preset uses the majority sample.
STYLES = {
    'torqlyncars': dict(label='红帽 · Torqlyncars', ip_policy='flexible', style_label='暖灰底 · 保留口播大小写',
                        background_rgb=[204, 197, 196], caption_case='source', reference_count=2),
}
SINGLE = ('front', 'performance_video')
MULTI = ('poses', 'expressions', 'action_clips')
FIELDS = SINGLE + MULTI
DIGEST = re.compile('[a-f0-9]{64}')
IMAGE_EXT = {'.png', '.jpg', '.jpeg', '.webp'}
VIDEO_EXT = {'.mp4', '.mov', '.webm'}
BUILTINS = Path(__file__).resolve().parent / 'assets' / 'account_presets'


def _factory(key):
    """Read-only install assets; a saved local identity always takes precedence."""
    container = BUILTINS / key
    record = container / 'identity.json'
    if not record.is_file():
        return None, None
    if container.resolve() != container:
        raise ValueError('内置账号素材目录无效。')
    return container, _sha(_file(container, 'identity.json'))


def _root(projects, key):
    if key not in STYLES:
        raise ValueError('账号预设不存在，请重新选择。')
    base = Path(projects).resolve()
    root = base / '.account-presets' / key
    if root.resolve() != root:
        raise ValueError('账号预设文件夹无效。')
    return root


def _file(base, relative):
    base = Path(base).resolve(strict=True)
    if not isinstance(relative, str) or ':' in relative or Path(relative).is_absolute():
        raise ValueError('账号素材路径无效。')
    path = (base / relative).resolve(strict=True)
    if not path.is_relative_to(base) or not path.is_file():
        raise ValueError('账号素材路径无效。')
    return path


def _current(root):
    f = root / 'current.json'
    if not f.is_file():
        return None
    data = json.loads(_file(root, 'current.json').read_text(encoding='utf-8'))
    key = data.get('ip_revision')
    if not isinstance(key, str) or not DIGEST.fullmatch(key):
        raise ValueError('已保存的账号形象记录损坏，请重新设置。')
    return key


def list_presets(projects):
    rows = []
    for key, style in STYLES.items():
        revision = _current(_root(projects, key))
        _,builtin_revision = (None,None) if revision else _factory(key)
        rows.append(dict(id=key, **style, style_version=1, has_ip=bool(revision or builtin_revision),
                         ip_revision=revision or builtin_revision,
                         ip_origin='saved' if revision else ('factory' if builtin_revision else None)))
    return rows


def _sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _entries(manifest, project):
    files = {}
    boxes = {}
    for field in FIELDS:
        values = manifest.get(field) or []
        if field in SINGLE and isinstance(values, str):
            values = [values]
        if not isinstance(values, list):
            raise ValueError('人物素材列表无效。')
        items = []
        for i, value in enumerate(values):
            p = _file(project, value)
            ext = p.suffix.lower()
            if ext not in (VIDEO_EXT if field in ('performance_video', 'action_clips') else IMAGE_EXT):
                raise ValueError('人物素材扩展名无效。')
            name = f'{field}/{i+1:02}{ext}'
            items.append(dict(path=name, sha256=_sha(p)))
            if value in (manifest.get('mouth_boxes') or {}):
                boxes[name] = manifest['mouth_boxes'][value]
        files[field] = items
    return dict(files=files, mouth_boxes=boxes, action_roles=manifest.get('action_roles') or [])


def apply_preset(project, manifest, form):
    """Call after reading the multipart fields and validating uploaded files."""
    key = form.get('account_preset', '')
    save = form.get('save_account_ip', '')
    if save not in ('', '0', '1'):
        raise ValueError('账号形象保存选项无效。')
    if not key:
        if save == '1':
            raise ValueError('保存默认形象前请先选择账号。')
        return
    project = Path(project).resolve()
    root = _root(project.parent, key)
    style = STYLES[key]
    revision = _current(root)
    factory,builtin_revision = (None,None) if revision else _factory(key)
    uploaded = bool(manifest.get('front'))
    if not uploaded and any(manifest.get(f) for f in FIELDS if f != 'front'):
        raise ValueError('单独更新动作或表情时，请同时选择该形象的正面图。')
    if save == '1' and not uploaded:
        raise ValueError('请上传要保存为账号默认形象的正面图。')
    if not uploaded and not (revision or factory):
        raise ValueError(f'{style["label"]} 尚未设置默认 IP，请上传此账号的 IP 正面图。')
    if style['ip_policy'] == 'fixed' and uploaded and save != '1':
        raise ValueError('蓝帽账号使用固定 IP。要更换默认形象，请明确勾选保存为本账号默认 IP。')
    manifest.update(account_preset=key, account_style=dict(**style, style_version=1),
                    account_ip_origin='uploaded' if uploaded else ('saved' if revision else 'factory'),
                    save_account_ip=save == '1', account_ip_previous=revision)
    if not uploaded:
        container = root / revision if revision else factory
        if container.resolve() != container:
            raise ValueError('账号形象记录路径无效。')
        data = json.loads(_file(container, 'identity.json').read_text(encoding='utf-8'))
        annotations = {}
        for f in FIELDS:
            paths = []
            for i, item in enumerate(data['files'][f]):
                source = _file(container, item['path'])
                dest = project/'inputs'/'account-ip'/f/(f'{i+1:02}'+ source.suffix)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)
                if _sha(dest) != item['sha256']:
                    raise ValueError('账号形象文件已发生变化，请重新保存该组素材。')
                rel = dest.relative_to(project).as_posix()
                paths.append(rel)
                if item['path'] in data['mouth_boxes']:
                    annotations[rel] = data['mouth_boxes'][item['path']]
            if f in MULTI:
                manifest[f] = paths
            elif paths:
                manifest[f] = paths[0]
        manifest['mouth_boxes'] = annotations
        manifest['action_roles'] = data.get('action_roles') or []
        if manifest['action_roles'] and 'action_roles' not in form:
            form['action_roles'] = json.dumps(manifest['action_roles'])
        manifest['account_ip_revision'] = revision or builtin_revision
    if not manifest.get('background'):
        bg = project/'inputs'/'account-style'/'background.png'
        bg.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGB',(108,192),tuple(style['background_rgb'])).save(bg)
        manifest['background'] = bg.relative_to(project).as_posix()


def commit_default_ip(project, manifest):
    """Publish an immutable, content-addressed snapshot after a successful preview."""
    if not manifest.get('save_account_ip'):
        return
    project = Path(project).resolve()
    key = manifest['account_preset']
    root = _root(project.parent, key)
    data = _entries(manifest, project)
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
    revision = hashlib.sha256(raw).hexdigest()
    root.mkdir(parents=True, exist_ok=True)
    with file_lock(root/'update.lock'):
        now = _current(root)
        if now == revision:
            return
        if now != manifest.get('account_ip_previous'):
            raise ValueError('此账号的默认形象刚刚已由另一份预览更新，请刷新后重试。')
        dest = root / revision
        with tempfile.TemporaryDirectory(dir=root) as temp:
            temp = Path(temp)
            stage = temp / 'identity'
            stage.mkdir()
            if not dest.exists():
                for field, items in data['files'].items():
                    values = manifest.get(field) or []
                    if field in SINGLE and values:
                        values = [values]
                    for src, item in zip(values, items, strict=True):
                        f = stage / item['path']
                        f.parent.mkdir(parents=True,exist_ok=True)
                        shutil.copyfile(_file(project, src), f)
                        if _sha(f) != item['sha256']:
                            raise ValueError('素材在保存时发生变化，请重试。')
                (stage/'identity.json').write_bytes(raw)
                os.rename(stage, dest)
            pointer = temp/'current.json'
            pointer.write_text(json.dumps(dict(ip_revision=revision)), encoding='utf-8')
            os.replace(pointer, root/'current.json')
