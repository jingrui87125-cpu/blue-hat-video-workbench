"""Original, reproducible music and foley for a fresh-media episode."""
import hashlib
from pathlib import Path

import numpy as np

from fx_beds import SR, add, db_gain, speech_duck, tone, wave_time, write_wav


def episode_seed(presentation, output):
    if not presentation or not presentation.get('fresh_media'):
        return None
    request = presentation.get('performance_request') or {}
    identity = request.get('project_id') or presentation.get('signature') or str(Path(output).resolve())
    return int.from_bytes(hashlib.sha256(str(identity).encode()).digest()[:8], 'big')


def key_strikes(rng):
    """Short key-down and release impulses with eight different resonances."""
    result = []
    for _ in range(8):
        t = wave_time(.033)
        high = rng.uniform(1250, 2200)
        noise = rng.normal(0, 1, len(t))
        body = np.sin(2*np.pi*high*t) + .58*np.sin(2*np.pi*high*.43*t)
        sound = (.34*noise + body) * np.exp(-t*320)
        release = np.maximum(0, t-.009)
        sound += .25*(release>0)*np.sin(2*np.pi*high*1.47*release)*np.exp(-release*430)
        sound *= np.minimum(t/.00055, 1) * np.minimum((.033-t)/.002, 1)
        result.append((sound/np.max(np.abs(sound))).astype('float32'))
    return result


def effect(path, kind, settings, seed):
    """Place each new transient at the source frame expected by the Shotcut cue."""
    file = Path(path) / f'{kind}-{seed:x}.wav'
    if file.is_file():
        return file
    file.parent.mkdir(parents=True, exist_ok=True)
    first, last, offset = settings[:3]
    rng = np.random.default_rng(seed + sum(kind.encode()))
    t = wave_time((last+1)/30)
    peak = (first+offset)/30
    delta = t-peak
    if kind in ('sweep', 'short'):
        white = rng.normal(size=len(t))
        grain = np.convolve(white, np.ones(13)/13, 'same') - np.convolve(white, np.ones(62)/62, 'same')
        env = np.exp(-np.abs(delta)/np.where(delta<0, max(.016,peak*.32), .047))
        sound = env*(grain+.045*np.sin(2*np.pi*(180*t+980*t*t)))
    else:
        elapsed = np.maximum(delta, 0)
        base = {'hit':96, 'key':820, 'click':1450, 'confirm':627, 'metal':1130}[kind]
        sound = np.sin(2*np.pi*base*elapsed)*np.exp(-elapsed*35)
        sound += .40*np.sin(2*np.pi*base*1.81*elapsed)*np.exp(-elapsed*69)
        sound += .23*rng.normal(size=len(t))*np.exp(-elapsed*260)
        sound *= (delta>=0)*np.minimum(elapsed/.0015, 1)
    sound *= np.minimum(t/.006, 1)*np.minimum((len(t)/SR-t)/.006, 1)
    sound *= .62/max(.001, np.max(np.abs(sound)))
    write_wav(file, np.column_stack((sound, sound)))
    return file


def music_track(directory, frames, narration, seed):
    """A quiet Rhodes, bass and brushed-percussion bed, ducked by the actual voice."""
    output = Path(directory)/'原创轻配乐.wav'
    output.parent.mkdir(parents=True, exist_ok=True)
    length = frames / 30
    bed = np.zeros((frames*(SR//30), 2), np.float32)
    rng = np.random.default_rng(seed)
    beat = 60 / rng.uniform(92, 98)
    transpose = int(rng.integers(-2, 3))
    voicings = ((42,(57,61,64,68)), (38,(57,61,64,66)),
                (45,(56,59,64,69)), (40,(56,59,62,66)))
    brush_time = wave_time(.08)
    for bar in range(int(np.ceil(length/(4*beat)))):
        root, notes = voicings[bar%4]
        pos = bar*4*beat
        for i, pitch in enumerate(notes):
            add(bed,pos+.018*i, tone(pitch+transpose,1.65,2.5), .23, (i-1.5)*.22)
        for pulse, pitch in ((0,root), (2.5,root+7)):
            add(bed,pos+pulse*beat,tone(pitch+transpose,.43,5.9), .40)
        for tick in (1.,2.5,3.5):
            brush = rng.normal(size=len(brush_time)).astype(np.float32)
            brush = np.convolve(brush,np.ones(7)/7,'same') * np.exp(-brush_time*95)
            add(bed,pos+tick*beat,brush,.078,.31 if tick==1 else -.27)
        if bar%2==0:
            add(bed,pos+3*beat,tone(notes[2]+12+transpose,.48,5),.12,-.24)
    t = np.arange(len(bed),dtype=np.float32)/SR
    gain = db_gain(bed,-30.5)*10**(-5.3*speech_duck(length,narration)/20)
    gain *= np.minimum(1,t/.75)*np.minimum(1,(length-t)/1.25)
    bed *= gain[:,None]
    write_wav(output,bed)
    return output
