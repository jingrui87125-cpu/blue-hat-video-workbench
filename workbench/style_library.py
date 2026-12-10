"""Versioned local style references for the RevLMP account."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import uuid
from email import policy
from email.parser import BytesParser
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError
from file_lock import file_lock

FACTORY = Path(__file__).resolve().parent / "assets" / "blue_style_refs"
ROUTE = "/api/account-presets/revlmp/style-library"
RED_FACTORY=FACTORY.parent/"red_style_refs"
ACCOUNTS=("revlmp","torqlyncars")
def account_ok(a):
    if a not in ACCOUNTS:raise ValueError("未知的账号素材库。")
    return a

MIB = 1024 * 1024
MAX_BATCH = 96 * MIB
MAX_FILES = 32
MAX_FILE = 40 * MIB
IMAGES = {".png":"PNG", ".jpg":"JPEG", ".jpeg":"JPEG", ".webp":"WEBP"}
MOVIES = {".mp4",".mov",".webm"}
SHA = re.compile(r"[0-9a-f]{64}")


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".pending-" + uuid.uuid4().hex)
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def local_path(root, name):
    relative=Path(name)
    p=root/relative
    if not name or relative.is_absolute() or relative.drive or ".." in relative.parts or p.resolve()!=p or not p.is_relative_to(root):
        raise ValueError("素材库文件路径无效。")
    return p


def _root(projects,account="revlmp"):
    return local_path(Path(projects).resolve(),f".account-presets/{account_ok(account)}/style-library")


def _digest(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda:f.read(1024*1024),b""): h.update(block)
    return h.hexdigest()


def _local(root):
    f=local_path(root,"index.json")
    return _read(f)["entries"] if f.is_file() else []


def content(projects,account="revlmp"):
    factory=FACTORY if account_ok(account)=="revlmp" else RED_FACTORY
    cfg=_read(local_path(factory,"catalog.json"))
    cats=cfg["categories"]
    ids={c["id"] for c in cats}
    entries=[]
    for base, rows, origin in [(factory,cfg["entries"],"factory"),(_root(projects,account),_local(_root(projects,account)),"local")]:
        for row in rows:
            if row["category_id"] not in ids:
                raise ValueError("素材库中有未登记的分类。")
            p=local_path(base,row["path"])
            if not p.is_file(): raise ValueError("素材库缺少参考图："+row["name"])
            entries.append({**row, "kind":row.get("kind","image"),"origin":origin,"path":p})
    if len({r["id"] for r in entries})!=len(entries):raise ValueError("素材库条目编号重复。")
    return cats,entries


def view(projects,account="revlmp"):
    cats,entries=content(projects,account)
    fields=("id","category_id","name","kind","origin","meaning","style","guidance","exclusions","visible_text")
    return {"categories":cats,"entries":[{k:r[k] for k in fields if k in r} for r in entries]}


def image_for(projects,entry_id,account="revlmp"):
    return next((r["path"] for r in content(projects,account)[1] if r["id"]==entry_id),None)


def parse_upload(ctype,body):
    if not 0<len(body)<=MAX_BATCH:raise ValueError("每批素材总大小不能超过 96 MB。")
    msg=BytesParser(policy=policy.default).parsebytes(("Content-Type: "+ctype+"\r\nMIME-Version: 1.0\r\n\r\n").encode("ascii")+body)
    if not msg.is_multipart() or msg.defects:raise ValueError("请重新选择参考素材。")
    files=[]; cats=None
    for part in msg.iter_parts():
        k=part.get_param("name",header="content-disposition")
        if part.get_content_disposition()!="form-data":raise ValueError("参考素材表单无效。")
        d=part.get_payload(decode=True)
        if k=="assignments" and part.get_filename() is None and cats is None and isinstance(d,bytes) and len(d)<=8192:
            cats=json.loads(d.decode("utf-8")); continue
        if k!="files" or not part.get_filename() or not isinstance(d,bytes) or not 0<len(d)<=MAX_FILE or len(files)>=MAX_FILES:
            raise ValueError("请分批上传，每批 1–32 个文件，每个不超过 40 MB。")
        name=re.split(r"[/\\]",part.get_filename())[-1]
        if not name.strip() or len(name)>220 or any(ord(ch)<32 for ch in name):raise ValueError("素材文件名无效。")
        files.append((name,d))
    if not files or not isinstance(cats,list) or len(cats)!=len(files) or not all(isinstance(c,str) for c in cats):
        raise ValueError("请为每个素材确认一种含义。")
    return list(zip(files,cats))


def _make_reference(src, out):
    ext=src.suffix.lower()
    if ext in MOVIES:
        from shotcut import media_tool
        try:
            demux="matroska" if ext==".webm" else "mov"
            info=json.loads(subprocess.check_output([media_tool("ffprobe"),"-v","error","-protocol_whitelist","file,pipe","-f",demux,"-select_streams","v:0","-show_entries","stream=codec_type,width,height:format=duration,format_name","-of","json",str(src)],timeout=20,stderr=subprocess.DEVNULL))
            st=info["streams"][0]; dur=float(info["format"]["duration"])
            if not {"mov","mp4","matroska","webm"}.intersection(info["format"]["format_name"].split(",")) or st["width"]*st["height"]>35_000_000 or not 0<dur<=600:raise ValueError()
            subprocess.run([media_tool("ffmpeg"),"-nostdin","-y","-v","error","-protocol_whitelist","file,pipe","-f",demux,"-ss",str(min(dur*.33,3)),"-i",str(src),"-frames:v","1","-vf","scale=w='min(1280,iw)':h='min(1280,ih)':force_original_aspect_ratio=decrease","-threads","1",str(out)],timeout=35,check=True,stderr=subprocess.DEVNULL)
            if not out.is_file():raise ValueError()
        except (KeyError,IndexError,ValueError,OSError,subprocess.SubprocessError):
            raise ValueError("无法提取视频参考帧，请使用可播放的 MP4、MOV 或 WebM（最长 10 分钟）。") from None
        return "video"
    if ext not in IMAGES:raise ValueError("仅支持 PNG、JPG、WebP、MP4、MOV 和 WebM。")
    try:
        with Image.open(src) as im:
            if im.format!=IMAGES[ext] or im.width*im.height>32_000_000 or getattr(im,"is_animated",False):
                raise ValueError()
            im=ImageOps.exif_transpose(im)
            im.thumbnail((1600,1600),Image.Resampling.LANCZOS)
            mode="RGBA" if "A" in im.getbands() or "transparency" in im.info else "RGB"
            clean=im.convert(mode);clean.info.clear();clean.save(out,"WEBP",quality=92,method=4)
    except (UnidentifiedImageError,ValueError,OSError,Image.DecompressionBombError):
        raise ValueError("图片无法读取、尺寸过大或格式与扩展名不符；请使用静态 PNG、JPG 或 WebP。") from None
    return "image"


_UPLOAD_LOCK=threading.Lock()
def add_upload(projects,ctype,body,account="revlmp"):
    # A Windows resolver can observe a partially created directory tree while
    # another thread is initializing the very first upload on this machine.
    with _UPLOAD_LOCK:
        return _add_upload(projects,ctype,body,account)

def _add_upload(projects,ctype,body,account):
    files=parse_upload(ctype,body)
    catdefs,existing=content(projects,account); cats={c["id"] for c in catdefs}
    if any(c not in cats for _,c in files):raise ValueError("素材含义无效，请重新选择。")
    root=_root(projects,account);root.mkdir(parents=True,exist_ok=True)
    batch=uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix=".incoming-",dir=root) as folder:
        stage=Path(folder); prepared=[]
        known={r["source_sha256"]:r["category_id"] for r in existing if r.get("source_sha256") and r["origin"]=="factory"}
        for (name,d),cat in files:
            srcsha=hashlib.sha256(d).hexdigest()
            if srcsha in known:
                if known[srcsha]!=cat:raise ValueError("同一份素材不能同时登记为两种含义："+name)
                continue
            known[srcsha]=cat
            suffix=Path(name).suffix.lower()
            if suffix not in IMAGES.keys()|MOVIES: raise ValueError("参考素材格式不支持："+name)
            source=stage/(srcsha+suffix);source.write_bytes(d)
            ref=stage/(srcsha+"-ref.webp")
            kind=_make_reference(source,ref)
            key="upload-"+srcsha
            prepared.append(dict(id=key,name=name,category_id=cat,kind=kind,sha256=_digest(ref),
                                 source_sha256=srcsha,path=f"batches/{batch}/{ref.name}",
                                 original=f"batches/{batch}/{source.name}"))
        with file_lock(local_path(root,"index.lock")):
            before=_local(root);old={r["id"]:r for r in before};new=[]
            for r in prepared:
                if r["id"] not in old:new.append(r)
                elif old[r["id"]]["category_id"]!=r["category_id"]:
                    raise ValueError("这个文件已按其他含义入库："+r["name"]+"。请在库中更改分类。")
            if len(before)+len(new)>2000:raise ValueError("本机素材库最多可保存 2000 项。")
            if new:
                dest=local_path(root,"batches/"+batch);dest.parent.mkdir(exist_ok=True)
                dest.mkdir()
                try:
                    for r in new:
                        for field in ("original","path"):
                            n=Path(r[field]).name
                            os.replace(stage/n,dest/n)
                    write_json(local_path(root,"index.json"),{"entries":before+new})
                except BaseException:
                    shutil.rmtree(dest);raise
    return {"added":len(new),"skipped":len(files)-len(new)}


def reclassify(projects,entry_id,category,account="revlmp"):
    cats,_=content(projects,account)
    if not isinstance(category,str) or category not in {c["id"] for c in cats}:raise ValueError("未知的素材含义。")
    root=_root(projects,account)
    with file_lock(local_path(root,"index.lock")):
        rows=_local(root)
        match=next((r for r in rows if r["id"]==entry_id),None)
        if not match:raise ValueError("只有本机上传的参考可更改分类。")
        match["category_id"]=category
        write_json(local_path(root,"index.json"),{"entries":rows})


def snapshot_project(project,manifest,*,projects=None):
    account=manifest.get("account_preset")
    if account not in ACCOUNTS:return
    project=Path(project).resolve()
    directory=local_path(project,"style-references")
    if directory.exists(): raise ValueError("本期的参考素材快照已存在。")
    # Standalone projects retain their assets after moving/installing a later workbench.
    _,rows=content(project.parent if projects is None else projects,account); frozen=[]
    with tempfile.TemporaryDirectory(prefix=".refs-",dir=project) as tmp:
        pending=Path(tmp)/"files"; pending.mkdir()
        for ix,row in enumerate(rows):
            name=f"ref-{ix:04d}"+row["path"].suffix.lower()
            shutil.copyfile(row["path"],pending/name)
            actual=_digest(pending/name)
            frozen.append({**{k:v for k,v in row.items() if k not in ("original","source_sha256","path")},
                           "sha256":actual,"path":name})
        write_json(pending/"snapshot.json",{"version":1,"account":account,"entries":frozen})
        os.replace(pending,directory)
    manifest["style_reference_count"]=len(frozen)


def snapshot_entries(project):
    project=Path(project).resolve()
    root=local_path(project,"style-references")
    file=local_path(root,"snapshot.json")
    if not file.is_file():return []
    data=_read(file)
    if data.get("account") not in ACCOUNTS:return []
    rows=[]
    for row in data["entries"]:
        p=local_path(root,row["path"])
        if not p.is_file():raise ValueError("本期参考图缺失："+row["name"])
        rows.append({**row,"path":p,"account":data["account"]})
    return rows
