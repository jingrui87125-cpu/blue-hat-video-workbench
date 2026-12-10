"""Build word and scene timestamps from a table and its actual English narration."""
import argparse
from difflib import SequenceMatcher
from functools import lru_cache
import itertools
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

PUNCT = '.,;:!?…“”"()[]'
from shotcut import media_tool


def tokens(script):
    words = []
    for scene in script['scenes']:
        for spoken in scene['narration'].split():
            label = spoken.strip(PUNCT)
            if re.search(r'[A-Za-z0-9]', label):
                words.append({'word': label.upper(), 'spoken': spoken, 'scene': scene['id']})
    return words


def normalized(s):
    return ''.join(c for c in unicodedata.normalize('NFKC',s).casefold() if c.isalnum())


def exact_timestamps(words, response):
    """Walk normalized character indices, preserving exact source word spellings."""
    candidates = []
    if isinstance(response, list):
        candidates.append({'words':response})
    else:
        candidates.extend(r for r in (response.get('alignment'),response,
                                      response.get('normalized_alignment')) if isinstance(r,dict))
    for data in candidates:
        if 'characters' in data:
            chars = data['characters']
            begins, ends = data.get('character_start_times_seconds',[]),data.get('character_end_times_seconds',[])
            if not(len(chars)==len(begins)==len(ends)):
                continue
            timed = zip(chars,begins,ends)
        elif 'words' in data:
            timed = ((w.get('text',w.get('word','')),w['start'],w['end'])
                     for w in data['words'] if w.get('type','word')=='word')
        else:
            continue
        chars, intervals = [], []
        for token, st, en in timed:
            clean=normalized(token)
            chars.append(clean)
            intervals.extend([(float(st),float(en))]*len(clean))
        source = [normalized(w['spoken']) for w in words]
        if ''.join(chars) != ''.join(source):
            continue
        i=0
        for w,s in zip(words,source):
            j=i+len(s)
            w.update(start=intervals[i][0],end=intervals[j-1][1])
            i=j
        return True
    return False


