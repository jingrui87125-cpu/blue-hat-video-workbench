"""Recorded mechanical key strikes at the exact frames where an animated title changes."""
import os
from pathlib import Path
import subprocess
import tempfile
import wave
import numpy as np
from shotcut import ASSETS, FPS, media_tool
from typewriter import count, glyph_counts, reveal_frames

SAMPLE_RATE = 48000
FRAME = SAMPLE_RATE // FPS
# Isolated strikes in the bundled key.mp3 recording, in seconds.
STRIKE_RANGES = ((.44,.49), (.52,.60), (.64,.72), (.80,.88),
                 (.938,.99), (1.235,1.30), (1.38,1.45), (1.58,1.65))


def decode_mono(path, filters=None):
    command = [media_tool("ffmpeg"), "-v", "error", "-i", str(path), "-map", "0:a:0"]
    if filters:
        command.extend(["-af", filters])
    command.extend(["-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"])
    return np.frombuffer(subprocess.check_output(command), "<f4")


def recorded_strikes():
    from episode_audio import key_strikes
    return key_strikes(np.random.default_rng(372))


def rms(data):
    return np.sqrt(np.mean(np.square(data, dtype=np.float64))) if len(data) else 0.


def make_typing_track(events, narration, total_frames, outdir, *, fresh_seed=None):
    """Accept (timeline start frame, title_movie metadata) pairs, and return a stereo WAV or None."""
    cues = []
    for start, meta in sorted(events, key=lambda item: item[0]):
        offsets = meta.get("reveal_frames")
        if offsets is None:
            # Projects created before reveal_frames was stored use the original rendering schedule.
            offsets = reveal_frames(glyph_counts(count(meta["text"]), meta["fully_visible_frame"]))
        if offsets:
            if (start < 0 or offsets[0] < 0 or sorted(set(offsets)) != list(offsets)
                    or offsets[-1] >= meta["duration"] or start+offsets[-1] >= total_frames):
                raise ValueError(f'Typewriter frames outside the title or timeline: {meta["text"]}')
            cues.append((start, offsets))
    if not cues:
        return None

    voice = decode_mono(narration)
    if fresh_seed is None:
        strikes = recorded_strikes()
    else:
        from episode_audio import key_strikes
        strikes = key_strikes(np.random.default_rng(fresh_seed))
    stem = np.zeros((total_frames*FRAME, 2), dtype=np.float32)
    for i, (start, offsets) in enumerate(cues):
        length = (offsets[-1]+1)*FRAME
        burst = np.zeros(length, dtype=np.float32)
        for j, frame in enumerate(offsets):
            key = strikes[(i*3+j*5+j//3) % len(strikes)]
            velocity = (.74, 1., .65, .88, .70)[(i+j) % 5]
            if j == 0:
                velocity = 1.
            elif j == len(offsets)-1:
                velocity = .96
            # A sub-millisecond variation stays within the same displayed frame.
            onset = frame*FRAME + ((i+j*7) % 5)*9
            end = min(length, onset+len(key))
            burst[onset:end] += key[:end-onset] * velocity
        begin = start*FRAME
        nearby = voice[max(0, begin-SAMPLE_RATE//10):begin+length+SAMPLE_RATE//10]
        voice_db = 20*np.log10(max(float(rms(nearby)), 1e-10))
        target_db = float(np.clip(voice_db-8.5, -32., -26.))
        gain = 10**(target_db/20) / max(rms(burst), 1e-9)
        burst *= min(gain, 10**(-13.8/20) / np.max(np.abs(burst)))
        pan = (-.08, 0, .07, .035, -.045)[i % 5]
        stem[begin:begin+length,0] += burst * (1-max(0,pan))
        stem[begin:begin+length,1] += burst * (1+min(0,pan))

    folder = Path(outdir)
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / "花字打字机.wav"
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        temp = Path(scratch) / "typing.wav"
        with wave.open(str(temp), "wb") as wav:
            wav.setparams((2, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            for first in range(0,len(stem),SAMPLE_RATE):
                chunk = np.clip(stem[first:first+SAMPLE_RATE], -1, 1)
                wav.writeframes(np.rint(chunk*32767).astype("<i2").tobytes())
        os.replace(temp, output)
    return output
