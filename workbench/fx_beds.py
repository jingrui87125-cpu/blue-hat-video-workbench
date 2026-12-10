"""Create quiet 48 kHz location effects for the requested full-screen shots."""
from pathlib import Path
import os
import subprocess
import tempfile
import wave
import numpy as np

SR = 48000
PI = np.pi
from shotcut import media_tool


def add(buf, t0, signal, gain=1.0, pan=0.0):
    a = max(0,round(t0*SR))
    b = min(len(buf),a+len(signal))
    if a>=b:return
    part=signal[:b-a]*gain
    buf[a:b,0]+=part*np.sqrt(.5*(1-pan))
    buf[a:b,1]+=part*np.sqrt(.5*(1+pan))


def wave_time(seconds):
    return np.arange(round(seconds*SR),dtype=np.float32)/SR


def tone(midi,seconds,decay):
    t=wave_time(seconds);angle=2*PI*440*2**((midi-69)/12)*t
    attack=np.minimum(1,t/.009);release=np.minimum(1,(seconds-t)/.12)
    return attack*release*np.exp(-t*decay)*(np.sin(angle)+.17*np.sin(2*angle+.1)+.06*np.sin(3*angle+.3))


def location(length,dinner,rng):
    buf=np.zeros((length,2),np.float32);duration=length/SR
    if duration<=0:return buf
    t=np.arange(length,dtype=np.float32)/SR
    for ch in range(2):
        white=rng.normal(0,1,length).astype(np.float32)
        low=np.convolve(white,np.ones(111)/111,mode='same')[:length]
        air=np.convolve(white,np.ones(15)/15,mode='same')[:length]
        # Soft moving road wash travels across the sound field in the first location.
        travel=np.exp(-((t-duration*(.42+ch*.10))/max(.24,duration*.23))**2)
        buf[:,ch]=air*(.065+.14*travel)+low*(.2+.37*travel)
        buf[:,ch]+=.026*np.sin(2*PI*(100 if dinner else 92)*t+ch*.12)*(.6+.25*np.sin(2*PI*.24*t))
    if not dinner:
        # Sparse, distant bird call and footfalls on the parking surface.
        y=wave_time(.16)
        chirp=np.sin(2*PI*(2230*y+1500*y*y))*(np.sin(PI*y/.16)**2)
        for at in (.22,.31):
            add(buf,duration*at,chirp,.025,-.63)
        for at in (.73,.85):
            add(buf,duration*at,tone(44,.18,23),.068,.39)
    else:
        # A small restaurant door bell rings as the evening space opens.
        y=wave_time(.6)
        bell=(np.sin(2*PI*1046.5*y)+.25*np.sin(2*PI*1674*y))*np.exp(-10*y)*np.minimum(1,y/.006)
        add(buf,min(.3,duration*.16),bell,.055,.48)
        for at,note in ((.61,55),(.72,52)):
            add(buf,duration*at,tone(note,.13,24),.055,-.20)
    fade=max(.001,min(.6,duration/3))
    buf*=np.minimum(1,t/fade)[:,None]*np.minimum(1,(duration-t)/fade)[:,None]
    return buf


def db_gain(signal, rms_db):
    rms=np.sqrt(np.mean(np.square(signal,dtype=np.float64)))
    return 10**(rms_db/20)/max(rms,1e-7)


def speech_duck(seconds,narration):
    blocks=max(1,int(np.ceil(seconds*50)));speech=np.ones(blocks,np.float32)*.78
    if narration:
        ff=media_tool('ffmpeg')
        raw=subprocess.check_output([ff,'-v','error','-i',str(narration),'-map','0:a:0','-ac','1','-ar','8000','-f','f32le','pipe:1'])
        wav=np.frombuffer(raw,'<f4')
        speech=np.zeros(blocks,np.float32)
        count=min(blocks,int(np.ceil(len(wav)/160)))
        if count:
            data=np.zeros(count*160,np.float32);take=min(len(data),len(wav));data[:take]=wav[:take]
            level=10*np.log10(1e-10+np.mean(data.reshape(-1,160)**2,1))
            speech[:count]=np.clip((level+49)/26,0,1)
        # Anticipate spoken onsets by 40 ms and recover over ~0.25 s between phrases.
        for i in range(blocks-2,-1,-1):speech[i]=max(speech[i],speech[i+1]*.70)
        for i in range(1,blocks):speech[i]=max(speech[i],speech[i-1]*.93)
    n=int(round(seconds*SR))
    return np.interp(np.arange(n,dtype=np.float32)/SR,np.arange(blocks)/50,speech).astype(np.float32)


def write_wav(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent,suffix='.wav',delete=False) as h:tmp=Path(h.name)
    try:
        with wave.open(str(tmp),'wb') as out:
            out.setparams((2,2,SR,0,'NONE','not compressed'))
            for start in range(0,len(data),SR*4):
                chunk=data[start:start+SR*4]
                out.writeframes(np.round(np.clip(chunk,-1,1)*32767).astype('<i2').tobytes())
        os.replace(tmp,path)
    finally:
        if tmp.exists():tmp.unlink()


def create_location_clips(output_dir, total_frames, ranges, *, fps=30, narration=None, seed=None):
    """Return (start frame, end frame, WAV) for each requested parking or dinner shot."""
    if not ranges:
        return []
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    duck = speech_duck(total_frames / fps, narration)
    rng = np.random.default_rng(51985 if seed is None else seed)
    clips = []
    for start, end, dinner in ranges:
        if not 0 <= start < end <= total_frames:
            raise ValueError(f'Location sound outside timeline: {start}–{end}')
        first, last = round(start * SR / fps), round(end * SR / fps)
        sound = location(last - first, dinner, rng)
        sound *= db_gain(sound, -34.0) * (10 ** (-3.5 * duck[first:last] / 20))[:, None]
        path = output_dir / f'location_{start}_{end}.wav'
        write_wav(path, sound)
        clips.append((start, end, path))
    return clips