ONES='zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split()
TENS='zero ten twenty thirty forty fifty sixty seventy eighty ninety'.split()
def number(n):
    if n<20:return ONES[n]
    if n<100:return TENS[n//10]+(' '+ONES[n%10] if n%10 else '')
    if n<1000:return ONES[n//100]+' hundred'+(' '+number(n%100) if n%100 else '')
    if n<1000000:return number(n//1000)+' thousand'+(' '+number(n%1000) if n%1000 else '')
    return ' '.join(ONES[int(c)] for c in str(n))


def number_variants(token):
    val=int(token);res=[number(val)]
    if len(token)==4 and 1900<=val<=2099:
        lo=val%100
        if lo: res.append(number(val//100)+' '+(('oh ' if lo<10 else '')+number(lo)))
    if len(token)==3:
        rem=val%100
        if rem: res.append(number(val//100)+' '+('oh ' if rem<10 else '')+number(rem))
    res.append(' '.join(ONES[int(c)] for c in token))
    return list(dict.fromkeys(res))


CUSTOM = {
    'fitment':'F IH T M AH N T', 'manifolds':'M AE N AH F OW L D Z',
    'turbochargers':'T ER B OW CH AA R JH ER Z', 'intercooler':'IH N T ER K UW L ER',
    'downpipes':'D AW N P AY P S', 'bodywork':'B AA D IY W ER K', 'whp':'D AH B AH L Y UW EY CH P IY',
    'downpipe':'D AW N P AY P','turbocharger':'T ER B OW CH AA R JH ER',
}


def decoder_and_pronunciations(words, model_dir=None):
    try:
        from pocketsphinx import Decoder, get_model_path
    except ImportError as exc:
        raise RuntimeError('Install pocketsphinx 5 for this Python or supply ElevenLabs timestamps') from exc
    model=Path(model_dir if model_dir is not None else get_model_path())/'en-us'
    dec=Decoder(hmm=str(model/'en-us'),dict=str(model/'cmudict-en-us.dict'),lm=None,loglevel='ERROR')
    fallback=set()
    def sounds(t):
        if t in CUSTOM:return CUSTOM[t]
        direct=dec.lookup_word(t)
        if direct:return direct
        if t.endswith('s') and dec.lookup_word(t[:-1]):
            return dec.lookup_word(t[:-1])+' Z'
        # Common closed compounds may occur outside the pronunciation dictionary.
        for cut in range(3,len(t)-2):
            left,right=dec.lookup_word(t[:cut]),dec.lookup_word(t[cut:])
            if left and right:return left+' '+right
        fallback.add(t)
        return ' '.join(dec.lookup_word(c) or '' for c in t)
    seen={}
    for w in words:
        raw=w['spoken'].replace('’',"'").strip(PUNCT)
        if raw in seen:continue
        parts=re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?|\d[\d,]*|[.\-+%$]",raw)
        raw_compact=raw.replace(',','')
        choices=[]
        for idx,p in enumerate(parts):
            p=p.replace(',','')
            if p.isdigit():choices.append(number_variants(p))
            elif p=='.':choices.append(['point'])
            elif p=='+':choices.append(['plus'])
            elif p=='%':choices.append(['percent'])
            elif p in {'$','-'}:continue
            elif (p.isupper() and len(p)>1 and
                  (any(c.isdigit() for c in raw_compact) or p in {'ECU','AVS','RWD','DOHC','BMW','MPH','VVT','TRD','HP','TDI','RPM'} or not dec.lookup_word(p.lower()))):
                choices.append([' '.join(p.lower()),p.lower()] if dec.lookup_word(p.lower()) else [' '.join(p.lower())])
            else:choices.append([p.lower()])
        if raw.startswith('$'):choices.append(['dollars'])
        alias=f'w{len(seen):04d}'
        pronunciations=[]
        for variant in itertools.islice(itertools.product(*choices),36):
            phones=' '.join(sounds(t) for part in variant for t in part.split()).strip()
            if phones and phones not in pronunciations:pronunciations.append(phones)
        if not pronunciations:raise ValueError(f'No spoken pronunciation for {raw}')
        for n,phones in enumerate(pronunciations):
            dec.add_word(alias if n==0 else f'{alias}({n+1})',phones,False)
        seen[raw]=alias
    return dec,[seen[w['spoken'].replace('’',"'").strip(PUNCT)] for w in words],sorted(fallback)


def _word_spans(decoder, aliases, pcm):
    decoder.set_align_text(' '.join(aliases))
    decoder.start_utt()
    decoder.process_raw(pcm, False, True)
    decoder.end_utt()
    return [(re.sub(r'\(\d+\)$','',s.word), s.start_frame, s.end_frame + 1)
            for s in (decoder.seg() or ()) if s.word.startswith('w')]


def _speech_anchors(words, pcm, model_dir):
    """Locate unambiguous phrases in the recording for retrying a long utterance."""
    from pocketsphinx import Decoder, get_model_path
    model = Path(model_dir if model_dir is not None else get_model_path()) / 'en-us'
    decoder = Decoder(hmm=str(model/'en-us'), dict=str(model/'cmudict-en-us.dict'),
                      lm=str(model/'en-us.lm.bin'), loglevel='ERROR')
    decoder.start_utt()
    decoder.process_raw(pcm, False, True)
    decoder.end_utt()
    heard = [(normalized(re.sub(r'\(\d+\)$','',s.word)),s.start_frame,s.end_frame+1)
             for s in (decoder.seg() or ()) if not s.word.startswith(('<','['))]
    expected = [normalized(w['spoken']) for w in words]
    spoken = [w[0] for w in heard]
    anchors = []
    for a, b, count in SequenceMatcher(None, expected, spoken, autojunk=False).get_matching_blocks():
        if count < 3:
            continue
        phrase = expected[a:a+count]
        if any(i != a and expected[i:i+count] == phrase for i in range(len(expected)-count+1)):
            continue
        # Split inside a recognized phrase at the midpoint between adjacent word edges.
        for k in range(1,count):
            tick = (heard[b+k-1][2] + heard[b+k][1]) // 2
            anchors.append((a+k, tick))
    return anchors


def _recover_spans(words, pcm, decoder, aliases, model_dir):
    anchors = _speech_anchors(words, pcm, model_dir)
    def align_section(lo, hi, begin, finish, depth):
        if depth:
            rows = _word_spans(decoder, aliases[lo:hi], pcm[begin*320:finish*320])
            if [a for a,_,_ in rows] == aliases[lo:hi]:
                return [(a,begin+b,min(finish,begin+e)) for a,b,e in rows]
        candidates = [(i,t) for i,t in anchors if lo+3<=i<=hi-3 and begin+20<t<finish-20]
        if not candidates or depth >= 6:
            return None
        i,t = min(candidates, key=lambda item: abs(2*item[0]-lo-hi))
        left = align_section(lo,i,begin,t,depth+1)
        if left is None:
            return None
        right = align_section(i,hi,t,finish,depth+1)
        return left+right if right is not None else None
    return align_section(0,len(words),0,(len(pcm)+319)//320,0)


def force_align(words, audio, *, model_dir=None):
    if os.name == 'nt' and model_dir is None:
        from pocketsphinx import get_model_path
        model_path = Path(get_model_path())
        if not str(model_path).isascii():
            # PocketSphinx's Windows native file reader rejects Unicode model paths.
            # Run from the model directory without altering a server thread's cwd.
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), '--relative-model', str(Path(audio).resolve())],
                cwd=model_path, input=json.dumps({'words': words, 'custom': CUSTOM}).encode('ascii'),
                stdout=subprocess.PIPE, check=True)
            reply = json.loads(result.stdout)
            if isinstance(reply,dict) and 'error' in reply:
                raise RuntimeError(reply['error'])
            aligned, fallback = reply
            words[:] = aligned
            return fallback
    dec,aliases,fallback=decoder_and_pronunciations(words, model_dir)
    raw=subprocess.check_output([media_tool('ffmpeg'),'-nostdin','-v','error','-i',str(audio),'-map','0:a:0',
                                 '-ac','1','-ar','16000','-f','s16le','pipe:1'])
    spans = _word_spans(dec, aliases, raw)
    if [s[0] for s in spans] != aliases:
        recovered = _recover_spans(words,raw,dec,aliases,model_dir) if len(words)>=32 else None
        if recovered is None:
            raise RuntimeError(f'英文口播对时未完成（识别到 {len(spans)}/{len(words)} 个词）。'
                               '请核对上传的录音和英文稿是否为同一版。要改用内置英文配音，可在新建项目时留空英文口播。')
        spans = recovered
    for word,(_,start,end) in zip(words,spans):
        word.update(start=round(start*.01,4),end=round(end*.01,4))
    return fallback


def align(script,audio,timestamps=None,*,require_elevenlabs=False):
    words=tokens(script)
    if not words:raise ValueError('Empty English narration')
    mode=None;guessed=[]
    if timestamps:
        data=json.loads(Path(timestamps).read_text(encoding='utf-8'))
        if require_elevenlabs and not (isinstance(data,dict) and any(
            isinstance(data.get(field),dict) and 'characters' in data[field]
            for field in ('alignment','normalized_alignment'))):
            raise ValueError('红帽需提供原始 Skyler 录音对应的官方逐字符时码。')
        if exact_timestamps(words,data):
            supplied_method = data.get('method') if isinstance(data, dict) else None
            mode = supplied_method if isinstance(supplied_method, str) and supplied_method.strip() else 'elevenlabs'
    if not mode:
        if require_elevenlabs:
            raise ValueError('红帽 Skyler 官方时码与本期文稿不一致，无法生成变速字幕。')
        if not audio:raise ValueError('Audio required when timestamps do not match all source words')
        guessed=force_align(words,audio)
        mode='acoustic'
    for i,w in enumerate(words):
        if not math.isfinite(w['start']) or not math.isfinite(w['end']) or w['start']<0 or w['end']<=w['start']:
            raise ValueError(f'Invalid timestamp at {w}')
        if i and w['start'] < words[i-1]['end']-0.03:
            raise ValueError(f'Overlapping word boundaries at {w}')
    return words,{'method':mode,'spelled_oov':guessed}


def align_file(script_file,audio,dest,timestamps=None,*,playback_rate=1.0,require_elevenlabs=False):
    s=json.loads(Path(script_file).read_text(encoding='utf-8'))
    words,info=align(s,audio,timestamps,require_elevenlabs=require_elevenlabs)
    if playback_rate != 1.0:
        for word in words:
            word['start']=round(word['start']/playback_rate,7)
            word['end']=round(word['end']/playback_rate,7)
    dest=Path(dest);dest.mkdir(parents=True,exist_ok=True)
    def save(name,obj):
        path=dest/name
        tmp=path.with_suffix('.part')
        tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        os.replace(tmp,path)
    save('words.json',words)
    groups=[]
    for scene in s['scenes']:
        block=[w for w in words if w['scene']==scene['id']]
        groups.append({'id':scene['id'],'start':block[0]['start'],'end':block[-1]['end'],'words':len(block)})
    save('alignment_report.json',dict(**info,scenes=groups,source_to_timeline_rate=playback_rate))
    return words


if __name__=='__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--relative-model':
        data = json.loads(sys.stdin.buffer.read())
        CUSTOM.update(data['custom'])
        try:
            fallback = force_align(data['words'], sys.argv[2], model_dir='.')
            reply = [data['words'], fallback]
        except RuntimeError as exc:
            reply = {'error':str(exc)}
        print(json.dumps(reply))
        sys.exit(0)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('script',type=Path);p.add_argument('audio',type=Path);p.add_argument('output',type=Path)
    p.add_argument('--timestamps',type=Path)
    args=p.parse_args()
    w=align_file(args.script,args.audio,args.output,args.timestamps)
    print(f'{len(w)} words; speech ends at {w[-1]["end"]:.3f}s')
