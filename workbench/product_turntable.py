"""Source-conditioned turntable inserts on a transparent 920 × 420 product stage."""
from pathlib import Path
import hashlib
import os
import re
import subprocess
import tempfile

import numpy as np
from PIL import Image

from shotcut import media_tool


VERSION = 'product-turntable-1'
SIZE = (920, 420)
TURN = re.compile(r'360\s*(?:[°度]|deg(?:rees?)?)|全周旋转|转台(?:旋转|展示)|turntable', re.I)
NO_TURN = re.compile(r'(?:不要|无需|不做|避免|不需要|禁止|without|no)\s*(?:部件|零件|产品|做|使用|a |the )*\s*(?:360|转台|全周旋转|turntable)', re.I)


def requested(description):
    return bool(TURN.search(description) and not NO_TURN.search(description))


def make_reference(subject, target):
    with Image.open(subject) as source:
        image = source.convert('RGBA')
    alpha = image.getchannel('A')
    box = alpha.point(lambda v: 255 if v > 24 else 0).getbbox()
    if not box or alpha.getextrema()[0] > 24:
        raise ValueError('产品转台需要轮廓已抠出的透明部件源图。')
    image = image.crop(box)
    image.thumbnail((1000, 566), Image.Resampling.LANCZOS)
    rgba = np.asarray(image).astype(np.int16)
    red, green, blue, a = rgba.transpose(2,0,1)
    visible = a > 180
    green_object = np.count_nonzero((green - np.maximum(red,blue) > 40) & visible)
    magenta_object = np.count_nonzero((np.minimum(red,blue) - green > 40) & visible)
    key = 'magenta' if green_object > magenta_object else 'green'
    bg = Image.new('RGB', (1280,720), (238,23,238) if key == 'magenta' else (23,238,29))
    bg.paste(image, ((1280-image.width)//2, (720-image.height)//2), image)
    bg.save(target)
    return key


def keyed(frame, color):
    rgb = np.asarray(frame, dtype=np.int16)
    r, g, b = rgb.transpose(2,0,1)
    dominance = np.minimum(r,b)-g if color == 'magenta' else g-np.maximum(r,b)
    alpha = np.uint8(np.clip((54-dominance)*255.0/41, 0, 255))
    rgb = np.uint8(rgb)
    if color == 'green':
        rgb[:,:,1] = np.minimum(rgb[:,:,1], np.clip(np.maximum(r,b)+3,0,255))
    else:
        spill = np.maximum(dominance-10,0)
        rgb[:,:,0] = np.clip(r-spill,0,255)
        rgb[:,:,2] = np.clip(b-spill,0,255)
    return Image.fromarray(np.dstack([rgb, alpha]))


def video_frames(source, width, height, fps):
    cmd = [media_tool('ffmpeg'),'-v','error','-nostdin','-i',str(source),'-an','-vf',f'fps={fps},scale={width}:{height}:flags=bicubic','-f','rawvideo','-pix_fmt','rgb24','-threads','1','pipe:1']
    length=width*height*3
    with subprocess.Popen(cmd,stdout=subprocess.PIPE) as proc:
        while True:
            data=proc.stdout.read(length)
            if not data:
                break
            if len(data)!=length:
                raise ValueError('Incomplete product video frame')
            yield np.frombuffer(data,np.uint8).reshape(height,width,3)
        if proc.wait():
            raise RuntimeError('Cannot read product turntable video')


def key_clip(source, destination, key='green', sheen=True):
    source=Path(source); destination=Path(destination)
    bounds=[]
    for frame in video_frames(source,320,180,8):
        image=keyed(frame,key)
        box=image.getchannel('A').point(lambda a: 255 if a>=96 else 0).getbbox()
        if not box or min(box[0],box[1],320-box[2],180-box[3])<1:
            raise ValueError('转台有空帧、截边或绿幕不完整，请检查供应商原片。')
        bounds.append(box)
    if len(bounds)<12:
        raise ValueError('产品转台时长不足。')
    left=max(0, min(b[0] for b in bounds)*4-4);top=max(0, min(b[1] for b in bounds)*4-4)
    right=min(1280,max(b[2] for b in bounds)*4+4);bottom=min(720,max(b[3] for b in bounds)*4+4)
    scale=min(860/(right-left),375/(bottom-top));w=round((right-left)*scale);h=round((bottom-top)*scale)
    destx,desty=(SIZE[0]-w)//2,(SIZE[1]-h)//2
    yy,xx=np.mgrid[0:h,0:w].astype(np.float32)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        out=Path(tmp)/'turntable.mov'
        args=[media_tool('ffmpeg'),'-v','error','-nostdin','-f','rawvideo','-pix_fmt','rgba','-s','920x420','-r','30','-i','pipe:0','-an','-c:v','qtrle','-pix_fmt','argb','-threads','1',str(out)]
        with subprocess.Popen(args,stdin=subprocess.PIPE) as proc:
            for index,frame in enumerate(video_frames(source,1280,720,30)):
                cut=keyed(frame[top:bottom,left:right],key).resize((w,h),Image.Resampling.LANCZOS)
                phase=index/30 % 3.2
                if sheen and .30<=phase<=1.05:
                    rgba=np.array(cut);rgb=rgba[:,:,:3].astype(np.float32)
                    band=np.exp(-.5*((xx+.22*(yy-h/2)-((phase-.3)/.75*(w+100)-50))/26)**2)
                    brightness=rgb.mean(axis=2);metal=np.clip(1-(rgb.max(axis=2)-rgb.min(axis=2))/42,0,1)*np.clip((brightness-60)/100,0,1)
                    rgba[:,:,:3]=np.uint8(rgb+(255-rgb)*(.24*band*metal)[:,:,None]);cut=Image.fromarray(rgba)
                canvas=Image.new('RGBA', SIZE);canvas.paste(cut,(destx,desty));proc.stdin.write(canvas.tobytes())
            proc.stdin.close()
            if proc.wait():raise RuntimeError('透明转台导出失败。')
        os.replace(out,destination)
    return {'source':source.name,'key':key,'frames':index+1,'size':SIZE,'bbox':(destx,desty,w,h),'source_width_range':[min(b[2]-b[0] for b in bounds)*4,max(b[2]-b[0] for b in bounds)*4]}


def generate(subject, cache, destination, generator, model, duration=5):
    cache=Path(cache);cache.mkdir(exist_ok=True,parents=True)
    asset_hash=hashlib.sha256(Path(subject).read_bytes()).hexdigest()[:18]
    reference=cache/(asset_hash+'-turntable.png');key=make_reference(subject, reference)
    prompt=('拍摄同一个汽车零件在无缝纯'+('绿色' if key=='green' else '品红色')+'抠像背景上的产品转台。一镜到底。保持相机、物体中心和相机焦距固定，在水平转台上绕竖轴完整旋转一整圈。'
            '开头是输入照片侧面，四分之一处是端面，中点看到背侧，四分之三处是另一端面，结尾回到首帧姿态。所有附件、孔位、接口、标志和机械连接关系保持不变。'
            '清晰的真实材质和条形棚拍高光，物体四周留边，无底座、接地阴影、文字或水印。')
    flags=['--model_version='+model,'--video_resolution=720p','--duration='+str(duration)]
    if model!='seedance2.5':flags.append('--ratio=16:9')
    raw=generator(cache,'image2video',prompt,flags,reference)
    info=key_clip(raw,destination,key)
    info.update(model=model,source_hash=asset_hash)
    return info


def fit_beat(master, phase, frame_count, cache):
    """Play the requested fraction of a 30 fps orbit over the actual narration beat."""
    if len(phase)!=2 or not 0<=phase[0]<phase[1]<=1 or frame_count<1:
        raise ValueError('产品转台的相位必须为0至1，片段至少需要一帧。')
    cache=Path(cache);cache.mkdir(parents=True,exist_ok=True)
    master=Path(master).resolve(strict=True);st=master.stat()
    key=hashlib.sha256(str((VERSION,master,st.st_mtime_ns,st.st_size,tuple(phase),frame_count)).encode()).hexdigest()[:22]
    out=cache/f'turntable_{key}.mov'
    if out.is_file():return out
    def frames(path):
        return int(subprocess.check_output([media_tool('ffprobe'),'-v','error','-select_streams','v:0','-show_entries','stream=nb_frames','-of','csv=p=0',str(path)],text=True).strip())
    total=frames(master)
    first=min(total-1,round(phase[0]*(total-1)));last=min(total,max(first+1,round(phase[1]*(total-1))+1))
    length=last-first; multiplier=(frame_count-1)/max(1,length-1) if frame_count>1 else 1
    chain=f'trim=start_frame={first}:end_frame={last},setpts=(PTS-STARTPTS)*{multiplier:.12f},fps=30,tpad=stop={frame_count}:stop_mode=clone,trim=end_frame={frame_count}'
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        candidate=Path(tmp)/'timed.mov'
        subprocess.run([media_tool('ffmpeg'),'-nostdin','-v','error','-i',str(master),'-an','-vf',chain,'-c:v','qtrle','-pix_fmt','argb','-threads','1',str(candidate)],check=True)
        if frames(candidate)!=frame_count:raise ValueError('产品转台帧数与口播镜头不一致。')
        os.replace(candidate,out)
    return out
