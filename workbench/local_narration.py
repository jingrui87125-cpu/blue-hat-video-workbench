"""Offline English narration and source-time word boundaries for the Windows distribution."""
import hashlib
import json
import shutil
import unicodedata
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import wave

from align_words import force_align, tokens
from file_lock import file_lock


RATE = 24000
MAX_PHRASE = 27
VOICE_VERSION = b'kokoro-v1-int8/am_puck/0.92/phrase-timing-v3\0'


def file_hash(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def line_words(text):
    return tokens({'scenes': [{'id': 1, 'narration': text}]})


def valid_pair(wav, stamps, lines):
    try:
        report = json.loads(stamps.read_text(encoding='utf-8'))
        with wave.open(str(wav), 'rb') as audio:
            frames = audio.getnframes()
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, RATE):
                return False
        if frames != report['sample_count'] or file_hash(wav) != report['audio_sha256']:
            return False
        expected = [word['spoken'] for line in lines for word in line_words(line)]
        words = report['words']
        if [w['text'] for w in words] != expected or not words:
            return False
        last = 0
        for word in words:
            start, end = word['start'], word['end']
            if not last <= start < end <= frames/RATE + 1e-6:
                return False
            last = end
        return True
    except (OSError, EOFError, ValueError, TypeError, KeyError, wave.Error):
        return False


def synthesize_with_timing(project, script, runtime):
    runtime = Path(runtime).resolve(strict=True)
    lines = [scene['narration'].strip() for scene in script['scenes']]
    for row, line in enumerate(lines, 1):
        if not line_words(line):
            raise ValueError(f'第 {row} 镜缺少可读的英文口播。')
    content = json.dumps(lines, ensure_ascii=False).encode('utf-8')
    signature = hashlib.sha256(VOICE_VERSION + content).hexdigest()
    folder = Path(project) / 'production' / '媒体' / '口播'
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / f'kokoro_{signature[:24]}.wav'
    stamps = output.with_suffix('.json')
    with file_lock(output.with_suffix('.lock')):
        if not valid_pair(output, stamps, lines):
            print('正在按分镜合成内置英文配音并校对逐词时码。', flush=True)
            with tempfile.TemporaryDirectory(dir=folder) as staging:
                pending = Path(staging).resolve() / 'narration.wav'
                subprocess.run([sys.executable, str(Path(__file__).resolve()), str(runtime), str(pending)],
                               cwd=runtime/'model', input=content, check=True)
                timing = pending.with_suffix('.json')
                if not valid_pair(pending, timing, lines):
                    raise RuntimeError('内置配音与新时码校验失败，请检查本机工作目录。')
                os.replace(pending, output)
                os.replace(timing, stamps)
    return output, stamps


def synthesize(project, script, runtime):
    """Keep the WAV-only interface used by the Windows installation self-test."""
    return synthesize_with_timing(project, script, runtime)[0]



ACRONYMS = {'hp': 'horsepower', 'mph': 'miles per hour', 'lb': 'pounds', 'lbs': 'pounds',
            'ft':'feet', 'rpm':'r p m', 'whp':'wheel horsepower'}
INITIALISMS = {'bmw','ecu','rwd','fwd','awd','dsg','abs','vf','uk','vvt','dohc','gt','gti'}
EXTRA = {'vortech':'v ˈ ɔ ɹ t ˌ ɛ k', 'renault':'ɹ ə n ˈ O', 'megane':'m e ɡ ˈ ɑ n',
         'renaultsport':'ɹ ə n ˈ O s p ˌ ɔ ɹ t'}
PHONES = dict(zip(
    'AA AE AH AO AW AY B CH D DH EH ER EY F G HH IH IY JH K L M N NG OW OY P R S SH T TH UH UW V W Y Z ZH'.split(),
    'ɑ æ ʌ ɔ W I b ʧ d ð ɛ ɜ A f ɡ h ɪ i ʤ k l m n ŋ O Y p ɹ s ʃ t θ ʊ u v w j z ʒ'.split()))


def pronunciation(phones):
    out = []
    for phoneme in phones.split():
        base = phoneme.rstrip('012')
        stress = phoneme[len(base):]
        if base not in PHONES:
            return None
        if stress in ('1','2'):
            out.append('ˈ' if stress=='1' else 'ˌ')
        out.append('ə' if base=='AH' and stress=='0' else PHONES[base])
        if base=='ER':
            out.append('ɹ')
    return ' '.join(out)


