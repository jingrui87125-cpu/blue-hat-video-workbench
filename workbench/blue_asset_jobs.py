"""Persistent, user-triggered single-image previews for the blue account's reference shelf."""
import json
import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path

LOG = logging.getLogger(__name__)
JOB_ID = re.compile(r'[a-f0-9]{32}')
CATEGORY = re.compile(r'[a-z][a-z0-9_]{1,60}')


def save_record(file, record):
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=file.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(tmp, file)
    finally:
        tmp.unlink(missing_ok=True)


def make_image(folder, category, brief):
    from blue_generation import generate_sample
    output, record = generate_sample(folder, category, brief, folder/'generation')
    return output, record


class AssetJobs:
    def __init__(self, projects, account="revlmp"):
        from style_library import account_ok
        self.account=account_ok(account)
        self.prefix="blue" if account=="revlmp" else "red"
        self.projects = projects
        self.base = projects/f'.{self.prefix}-asset-jobs'
        self.lock = threading.RLock()
        self.active = set()

    def folder(self, key):
        if not isinstance(key, str) or not JOB_ID.fullmatch(key):
            raise ValueError('素材任务编号无效。')
        folder = self.base/key
        if folder.resolve() != folder:
            raise ValueError('素材任务路径无效。')
        return folder

    def state(self, key):
        with self.lock:
            folder = self.folder(key)
            file = folder/'job.json'
            if not file.is_file() or file.resolve() != file:
                raise FileNotFoundError('没有找到这张素材的生成记录。')
            data = json.loads(file.read_text(encoding='utf-8'))
            if data['status'] == 'running' and key not in self.active:
                data.update(status='interrupted', message='工作台曾关闭。可按原任务重试，已受理的图片任务会按供应商回执恢复。')
            return data

    def recent(self):
        if not self.base.exists():
            return []
        files = [p for p in self.base.glob('*/job.json') if p.resolve()==p and JOB_ID.fullmatch(p.parent.name)]
        rows = []
        for f in sorted(files,key=lambda p:p.stat().st_mtime,reverse=True)[:12]:
            try: rows.append(self.state(f.parent.name))
            except (ValueError,OSError,KeyError): continue
        return rows

    def submit(self, body):
        if not isinstance(body,dict): raise ValueError('素材请求格式有误。')
        key=body.get('id')
        folder=self.folder(key)
        category=body.get('category')
        brief=body.get('brief')
        if not isinstance(category,str) or not CATEGORY.fullmatch(category): raise ValueError('请选择素材含义。')
        if not isinstance(brief,str) or not 1<=len(brief.strip())<=900: raise ValueError('请用 1 至 900 字写明要生成的新内容。')
        brief=brief.strip()
        with self.lock:
            prior = self.state(key) if (folder/'job.json').exists() else None
            if prior:
                if (category,brief)!=(prior['category'],prior['brief']): raise ValueError('请为不同内容创建不同的素材任务。')
                if prior['status'] in ('done','running') or body.get('retry') is not True: return prior
            if self.active: raise ValueError('已有一张独立素材正在生成，请等它完成后再提交。')
            folder.mkdir(parents=True,exist_ok=True)
            state=dict(id=key,category=category,brief=brief,status='running',message='正在匹配同义参考并生成新图。',created=(prior or {}).get('created',time.time()))
            save_record(folder/'job.json',state)
            self.active.add(key)
            threading.Thread(target=self.run,args=(folder,state.copy()),daemon=True).start()
        return state

    def run(self,folder,state):
        key=state['id']
        try:
            from style_library import snapshot_entries, snapshot_project
            if not (folder/'style-references').exists():
                snapshot_project(folder, {'account_preset':self.account}, projects=self.projects)
            elif not snapshot_entries(folder):
                raise ValueError('原任务的参考素材快照不完整。')
            source,receipt=make_image(folder,state['category'],state['brief'])
            tmp=folder/'asset.tmp.png'
            from blue_generation import finish_sample
            finish_sample(source,tmp,receipt)
            os.replace(tmp,folder/'asset.png')
            reference={k:receipt[k] for k in ('reference_name','reference_id','reference_sha256','category_id','reference_size','requested_ratio','trim_chroma','trim_applied') if k in receipt}
            state.update(status='done',message='新素材已生成，请核对数字、单位和文案。',reference=reference,
                         download_url=f'/{self.prefix}-assets/{key}/asset.png')
        except Exception as exc:
            LOG.warning('Blue reference generation failed (%s): %s',key,type(exc).__name__)
            msg=str(exc).splitlines()[0][:320] if str(exc) else '图片服务未返回有效素材。'
            msg=re.sub(r'https?://\S+|(?i:bearer)\s+\S+', '[服务信息]',msg)
            state.update(status='failed',message=msg)
        finally:
            with self.lock:
                try: save_record(folder/'job.json',state)
                finally: self.active.discard(key)

