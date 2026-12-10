"""Toookens public media API. A durable task receipt precedes every billable POST."""
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from decimal import Decimal
from uuid import uuid4
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PIL import Image
from file_lock import file_lock

HOST = 'https://api.toookens.com'
IMAGE_MODEL = 'gpt-image-2'


def provider():
    name = (os.environ.get('VIDEO_IMAGE_PROVIDER') or os.environ.get('VIDEO_ASSET_PROVIDER') or 'toookens').lower().strip()
    if name not in ('toookens', 'dreamina'):
        raise ValueError('VIDEO_IMAGE_PROVIDER 须为 toookens 或 dreamina。')
    return name


def _secret():
    key = os.environ.get('TOOOKENS_API_KEY', '').strip()
    if not key and sys.platform == 'win32':
        from windows_credentials import read_key
        key = read_key('toookens')
        if not key:
            raise RuntimeError('生成素材需要 Toookens API 密钥。请打开「配置制作密钥」填写后重试。')
    if not key and sys.platform == 'darwin':
        item = subprocess.run(['/usr/bin/security', 'find-generic-password',
                               '-s', 'social-video-workbench.toookens',
                               '-a', 'asset-generation', '-w'],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
        if not item.returncode:
            key = item.stdout.decode().strip()
    if not key:
        raise RuntimeError('缺少 Toookens 素材密钥，请设置 TOOOKENS_API_KEY 或在本机钥匙串中配置社媒视频素材密钥。')
    return key


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _api(path, *, key=None, data=None, content_type='application/json', upload=False, timeout=65):
    if not path.startswith('/') or path.startswith('//'):
        raise ValueError('无效的 Toookens 端点。')
    headers = {'Accept':'application/json', 'User-Agent':'SocialVideoWorkbench/1'}
    if key:
        if upload:
            headers['X-API-Key'] = key
        else:
            headers['Authorization'] = 'Bearer '+key
    if isinstance(data, dict):
        data = json.dumps(data, ensure_ascii=False).encode()
    if data is not None:
        headers['Content-Type'] = content_type
    request = Request(HOST+path, data=data, headers=headers)
    try:
        with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            body = json.load(response)
            return body, {k.lower():v for k,v in response.headers.items()}
    except HTTPError as exc:
        # A provider error may echo a signed URL, request contents or key; surface
        # structured short codes, never the raw response, request body or headers.
        try:
            obj = json.loads(exc.read(4096))
            error = obj.get('error') or obj
            code = error.get('code') if isinstance(error, dict) else None
            code = code if isinstance(code,str) and re.fullmatch(r'[a-zA-Z][\w.-]{0,90}',code) else ''
        except (ValueError, AttributeError, UnicodeDecodeError):
            code = ''
        raise ApiError(exc.code,code) from None


class ApiError(RuntimeError):
    def __init__(self,status,code):
        self.status = status
        super().__init__(f'Toookens HTTP {status}' + ((' · '+code) if code else ''))


def _model(model, kind, key=None):
    query = '/api/proxy/models/?'+urlencode({'task_type':kind})
    catalog,_ = _api(query,key=key)
    match = next((r for r in catalog.get('models',[]) if r['name'].lower()==model.lower()),None)
    if not match:
        raise ValueError(f'Toookens 的{kind}目录中未找到 {model}。请核对模型名和账号授权。')
    path = '/api/proxy/models/detail/?'+urlencode({'id':match['id']})
    info,_ = _api(path,key=key)
    info = info.get('model',info)
    if str(info.get('name','')).lower()!=model.lower():
        raise ValueError('Toookens 模型详情与所选模型不一致。')
    return info,HOST+path


def _available_model(model, kind, key):
    # The marketplace omits private models that a specific account has been granted.
    visible,_ = _api('/v1/models', key=key)
    if model.casefold() not in {str(row.get('id','')).casefold() for row in visible.get('data',[])}:
        raise ValueError(f'Toookens 当前素材密钥没有 {model} 权限，请在 Key 管理中核对授权模型。')
    return _model(model,kind,key)


def _size(ratio, caps):
    target = {'21:9':'1792x768','3:2':'1536x1024','16:9':'1536x864',
              '9:16':'864x1536','1:1':'1024x1024','2:3':'1024x1536',
              '3:4':'960x1280','4:3':'1280x960'}.get(ratio)
    if not target:
        raise ValueError('不支持的首镜画幅 '+ratio)
    if target in caps.get('supported_sizes',[]):
        return target
    w,h=map(int,target.split('x'))
    limits=caps.get('custom_size_constraints') or {}
    if (caps.get('supports_custom_size') and limits.get('minimum_pixels',0)<=w*h
        <=limits.get('maximum_pixels',w*h) and w % (limits.get('step') or 1)==0
        and h % (limits.get('step') or 1)==0 and limits.get('aspect_ratio_min',0)<=w/h
        <=limits.get('aspect_ratio_max',w/h)):
        return target
    allowed = [s for s in caps.get('supported_sizes',[]) if re.fullmatch(r'\d+x\d+',s)]
    if not allowed:
        return caps['default_size']
    def distance(s):
        a,b=map(int,s.split('x'))
        return abs(a/b-w/h),abs(a*b-w*h)
    return min(allowed,key=distance)


def _estimate(model,size,ref_count):
    pricing=model['pricing']
    if re.fullmatch(r'\d+x\d+',size):
        w,h=map(int,size.split('x'))
    else:
        w=h=None
    caps=model.get('image_size_capabilities',{})
    unit=next((item.get('estimated_unit_price') for item in caps.get('options',[])
               if item.get('value')==size),None)
    if unit is None and w:
        limits=(caps.get('billing_policy') or {}).get('tier_boundaries',{})
        for tier,limit in limits.items():
            if ((not limit.get('max_pixels') or w*h<=limit['max_pixels']) and
                (not limit.get('max_long_edge') or max(w,h)<=limit['max_long_edge'])):
                unit=pricing.get('image_resolution_prices',{}).get(tier)
                break
    if unit is None:
        unit=pricing.get('effective',{}).get('image_to_image' if ref_count else 'text_to_image')
    if unit is None:
        return None
    config=pricing.get('input_image_pricing') or {}
    fee=max(0,ref_count-int(config.get('free_count',0))) * Decimal(str(config.get('unit_price') or 0))
    return str(Decimal(str(unit))+fee)


def _https_url(url):
    link=urlsplit(url or '')
    if link.scheme!='https' or not link.hostname or link.username or link.password:
        raise ValueError('供应商返回的媒体地址无效。')
    return url


def _upload(reference,key):
    ref=Path(reference)
    boundary='workbench-'+uuid4().hex
    ext=ref.suffix.lower()
    mime=mimetypes.guess_type(ref.name)[0] or 'application/octet-stream'
    # The source filename can contain local project details; only transmit its type.
    body=(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="reference{ext}"\r\n'
          f'Content-Type: {mime}\r\n\r\n').encode()+ref.read_bytes()+f'\r\n--{boundary}--\r\n'.encode()
    result,_=_api('/api/proxy/files/upload/',key=key,data=body,upload=True,
                  content_type='multipart/form-data; boundary='+boundary)
    entry=result.get('file') or (result.get('data') or {}).get('file') or {}
    return _https_url(entry.get('url') or result.get('url'))


def _save(path, value):
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=path.parent,delete=False) as f:
        json.dump(value,f,ensure_ascii=False,indent=2)
    os.replace(f.name,path)


class SecureMediaRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _https_url(newurl)
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def _download(url,file):
    # All media URLs (including signed third-party CDN URLs) are fetched anonymously.
    try:
        with build_opener(SecureMediaRedirect()).open(_https_url(url),timeout=150) as resp:
            with tempfile.NamedTemporaryFile(dir=file.parent,delete=False) as sink:
                temp=Path(sink.name)
                try:
                    total=0
                    while True:
                        chunk=resp.read(512*1024)
                        if not chunk:break
                        total+=len(chunk)
                        if total>600*1024*1024:
                            raise ValueError('返回媒体超过 600 MB。')
                        sink.write(chunk)
                except BaseException:
                    sink.close()
                    temp.unlink(missing_ok=True)
                    raise
        try:
            with Image.open(temp) as img:
                img.load()
                # Input could be PNG, JPEG or WebP; honor our declared file format.
                with tempfile.NamedTemporaryFile(suffix='.png',dir=file.parent,delete=False) as out:
                    img.convert('RGBA').save(out,format='PNG')
                os.replace(out.name,file)
        finally:
            temp.unlink(missing_ok=True)
    except (HTTPError,URLError,OSError) as exc:
        raise RuntimeError('生成媒体下载失败，可原样重试以恢复已受理的任务。') from None


def _record_usage(info, body):
    # Keep usage and original charges attributable to this task, never a wallet total.
    for obj in (body,body.get('task') or {}):
        if not isinstance(obj,dict):continue
        for k in ('request_id','request_log_id'):
            if obj.get(k):info[k]=str(obj[k])[:150]
        if isinstance(obj.get('usage'),dict):
            info['usage']={k:v for k,v in obj['usage'].items() if isinstance(v,(int,float))}
        for record in (obj,obj.get('billing') or {},obj.get('usage') or {}):
            if isinstance(record,dict) and record.get('billed_amount') is not None:
                info['settled_amount']=str(Decimal(str(record['billed_amount'])))
                info['settled_currency']=record.get('currency') or 'CNY'
                info['cost_source']='provider.billed_amount'


def _output(reply):
    task=reply.get('task') or reply
    output=task.get('output') or {}
    urls=output.get('image_urls') or []
    entries=task.get('data') or []
    if urls:return urls[0]
    return entries[0].get('url') if isinstance(entries,list) and entries and isinstance(entries[0],dict) else None


