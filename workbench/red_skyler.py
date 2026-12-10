"""Torqlyncars voice policy. No default voice, anonymous upload or OS TTS."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.error import HTTPError, URLError
from urllib.request import Request, HTTPRedirectHandler, build_opener

from align_words import exact_timestamps, tokens
from file_lock import file_lock

VOICE_ID = 'MeDfWn0QGAwSljXBLc2G'
MODEL_ID = 'eleven_v3'
DIRECTION = '[enthusiastic]'
VOICE_SETTINGS = {'stability': .5, 'similarity_boost': .78, 'use_speaker_boost': False}
ENDPOINT = f'https://api.elevenlabs.io/v1/text-to-speech/{VOICE_ID}/with-timestamps?output_format=mp3_44100_128'
APP = Path(__file__).resolve().parent
AUTH_HINT = '红帽固定使用 ElevenLabs Skyler。请从 Windows 开始菜单打开「配置红帽制作密钥」，填写有 Text to Speech 权限的 ElevenLabs 密钥。'

def script_text(script):
    return ' '.join(' '.join(s['narration'].split()) for s in script['scenes']).strip()

def key_from_project():
    k=os.environ.get('ELEVENLABS_API_KEY','').strip()
    if k:return k
    for name in ('.env.local','.env'):
        file=APP/name
        if not file.is_file():continue
        for line in file.read_text(encoding='utf-8-sig').splitlines():
            m=re.match(r'^\s*(?:export\s+)?ELEVENLABS_API_KEY\s*=\s*([^#\r\n]+)',line)
            if m:
                value=m[1].strip().strip('"\'')
                if value:return value
    if os.name == 'nt':
        from windows_credentials import read_key
        return read_key('elevenlabs').strip()
    return ''

def cli_path():
    direct=os.environ.get('ELEVENLABS_CLI') or shutil.which('elevenlabs.exe' if os.name=='nt' else 'elevenlabs')
    if direct and Path(direct).is_file():return Path(direct)
    if os.name=='nt' and os.environ.get('LOCALAPPDATA'):
        candidates=list((Path(os.environ['LOCALAPPDATA'])/'npm-cache/_npx').glob('*/node_modules/@elevenlabs/cli-win32-x64/elevenlabs.exe'))
        if candidates:return max(candidates,key=lambda x:x.stat().st_mtime)

def cli_ready(exe):
    if not exe:return False
    try:
        r=subprocess.run([exe,'auth','status','--format','json'],capture_output=True,timeout=20)
        return r.returncode==0 and any(s.get('logged_in') is True for s in json.loads(r.stdout).get('schemes',[]))
    except (ValueError,OSError,subprocess.SubprocessError):return False

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):return None

def provider():
    key=key_from_project()
    # Standalone Windows trial kits made before this SDK still support the same
    # official API via stdlib. Never substitute the identity or voice model.
    if key:return ('api',key)
    exe=cli_path()
    if cli_ready(exe):return ('cli',exe)
    raise RuntimeError(AUTH_HINT)

class Rejected(RuntimeError):pass

def request_audio(auth,text):
    mode,value=auth
    directed = f'{DIRECTION} {text}'
    if mode=='api':
        body=json.dumps({'text':directed,'model_id':MODEL_ID,'language_code':'en',
                         'seed':9427,'voice_settings':VOICE_SETTINGS}).encode()
        req=Request(ENDPOINT,method='POST',data=body,headers={'xi-api-key':value,'Content-Type':'application/json','Accept':'application/json'})
        try:
            with build_opener(NoRedirect()).open(req,timeout=180) as response:
                return json.load(response),response.headers.get('request-id','')
        except HTTPError as e:
            # Never log service response bodies or credentials. Explicit 4xx is not an uncertain submission.
            if 400<=e.code<500:
                detail=''
                try:
                    obj=json.load(e).get('detail',{})
                    if isinstance(obj,dict) and re.fullmatch(r'[\w.-]{1,70}',str(obj.get('status',''))):detail=' '+obj['status']
                except (ValueError,TypeError):pass
                raise Rejected(f'ElevenLabs 拒绝 Skyler 请求（HTTP {e.code}{detail}）。请检查登录、音色权限与额度。') from None
            raise RuntimeError(f'ElevenLabs 服务出错（HTTP {e.code}）；请先核对历史记录。') from None
        except URLError:raise RuntimeError('ElevenLabs 连接中断，需核实任务状态。') from None
    r=subprocess.run([value,'text-to-speech','convert_with_timestamps','--voice-id',VOICE_ID,'--text',directed,'--model-id',MODEL_ID,'--output-format','mp3_44100_128','--format','json'],capture_output=True,timeout=190)
    if r.returncode:
        try:
            code=int(json.loads(r.stderr or r.stdout).get('error',{}).get('code',0))
        except (ValueError,TypeError):code=0
        if 400<=code<500:raise Rejected(f'ElevenLabs CLI 拒绝请求（{code}）。请检查音色权限与额度。')
        raise RuntimeError('ElevenLabs CLI 配音请求未确认。请先检查官方历史记录。')
    return json.loads(r.stdout),''

def dump(path,buf):
    if not isinstance(buf,bytes):buf=(json.dumps(buf,ensure_ascii=False,indent=2)+'\n').encode()
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        tmp=Path(f.name);f.write(buf)
    try:os.replace(tmp,path)
    finally:tmp.unlink(missing_ok=True)

def sha(buf):return hashlib.sha256(buf).hexdigest()

def shared_cache():
    """A single Skyler submission for the same English script across local renders."""
    base=Path(os.environ.get('LOCALAPPDATA') or Path.home()/'.cache')
    return base/'RedHatWorkbench'/'voice-cache'/'torqlyncars'

def project_voice(script,project):
    root=Path(project)/'production'/'媒体'/'Skyler'
    # Allow copied projects to render offline if their receipt and media still match.
    sig=sha((VOICE_ID+'\n'+MODEL_ID+'\n'+script_text(script)).encode())[:24]
    if (root/sig/'skyler-receipt.json').is_file():return synthesize(script,root)
    audio,marks=synthesize(script,shared_cache())
    dest=root/sig;dest.mkdir(parents=True,exist_ok=True)
    with file_lock(dest/'copy.lock'):
        for src in (audio,marks,audio.parent/'skyler-receipt.json'):
            dump(dest/src.name,src.read_bytes())
    return synthesize(script,root)

def verified_marks(script, response):
    # The provider may include the non-spoken delivery instruction in its raw
    # character alignment. Retain audio offsets and discard only that prefix.
    marks = {}
    for key in ('alignment', 'normalized_alignment'):
        row = response.get(key)
        if not row:
            continue
        characters = row.get('characters', [])
        begin = row.get('character_start_times_seconds', [])
        end = row.get('character_end_times_seconds', [])
        if len(characters) != len(begin) or len(characters) != len(end):
            continue
        offset = 0
        while offset < len(characters) and len(''.join(characters[:offset])) < len(DIRECTION):
            offset += 1
        if ''.join(characters[:offset]) != DIRECTION:
            offset = 0
        marks[key] = dict(characters=characters[offset:],
                          character_start_times_seconds=begin[offset:],
                          character_end_times_seconds=end[offset:])
    if not exact_timestamps(tokens(script), marks):
        raise RuntimeError('Skyler 逐词时码与完整英文原稿不符，已保留官方响应，不会重复提交。')
    return marks

def synthesize(script,cache_root):
    text=script_text(script)
    if not text:raise ValueError('没有可供 Skyler 朗读的英文。')
    sig=sha((VOICE_ID+'\n'+MODEL_ID+'\n'+text).encode())
    d=Path(cache_root)/sig[:24];d.mkdir(parents=True,exist_ok=True)
    audio=d/'Skyler.mp3';stamps=d/'timestamps.json';ledger=d/'skyler-receipt.json';raw=d/'provider-response.json'
    with file_lock(d/'generation.lock'):
        info=json.loads(ledger.read_text(encoding='utf8')) if ledger.exists() else {}
        if info.get('status')=='done':
            if info.get('voice_id')!=VOICE_ID or info.get('text_sha256')!=sha(text.encode()) or not audio.exists() or not stamps.exists() or info.get('audio_sha256')!=sha(audio.read_bytes()) or info.get('timestamps_sha256')!=sha(stamps.read_bytes()):
                raise RuntimeError('Skyler 配音校验失败。请核实本期已生成记录。')
            return audio,stamps
        if info.get('status')=='submitted' and not raw.is_file():
            raise RuntimeError('上次 Skyler 提交结果未确认，未重复扣费。请在 ElevenLabs 历史记录核对后恢复。')
        if not raw.exists():
            auth=provider()
            info=dict(provider='ElevenLabs',transport=auth[0],voice_id=VOICE_ID,voice_name='Skyler',model_id=MODEL_ID,text_sha256=sha(text.encode()),characters=len(text),status='submitted')
            dump(ledger,info)
            try:response,req_id=request_audio(auth,text)
            except Rejected:
                info['status']='rejected';dump(ledger,info);raise
            dump(raw,dict(response=response,request_id=req_id))
        package=json.loads(raw.read_text(encoding='utf8'));response=package['response']
        data=base64.b64decode(response['audio_base64'],validate=True)
        marks={k:response[k] for k in ('alignment','normalized_alignment') if response.get(k)}
        if len(data)<=1024 or not exact_timestamps(tokens(script),marks):raise RuntimeError('Skyler 音频或逐词对时与原稿不符，已保留官方响应，不会重复提交。')
        dump(audio,data);dump(stamps,marks)
        info.update(status='done',request_id=package.get('request_id',''),audio_sha256=sha(data),timestamps_sha256=sha(stamps.read_bytes()),words=len(tokens(script)))
        dump(ledger,info);raw.unlink(missing_ok=True)
        return audio,stamps
