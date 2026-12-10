"""Make portable, movable presenter layers for Jianying. Source media stays untouched."""
import hashlib
import json
import os
from fractions import Fraction
from pathlib import Path
import subprocess
import tempfile

import numpy as np
from PIL import Image

from file_lock import file_lock
from shotcut import media_tool, alpha_decoder

# Version is part of the cache key. 11.9.3 on Windows exposed RGB where alpha
# was nearly zero; a ProRes transcode which merely cleared alpha==0 did not fix it.
VERSION = 'jianying-presenter-alpha32-soft64-prores4444-v1'
TRACKS = frozenset(('人物', '实景人物'))
_lut = np.arange(256, dtype=float)
_lut[:33] = 0
_lut[33:64] *= (np.arange(33, 64)-32)/32
ALPHA = np.rint(_lut).astype(np.uint8)


def clean_frame(rgba):
    """Return a new straight RGBA frame. Preserve ink and all alpha >=64."""
    out = np.asarray(rgba, dtype=np.uint8).copy()
    out[..., 3] = ALPHA[out[..., 3]]
    out[out[..., 3] == 0, :3] = 0
    return out


def _sha(file):
    with file.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _probe(file):
    cmd = [media_tool('ffprobe'), '-v','error','-select_streams','v:0',
           '-show_entries','stream=codec_name,profile,pix_fmt,width,height,r_frame_rate,avg_frame_rate,nb_frames,duration:stream_tags=alpha_mode',
           '-of','json',str(file)]
    return next(iter(json.loads(subprocess.check_output(cmd))['streams']), {})


def _video_rate(info):
    fmt = (info.get('pix_fmt') or '').lower()
    visible_alpha = fmt.startswith(('yuva','gbrap','rgba','bgra','argb','abgr','ya8','ya16','ayuv','vuya'))
    if not visible_alpha and not alpha_decoder(info):
        return None
    # Only resample a frame-based source with a known constant cadence. Leave
    # unrelated VFR footage as supplied instead of changing its timing.
    try:
        rate = Fraction(info['r_frame_rate'])
        avg = info.get('avg_frame_rate')
        if rate <= 0 or (avg and avg != '0/0' and Fraction(avg) != rate):
            return None
        if info.get('nb_frames','N/A')!='N/A' and info.get('duration','N/A')!='N/A':
            if abs(float(info['duration'])*float(rate)-int(info['nb_frames']))>0.51:
                return None
        return str(rate)
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None


def _encode(source, dest, info, rate):
    ff = media_tool('ffmpeg')
    w, h = info['width'], info['height']
    read = [ff,'-nostdin','-v','error','-threads','1',*alpha_decoder(info),'-i',str(source),
            '-map','0:v:0','-an','-fps_mode','passthrough','-threads','1','-f','rawvideo','-pix_fmt','rgba','pipe:1']
    write = [ff,'-nostdin','-v','error','-y','-f','rawvideo','-s',f'{w}x{h}','-r',rate,
             '-pix_fmt','rgba','-i','pipe:0','-an',
             '-vf','scale=in_range=pc:out_range=tv:out_color_matrix=bt709,format=yuva444p10le',
             '-c:v','prores_ks','-profile:v','4','-alpha_bits','16','-color_range','tv',
             '-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709','-threads','3',
             '-movflags','+faststart',str(dest)]
    dec = subprocess.Popen(read, stdout=subprocess.PIPE)
    enc = None
    n = 0
    try:
        enc = subprocess.Popen(write, stdin=subprocess.PIPE)
        while True:
            buf = dec.stdout.read(w*h*4)
            if not buf:
                break
            if len(buf) != w*h*4:
                raise ValueError('人物素材解码帧不完整')
            enc.stdin.write(clean_frame(np.frombuffer(buf,np.uint8).reshape(h,w,4)))
            n += 1
        enc.stdin.close()
        dec.stdout.close()
        if enc.wait() or dec.wait() or n == 0:
            raise RuntimeError('剪映透明人物转码失败')
    finally:
        for child in (enc,dec):
            if child is not None and child.poll() is None:
                child.kill()
                child.wait()
        if enc is not None and enc.stdin is not None and not enc.stdin.closed:
            try:
                enc.stdin.close()
            except BrokenPipeError:
                pass
        if not dec.stdout.closed:
            dec.stdout.close()
    got = _probe(dest)
    if (got.get('codec_name') != 'prores' or got.get('profile') != '4444'
            or not got.get('pix_fmt','').startswith('yuva444')
            or (got.get('width'),got.get('height')) != (w,h)
            or Fraction(got['r_frame_rate']) != Fraction(rate)
            or int(got.get('nb_frames',0)) != n
            or (info.get('nb_frames','N/A')!='N/A' and n != int(info['nb_frames']))):
        raise RuntimeError('剪映人物转码的帧数、画幅或透明格式不符')


def for_draft(source, cache):
    """Return a reusable draft-only derivative, or the untouched opaque source."""
    source, cache = Path(source), Path(cache)
    suffix = source.suffix.lower()
    is_photo = suffix in {'.png','.webp','.bmp'}
    if is_photo:
        with Image.open(source) as im:
            if getattr(im,'is_animated',False) or ('A' not in im.getbands() and 'transparency' not in im.info):
                return source
    elif suffix not in {'.mov','.mp4','.webm','.mkv','.m4v','.avi'}:
        return source
    # Files with identical content (even at different source paths) share a
    # derivative. Hashes also catch a same-size source overwritten in place.
    digest = hashlib.sha256(f'{VERSION}|{_sha(source)}'.encode()).hexdigest()
    dest = cache / (digest + ('.png' if is_photo else '.mov'))
    note = dest.with_suffix('.json')
    with file_lock(cache / (digest+'.lock')):
        if dest.is_file() and note.is_file():
            try:
                report = json.loads(note.read_bytes())
                if dest.stat().st_size == report['bytes'] and _sha(dest) == report['sha256']:
                    return dest
            except (ValueError, KeyError, OSError):
                pass
        info = {} if is_photo else _probe(source)
        rate = None if is_photo else _video_rate(info)
        if not is_photo and not rate:
            return source
        with tempfile.TemporaryDirectory(dir=cache) as td:
            path = Path(td)/dest.name
            if is_photo:
                with Image.open(source) as im:
                    Image.fromarray(clean_frame(im.convert('RGBA'))).save(path)
            else:
                _encode(source,path,info,rate)
            report = dict(version=VERSION,bytes=path.stat().st_size,sha256=_sha(path))
            pending = Path(td)/'ready.json'
            pending.write_text(json.dumps(report),encoding='utf8')
            os.replace(path,dest)
            os.replace(pending,note)
    return dest