class SpeechText:
    """Resolve every emitted word to real phonemes before giving it to the Kokoro lexicon frontend."""
    def __init__(self, model):
        from pocketsphinx import get_model_path
        self.lex = self.read_dict(model/'lexicon-us-en.txt')
        self.cmu = self.read_dict(Path(get_model_path())/'en-us/cmudict-en-us.dict')
        self.used = {}
        self.spelled = set()

    @staticmethod
    def read_dict(file):
        with file.open(encoding='utf8') as f:
            return dict(fields for line in f if len(fields:=line.strip().split(maxsplit=1))==2)

    def resolve(self, raw):
        lower = raw.lower()
        sounds = EXTRA.get(lower) or self.lex.get(lower) or pronunciation(self.cmu.get(lower,''))
        if sounds:
            self.used[lower]=sounds
            return [lower]
        self.spelled.add(lower)
        letters = [x for x in lower if 'a'<=x<='z']
        if not letters:raise ValueError('英文口播包含无法发音的内容：'+raw)
        return [v for letter in letters for v in self.resolve(letter)]

    def words(self, token):
        from align_words import number
        t=unicodedata.normalize('NFKD', token.replace('’',"'"))
        t=''.join(ch for ch in t if not unicodedata.combining(ch))
        chunks = re.findall(r"[$£€]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)|[A-Za-z]+(?:'[A-Za-z]+)?|[%&+]|[-–—]", t)
        expanded=[]
        for i,part in enumerate(chunks):
            if part in '-–—':
                if i and i+1<len(chunks) and chunks[i-1][-1:].isdigit() and chunks[i+1][:1].isdigit():
                    expanded.append('to')
                elif not i and i+1<len(chunks) and chunks[i+1][:1].isdigit():
                    expanded.append('minus')
                continue
            if part in ('%','&','+'):
                expanded.append({'%':'percent','&':'and','+':'plus'}[part]);continue
            if any(c.isdigit() for c in part):
                num=part.strip('$€£').replace(',','')
                whole,point,fraction=num.partition('.')
                whole=whole or "0"
                if not point and not part.startswith(('$','€','£')) and len(whole)==4 and 1900<=int(whole)<=2099:
                    year=int(whole)
                    if 2000<=year<=2009: said=number(year)
                    else:
                        tail=year%100
                        said=number(year//100)+' '+('hundred' if tail==0 else ('oh ' if tail<10 else '')+number(tail))
                else:said=number(int(whole))
                if point:said+=' point '+' '.join(number(int(d)) for d in fraction)
                if part[0] in '$€£':said+=' '+{'$':'dollars','€':'euros','£':'pounds'}[part[0]]
                expanded.extend(said.split())
                continue
            lower=part.lower()
            if lower=='s' and i and chunks[i-1][-1:].isdigit() and "'s" in t and expanded:
                expanded[-1]+="'s"
            elif lower in ACRONYMS:expanded.extend(ACRONYMS[lower].split())
            elif lower=='l' and i and chunks[i-1][-1].isdigit():
                expanded.append('liters')
            elif part=='US' or lower in INITIALISMS or (part.isupper() and len(part)>1 and lower not in self.lex):
                expanded.extend(lower)
            else:expanded.append(lower)
        return [item for part in expanded for item in self.resolve(part)]



def split_phrase(parts, middle):
    # Prefer a nearby clause boundary and keep a standalone punctuation token with its sentence.
    spoken_positions = [i for i,p in enumerate(parts) if line_words(p)]
    candidates = range(spoken_positions[0]+1, spoken_positions[-1]+1) if spoken_positions else ()
    if not candidates:
        raise ValueError('无法从分镜中分出可读的英文词组。')
    return min(candidates, key=lambda i: abs(i-middle) - (3 if re.search(r'[,;.!?]["”)]?$', parts[i-1]) else 0))


def spoken_window(samples):
    import numpy as np
    # Isolated one-word take: exclude model silence using the energy in 10-ms windows.
    blocks = np.pad(samples, (0, -len(samples) % 240)).reshape(-1, 240)
    rms = np.sqrt(np.mean(blocks * blocks, axis=1))
    active = np.flatnonzero(rms > max(.0006, .018*rms.max()))
    if not len(active):
        raise RuntimeError('内置配音只返回了静音。')
    return active[0].item()*240/RATE, min(len(samples), (active[-1].item()+1)*240)/RATE


def render_phrase(voice, parts, temp_wav, speech):
    import numpy as np
    text = ' '.join(parts)
    words = line_words(text)
    if len(words) <= MAX_PHRASE:
        groups = [speech.words(w['spoken']) for w in words]
        if not all(groups):raise ValueError('无法朗读英文词：'+text)
        phrases = []
        for w, group in zip(words,groups):
            ending = re.search(r'[.,!?;:]+$',w['spoken'])
            phrases.append(' '.join(group)+(ending.group() if ending else ''))
        result = voice.generate(' '.join(phrases), sid=18, speed=0.92)
        samples = np.asarray(result.samples, dtype=np.float32)
        if not samples.size or not np.isfinite(samples).all() or not np.any(samples):
            raise RuntimeError(f'内置配音未能朗读该段英文稿：{text[:80]}')
        pcm = np.rint(np.clip(samples, -1, 1)*32767).astype('<i2')
        if len(words) == 1:
            start, end = spoken_window(samples)
            words[0].update(start=start, end=end)
            yield pcm, words, 'isolated_word'
            return
        with wave.open(str(temp_wav), 'wb') as wav:
            wav.setparams((1, 2, RATE, 0, 'NONE', 'not compressed'))
            wav.writeframes(pcm.tobytes())
        try:
            expanded=[{'spoken':w,'word':w.upper(),'scene':1} for group in groups for w in group]
            force_align(expanded, temp_wav)
            offset = 0
            for word, group in zip(words,groups):
                word.update(start=expanded[offset]['start'],end=min(expanded[offset+len(group)-1]['end'], len(samples)/RATE))
                offset+=len(group)
            if all(0 <= word['start'] < word['end'] for word in words) and all(
                    a['end'] <= b['start'] for a,b in zip(words,words[1:])):
                yield pcm, words, 'acoustic'
                return
        except (RuntimeError, ValueError):
            # Re-synthesize only the unaligned phrase; the original samples are not added.
            pass
    cut = split_phrase(parts, len(parts)/2)
    yield from render_phrase(voice, parts[:cut], temp_wav, speech)
    yield from render_phrase(voice, parts[cut:], temp_wav, speech)


def write_recording(runtime, output, lines):
    sys.path.insert(0, str(runtime/'lib'))
    import sherpa_onnx
    # Surface a missing decoder here rather than mistaking it for a phrase mismatch.
    from pocketsphinx import Decoder
    model = runtime/'model'
    speech = SpeechText(model)
    for line in lines:
        for word in line_words(line):
            speech.words(word['spoken'])
    # Keep all filenames handed to the Windows native model loader ASCII/relative.
    # Only the required pronunciations are written; large model files normally hardlink.
    os.chdir(output.parent)
    for name in ('model.int8.onnx','voices.bin','tokens.txt'):
        try:
            os.link(model/name,name)
        except OSError:
            shutil.copyfile(model/name,name)
    Path('episode.lex').write_text(''.join(k+' '+v+'\n' for k,v in speech.used.items()), encoding='utf8')
    kokoro = sherpa_onnx.OfflineTtsKokoroModelConfig(
        model='model.int8.onnx', voices='voices.bin', tokens='tokens.txt',
        lexicon='episode.lex', lang='en-us')
    config = sherpa_onnx.OfflineTtsModelConfig(kokoro=kokoro, num_threads=2, provider='cpu')
    voice = sherpa_onnx.OfflineTts(sherpa_onnx.OfflineTtsConfig(model=config))
    if voice.sample_rate != RATE:
        raise RuntimeError('内置英文配音模型的采样率与工作台不一致。')
    words, phrases = [], []
    offset = 0
    with wave.open(str(output), 'wb') as wav:
        wav.setparams((1, 2, RATE, 0, 'NONE', 'not compressed'))
        for row, line in enumerate(lines, 1):
            for pcm, section, method in render_phrase(voice, line.split(), output.with_name('phrase.wav'), speech):
                for w in section:
                    words.append({'text':w['spoken'],'pronounced_as':' '.join(speech.words(w['spoken'])), 'start':round(offset/RATE+w['start'],7),
                                  'end':round(offset/RATE+w['end'],7)})
                wav.writeframesraw(pcm.tobytes())
                phrases.append({'scene':row,'start_sample':offset,'end_sample':offset+len(pcm),
                                'word_count':len(section),'method':method})
                offset += len(pcm)
    data = {'method':'kokoro_segmented', 'audio_sha256':file_hash(output), 'sample_rate':RATE,
            'sample_count':offset, 'segments':phrases, 'words':words, 'spelled_tokens':sorted(speech.spelled)}
    output.with_suffix('.json').write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')


if __name__ == '__main__':
    write_recording(Path(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.stdin.buffer.read()))