def generate(cache,op,prompt,flags,reference=None):
    if op not in ('text2image','image2image'):
        raise ValueError('未知素材任务 '+op)
    opts=dict(f[2:].split('=',1) for f in flags if f.startswith('--') and '=' in f)
    model=os.environ.get('TOOOKENS_IMAGE_MODEL',IMAGE_MODEL)
    ref_hash=hashlib.sha256(Path(reference).read_bytes()).hexdigest() if reference else None
    if op!='text2image' and not reference:
        raise ValueError('参考生成需要输入图片。')
    aspect=opts.get('ratio','21:9')
    # Keep image-cache keys from the original mixed-media profile.
    sid=hashlib.sha256(json.dumps([1,op,model,prompt,aspect,ref_hash,None,None],
                       ensure_ascii=False).encode()).hexdigest()[:24]
    path=Path(cache)/'toookens'/sid
    path.mkdir(parents=True,exist_ok=True)
    ledger=path/'job.json'
    result=path/'source.png'
    with file_lock(path/'.lock'):
        info=json.loads(ledger.read_text(encoding='utf-8')) if ledger.is_file() else {}
        if info.get('state')=='done' and result.is_file():
            info['cache_hits']=info.get('cache_hits',0)+1
            _save(ledger,info)
            return result
        if info.get('state')=='submitting' and not info.get('task_id'):
            raise RuntimeError(f'Toookens 上次提交结果不确定。请在调用记录核对任务号，并将 task_id 填入 {ledger} 后继续，避免再次扣费。')
        if info.get('state')=='failed':
            raise RuntimeError(f'Toookens 已将该任务标为 {info.get("task_status","失败")}。请查看任务号 {info.get("task_id")}。')
        key=_secret()
        if not info.get('task_id'):
            details,source=_available_model(model,'image',key)
            model=details['name']
            api='/v1/images/generations'
            body={'model':model}
            info={'provider':'Toookens','model':model,'operation':op,'reference_sha256':ref_hash,'requested_at':time.time(),
                  'pricing_source':source,'currency':details['pricing'].get('currency','CNY'),
                  'cost_source':'未收到已结算金额，请用平台用量记录对账','estimated_amount':None,
                  'settled_amount':None,'cache_hits':0}
            mode='image_to_image' if reference else 'text_to_image'
            if mode not in details.get('supported_operation_modes',[]):
                raise ValueError(f'{model} 不支持 {mode}。')
            size=_size(aspect, details['image_size_capabilities'])
            info.update(size=size,estimated_amount=_estimate(details,size,int(reference is not None)),
                        price_basis='模型详情公布的输出分辨率估算，加上计费参考图数量')
            body.update(prompt=prompt,size=size,n=1,processing_mode='async',response_format='url',operation_mode=mode)
            if model.casefold()=='gpt-image-2':
                body['reasoning_effort']='medium'
                choice=next((v for v in details['image_size_capabilities'].get('options',[])
                             if v.get('value')==size),{})
                info.update(reasoning_effort='medium',
                            estimated_billing_tier=choice.get('estimated_billing_tier'),
                            price_basis='账户模型卡的输出长边计费档、medium 推理强度及输入参考图单价；最终按交付图结算')
            if reference:body['image']=_upload(reference,key)
            info['state']='submitting';_save(ledger,info)
            try:
                reply,headers=_api(api,key=key,data=body,timeout=120)
            except ApiError as e:
                if e.status in (400,401,403,404,413,415,422,429):
                    info.update(state='rejected',http_status=e.status);_save(ledger,info)
                raise
            _record_usage(info,reply)
            task_id=reply.get('task_id') or (reply.get('task') or {}).get('task_id') or headers.get('x-deepserve-task-id') or reply.get('id')
            if task_id:
                info.update(task_id=str(task_id),state='pending')
            if headers.get('x-request-id'):info['request_id']=headers['x-request-id']
            _save(ledger,info)
            url=_output(reply)
            if url:
                _download(url,result)
                info.update(state='done',file=result.name);_save(ledger,info)
                return result
            if not task_id:
                raise RuntimeError('Toookens 未返回任务编号。请核对调用记录后继续。')
        deadline=time.monotonic()+float(os.environ.get('TOOOKENS_WAIT_SECONDS','1100'))
        query='/v1/images/tasks/'+quote(info['task_id'],safe='')
        while time.monotonic()<deadline:
            try:
                reply,_=_api(query,key=key)
            except (URLError,TimeoutError):
                time.sleep(4);continue
            except ApiError as e:
                if e.status==429 or e.status>=500:
                    time.sleep(6);continue
                raise
            task=reply.get('task') or reply
            status=str(task.get('task_status') or task.get('status') or '').lower()
            _record_usage(info,reply)
            info['task_status']=status
            _save(ledger,info)
            if status in ('failed','error','cancelled','canceled','rejected','expired'):
                info['state']='failed'
                _save(ledger,info)
                raise RuntimeError(f'Toookens 任务 {info["task_id"]} 已{status}。请按任务号查看平台记录。')
            url=_output(reply)
            if url and status in ('succeeded','successful','success','completed','done',''):
                _download(url,result)
                info.update(state='done',file=result.name,completed_at=time.time());_save(ledger,info)
                return result
            time.sleep(min(20,max(2,int(reply.get('poll_after_seconds') or 4))))
        raise RuntimeError(f'Toookens 任务 {info["task_id"]} 仍在处理。再次运行会继续查询同一任务。')
