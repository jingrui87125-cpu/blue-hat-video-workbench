"""Local intake, opening-shot review, and export for the series editor."""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
import zipfile
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote, urlsplit
from urllib.request import urlopen

from PIL import Image, ImageFont, UnidentifiedImageError
from project_library import (ProjectConflict, apply_management, attachments_for, display_name,
                             library_metadata, local_file, project_record)
from workbench_preview import make_preview
from blue_asset_jobs import AssetJobs
import style_library
import jianying_native
from account_presets import list_presets, apply_preset, commit_default_ip

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "workbench_web"
DEFAULT_PORT = 8925
APP_ID = "redhat-video-workbench"
ACCOUNT = "torqlyncars"
BUILD_LABEL = "红帽 Torqlyncars 2026.12.10.2"
MIB = 1024 * 1024
MAX_UPLOAD = 96 * MIB
FONTS = {
    "roboto-condensed": ("Roboto Condensed Black", "assets/template/RobotoCondensed-Black.ttf"),
    "roboto": ("Roboto Black", "assets/type/Roboto-Black.ttf"),
    "poppins-black": ("Poppins Black Italic", "assets/type/POPPINS-BLACKITALIC.TTF"),
    "poppins-extra": ("Poppins ExtraBold Italic", "assets/type/POPPINS-EXTRABOLDITALIC.TTF"),
}
TEAM_BUILD = os.environ.get('WORKBENCH_TEAM') == '1'
DEFAULTS = {"subtitle_font":"roboto-condensed", "title_font":"series","performance_mode":"local" if TEAM_BUILD else "dreamina",
            "subtitle_size":110, "title_size":108}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
BRIEF_EXT = {".docx", ".xlsx", ".csv", ".tsv"}
TYPES = {
    "brief": BRIEF_EXT, "front": IMAGE_EXT, "poses": IMAGE_EXT, "expressions": IMAGE_EXT,
    "vehicle": IMAGE_EXT, "background": IMAGE_EXT, "emblem": IMAGE_EXT,
    "subtitle_font_file": {".ttf", ".otf"}, "title_font_file": {".ttf", ".otf"},
    "audio": {".wav", ".mp3", ".m4a"},
    "performance_video": {".mov", ".mp4", ".webm"},
    "action_clips": {".mov", ".mp4", ".webm"},
}
LABELS = {"brief":"需求表","front":"IP 正面图","poses":"动作图","expressions":"表情集",
          "vehicle":"首镜主体图","background":"底图","emblem":"车标","audio":"口播","performance_video":"人物动作视频",
          "action_clips":"附加动作",
          "subtitle_font_file":"字幕字体","title_font_file":"花字字体"}
STATIC = {"/":("index.html","text/html; charset=utf-8"), "/app.js":("app.js","text/javascript; charset=utf-8"),
          "/blue_asset_jobs.js":("blue_asset_jobs.js","text/javascript; charset=utf-8"),
          "/library.js":("library.js","text/javascript; charset=utf-8"), "/library.css":("library.css","text/css; charset=utf-8"),
          "/style.css":("style.css","text/css; charset=utf-8")}
PROJECT_ID = r"[a-f0-9]{32}"


def save_json(path, value):
    stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix="." + path.name + ".", suffix=".tmp",
                                         delete=False, mode="w", encoding="utf-8")
    pending = Path(stream.name)
    try:
        with stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def safe_name(value):
    name = re.split(r"[\\/]", value)[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip(" .")
    stem, extension = os.path.splitext(name)
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", stem, re.I):
        stem = "_" + stem
    # Keep Unicode model names and the original extension; fit common filesystem limits.
    while len((stem + extension).encode("utf-8")) > 190 and stem:
        stem = stem[:-1]
    return stem + extension


def check_performance_background(path, duration, video):
    """Reject a finished reference edit early. Sample only the border of the presenter plate."""
    import numpy as np
    from shotcut import alpha_decoder, media_tool

    for timecode in (min(.1,duration/4),duration*.50,max(.1,duration-.16)):
        data=subprocess.check_output([media_tool('ffmpeg'),'-nostdin','-v','error','-ss',f'{timecode:.3f}',
            *alpha_decoder(video),'-i',str(path),'-map','0:v:0','-vf','scale=72:128:flags=area,format=rgba','-frames:v','1',
            '-f','rawvideo','-pix_fmt','rgba','-threads','1','pipe:1'],stderr=subprocess.DEVNULL,timeout=30)
        if len(data)!=72*128*4:
            raise ValueError('无法抽取动作素材的画面。请检查视频能否正常播放。')
        pixels=np.frombuffer(data,dtype=np.uint8).reshape(128,72,4).astype('int16')
        border=np.concatenate((pixels[:2].reshape(-1,4),pixels[-2:].reshape(-1,4),
                               pixels[2:-2,:2].reshape(-1,4),pixels[2:-2,-2:].reshape(-1,4)))
        green=border[:,1]-np.maximum(border[:,0],border[:,2])>42
        transparent=border[:,3]<32
        if np.mean(green|transparent)<.75:
            raise ValueError('这里需要可直接上片的本 IP 透明或绿幕动作。成片可作动作参考；只提供正面图也可重新生成表演。')


def check_file(field, path):
    suffix = path.suffix.lower()
    if suffix not in TYPES[field]:
        raise ValueError(f"{LABELS[field]}文件格式不支持。")
    if path.stat().st_size == 0:
        raise ValueError(f"{LABELS[field]}是空文件，请重新选择。")
    if field in ('performance_video','action_clips'):
        from shotcut import media_tool
        try:
            data=json.loads(subprocess.check_output([media_tool('ffprobe'),'-v','error','-select_streams','v:0',
                '-show_entries','stream=width,height,duration,codec_name:stream_tags=alpha_mode:format=duration','-of','json',str(path)],
                stderr=subprocess.DEVNULL,timeout=30))
            video=data['streams'][0]
            minimum=2.96 if field=='action_clips' else 8.96
            duration=float(video.get('duration') or data['format']['duration'])
            if abs(video['width']/video['height']-9/16)>.018 or duration<minimum:
                raise ValueError()
        except (KeyError,IndexError,ValueError,subprocess.SubprocessError) as exc:
            duration=3 if field=='action_clips' else 9
            raise ValueError(f'人物动作视频需要 9∶16 竖屏和至少 {duration} 秒的连续表演。') from exc
        try:
            check_performance_background(path,duration,video)
        except subprocess.SubprocessError as exc:
            raise ValueError('无法读取人物动作的绿幕或透明背景。') from exc
    if suffix in IMAGE_EXT:
        try:
            with Image.open(path) as image:
                if image.format not in {"PNG", "JPEG", "WEBP"}:
                    raise ValueError(f"{LABELS[field]}需要 PNG、JPEG 或 WebP 图片。")
                if image.width * image.height > 40_000_000:
                    raise ValueError(f"{LABELS[field]}请缩小至 4000 万像素以内。")
                image.verify()
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise ValueError(f"无法读取{LABELS[field]}，请重新导出图片。") from exc
    elif suffix in {".ttf", ".otf"}:
        try:
            ImageFont.truetype(str(path), 40)
        except OSError as exc:
            raise ValueError(f"无法读取{LABELS[field]}，请选择有效的 TTF 或 OTF。") from exc
    elif suffix in {".docx", ".xlsx"}:
        try:
            with zipfile.ZipFile(path) as archive:
                expected = "word/document.xml" if suffix == ".docx" else "xl/workbook.xml"
                if expected not in archive.namelist():
                    raise ValueError("需求表内容和文件扩展名不符。")
                if sum(e.file_size for e in archive.infolist()) > 192*MIB:
                    raise ValueError("需求表内嵌文件过大，请移出嵌入的图片或媒体后重试。")
        except zipfile.BadZipFile as exc:
            raise ValueError("需求表无法读取，请另存为 DOCX 或 XLSX 后重试。") from exc


def unpack_upload(content_type, body, project):
    header = ("Content-Type: "+content_type+"\r\nMIME-Version: 1.0\r\n\r\n").encode("ascii")
    message = BytesParser(policy=policy.default).parsebytes(header + body)
    if not message.is_multipart() or message.defects:
        raise ValueError("文件上传不完整，请重新选择后再试。")
    manifest = {"poses": [], "expressions": [], "action_clips":[]}
    form = {}
    for part in message.iter_parts():
        key = part.get_param("name", header="content-disposition")
        if part.get_content_disposition() != "form-data":
            raise ValueError("上传表单格式无效。")
        data = part.get_payload(decode=True)
        if not isinstance(data, bytes):
            raise ValueError("上传文件格式无效。")
        filename = part.get_filename()
        if filename is None:
            limit = {"mouth_boxes": 32768, "action_roles": 2048, "display_name": 480}.get(key, 160)
            if key not in {*DEFAULTS, "generate_missing", "mouth_boxes","action_roles", "display_name", "account_preset", "save_account_ip"} or key in form or len(data) > limit:
                raise ValueError("上传表单包含无效选项。")
            form[key] = data.decode("utf-8")
            continue
        if key not in TYPES:
            raise ValueError("无法识别上传的文件类别。")
        collection = key in {"poses", "expressions","action_clips"}
        if key in manifest and not collection:
            raise ValueError(f"{LABELS[key]}只需选择一个文件。")
        if collection and len(manifest[key]) >= 80:
            raise ValueError(f"一次最多上传 80 张{LABELS[key]}。")
        filename = safe_name(filename)
        directory = project / "inputs" / key
        if collection:
            directory /= str(len(manifest[key])+1)
        directory.mkdir(parents=True, exist_ok=True)
        if Path(filename).suffix.lower() not in TYPES[key]:
            raise ValueError(f"{LABELS[key]}格式不支持。")
        path = directory / filename
        path.write_bytes(data)
        check_file(key, path)
        relative = path.relative_to(project).as_posix()
        if collection:
            manifest[key].append(relative)
        else:
            manifest[key] = relative
    if form.get("account_preset") not in (None, "", ACCOUNT):
        raise ValueError("请选择红帽 Torqlyncars 预设。")
    form["account_preset"] = ACCOUNT
    apply_preset(project, manifest, form)
    if not manifest.get("brief") or not manifest.get("front"):
        raise ValueError("请提供一份需求表和一张 IP 正面图。")
    if "display_name" in form:
        manifest["display_name"] = display_name(form["display_name"])
    if "mouth_boxes" in form and (not manifest.get("mouth_boxes") or json.loads(form["mouth_boxes"] or "{}")):
        manifest["mouth_boxes"] = validated_mouth_boxes(form["mouth_boxes"], manifest)
    for target in ("subtitle", "title"):
        which = target+"_font"
        custom = manifest.get(which+"_file")
        font_id = form.get(which, DEFAULTS[which])
        if font_id not in FONTS and not (target=="title" and font_id=="series"):
            raise ValueError("字体选项无效，请重新选择。")
        size = form.get(target+"_size", str(DEFAULTS[target+"_size"]))
        if not size.isdecimal() or not 32 <= int(size) <= 180:
            raise ValueError("字号须为 32 至 180 之间的整数。")
        manifest[which] = font_id
        manifest[target+"_size"] = int(size)
        if custom:
            manifest[which+"_path"] = custom
        elif font_id in FONTS:
            path = ROOT / FONTS[font_id][1]
            # Store each project's chosen font alongside other inputs for portability.
            destination = project/"inputs"/"fonts"/path.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.is_file():
                shutil.copyfile(path, destination)
            manifest[which+"_path"] = destination.relative_to(project).as_posix()
    manifest["generate_missing"] = form.get("generate_missing") == "1"
    mode=form.get('performance_mode',DEFAULTS['performance_mode'])
    if mode not in ('dreamina','local'):
        raise ValueError('人物动作模式无效。')
    manifest['performance_mode']=mode
    if manifest['action_clips']:
        try:
            roles=json.loads(form.get('action_roles','[]'))
            if not roles:
                roles=['explain']*len(manifest['action_clips'])
            if not isinstance(roles,list) or len(roles)!=len(manifest['action_clips']) or any(
                role not in ('explain','inspect','compare','celebrate','invite') for role in roles):
                raise ValueError()
        except (TypeError,ValueError) as exc:
            raise ValueError('每个附加动作需配一个有效的用途。') from exc
        manifest['action_roles']=roles
    return manifest


def validated_mouth_boxes(raw, manifest):
    try:
        values = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("无法读取嘴部校准坐标，请重新框选。") from exc
    if not isinstance(values, dict) or set(values) - {"front", "poses", "expressions"}:
        raise ValueError("嘴部校准只支持上传的人物图。")
    result = {}
    for group, items in values.items():
        paths = [manifest["front"]] if group == "front" else manifest[group]
        if not isinstance(items, list) or len(items) != len(paths):
            raise ValueError("人物图和校准位置数量不一致，请重新生成预览。")
        for path, rect in zip(paths, items):
            if rect is None:
                continue
            if (not isinstance(rect, list) or len(rect) != 4
                or any(type(value) not in (int, float) for value in rect)
                or not (0 <= rect[0] < rect[2] <= 1 and 0 <= rect[1] < rect[3] <= 1)):
                raise ValueError("请在人物图内框选完整的嘴部。")
            result[path] = rect
    return result


class Workbench(ThreadingHTTPServer):
    def __init__(self, address, projects):
        self.projects = projects.resolve()
        self.projects.mkdir(parents=True, exist_ok=True)
        self.guard = threading.RLock()
        self.preview_slots = threading.BoundedSemaphore(2)
        self.style_upload_slot = threading.BoundedSemaphore(1)
        self.export_slot = threading.BoundedSemaphore(1)
        self.editing_projects = set()
        self.red_assets = AssetJobs(self.projects, ACCOUNT)

        self.jobs = {}
        # The browser TTS provider uses one active voice/editor at a time.
        self.worker = ThreadPoolExecutor(max_workers=1)
        super().__init__(address, Handler)

    def project_folder(self, project_id):
        folder = self.projects / project_id
        if not re.fullmatch(PROJECT_ID, project_id) or not folder.is_dir() or folder.resolve() != folder:
            raise FileNotFoundError("未找到这个项目。")
        return folder

    def project(self, project_id, *, delivery=True):
        with self.guard:
            folder = self.project_folder(project_id)
            manifest = local_file(folder, "manifest.json")
            preview = local_file(folder, "preview_assets.json")
            if not manifest or not preview:
                raise FileNotFoundError("未找到已保存的首镜项目。")
            state=self.job_state(project_id)
            result=project_record(folder, read_json(manifest), read_json(preview),
                                  library_metadata(folder), state, TYPES)
        if delivery and state:
            result["job"]=self.editing_state(project_id,state)
        return result

    def editing_state(self, project_id, state):
        data=dict(state)
        data.pop("jianying_run",None)
        data["jianying_format"]="none"
        if state.get("status") == "completed" and self.movie(project_id):
            data["jianying_format"]="zip"
            if state.get("started_ns"):
                data.update(jianying_format="jypack_auto",jianying_run=str(state["started_ns"]))
            if jianying_native.verified(self.projects/project_id,state):
                data.update(jianying_format="jypack",jianying_run=str(state["started_ns"]))
        elif state.get("status") in ("needs_review","failed") and self.candidate(project_id,state):
            data["jianying_format"]="zip"
        return data

    def list_projects(self):
        projects = []
        unavailable = 0
        for entry in self.projects.iterdir():
            if not re.fullmatch(PROJECT_ID, entry.name):
                continue
            try:
                projects.append(self.project(entry.name,delivery=False))
            except FileNotFoundError:
                continue
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                unavailable += 1
        projects.sort(key=lambda row: (row["updated_at"], row["id"]), reverse=True)
        return {"projects": projects, "unavailable_count": unavailable}

    def manage_project(self, project_id, data):
        with self.guard:
            record = self.project(project_id)
            folder = self.projects / project_id
            prior = library_metadata(folder)
            current = apply_management(prior, data, record["job"])
            if prior != current:
                save_json(folder / "library.json", current)
                return self.project(project_id)
            return record

    def job_state(self, project_id):
        with self.guard:
            if project_id in self.jobs:
                return dict(self.jobs[project_id])
            record = local_file(self.projects / project_id, "job.json")
            if not record:
                return None
            state = read_json(record)
            if state["status"] in {"queued", "running"}:
                state.update(status="failed",message="本机制作服务已重启，可重新提交以续跑。")
                draft = self.candidate(project_id,state)
                if draft:
                    state.update(review=draft[1],candidate_url=f"/projects/{project_id}/candidate.mp4")
            return state

    def job_status(self, project_id, status, message, **extra):
        with self.guard:
            prior=self.jobs.get(project_id,{})
            state = dict(status=status, message=message, director_enabled=prior.get('director_enabled',False),
                         started_ns=prior.get('started_ns',time.time_ns()), **extra)
            save_json(self.projects/project_id/"job.json", state)
            self.jobs[project_id] = state

    def enqueue(self, project_id, director_enabled=False):
        try:
            folder = self.project_folder(project_id)
        except FileNotFoundError:
            raise ValueError("未找到首镜预览，请先生成预览。") from None
        assets = local_file(folder, "preview_assets.json")
        if not assets or not local_file(folder, "manifest.json"):
            raise ValueError("未找到首镜预览，请先生成预览。")
        if not read_json(assets).get("ready"):
            raise ValueError("首镜还缺素材，请补齐后重新预览。")
        with self.guard:
            if library_metadata(folder).get("location", "active") != "active":
                raise ProjectConflict("请先将项目恢复到项目列表，再开始制作。")
            if project_id in self.editing_projects:
                raise ProjectConflict("该项目正在导出剪映草稿，请在下载结束后重试。")
            state = self.jobs.get(project_id)
            if state and state.get("status") in {"queued","running"}:
                if state.get("director_enabled",False)!=director_enabled:
                    raise ValueError("该项目正在制作，完成后可更改导演选项。")
                return
            if not state and (record := local_file(folder, "job.json")):
                state=read_json(record)
            if (state and state.get("status")=="completed" and state.get("director_enabled",False)==director_enabled
                    and self.movie(project_id) and self.pace_current(folder)):
                return
            queued = {"status":"queued", "message":"已排队，等待本机开始制作。",
                      "director_enabled":director_enabled,"started_ns":time.time_ns()}
            save_json(folder/"job.json", queued)
            self.jobs[project_id] = queued
            try:
                self.worker.submit(self.produce, project_id, director_enabled)
            except RuntimeError:
                self.job_status(project_id, "failed", "制作未能入队，请重试。")
                raise

    @staticmethod
    def pace_current(folder):
        """Historical films remain downloadable, but an old red film cannot satisfy a new render."""
        if read_json(folder/"manifest.json").get("account_preset")!="torqlyncars":
            return True
        from run import NARRATION_RATE, RED_PACE_POLICY
        record=local_file(folder/"production"/"work", "production.json")
        try:
            data=read_json(record) if record else {}
            return (data.get("completed") is True and data.get("pace_policy")==RED_PACE_POLICY
                    and data.get("narration_rate")==NARRATION_RATE and data.get("timing_rate")==NARRATION_RATE)
        except (OSError, ValueError, AttributeError):
            return False

    def candidate(self, project_id, state):
        """Expose only a candidate produced by this job, inside this project's production directory."""
        if not state or not state.get("director_enabled") or not state.get("started_ns"):
            return None
        task=self.projects/project_id/"production"
        if task.resolve()!=task:
            return None
        record=task/"work/director/candidate.json"
        try:
            if record.resolve()!=record or record.stat().st_mtime_ns<state["started_ns"]:
                return None
            outcome=read_json(record)
            relative=Path(outcome["movie"])
            if relative.is_absolute() or ".." in relative.parts:
                return None
            path=(task/relative).resolve()
            if (not path.is_relative_to(task) or path!=task/relative or not path.name.endswith("_待审.mp4")
                    or not path.is_file() or outcome["verdict"] not in {"pending","revise","error"}):
                return None
            return path, {k:outcome[k] for k in ("verdict","summary","issues")}
        except (OSError,KeyError,TypeError,ValueError,RuntimeError):
            return None

    def movie(self, project_id):
        task = self.projects/project_id/"production"
        try:
            raw=Path(jianying_native.read_small(task/"final_video.txt").strip())
            movie=raw if raw.is_absolute() else task/raw
            if movie.is_relative_to(task) and movie.suffix.lower()==".mp4" and jianying_native.regular(movie):
                return movie
        except (OSError,ValueError,RuntimeError):
            pass
        return None

    def produce(self, project_id, director_enabled=False):
        folder = self.projects/project_id
        self.job_status(project_id,"running","正在准备分镜、口播和画面素材。")
        last = ""
        try:
            with (folder/"制作日志.txt").open("a",encoding="utf-8") as log:
                snapshot = read_json(folder / "manifest.json")
                log.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] {BUILD_LABEL} · 账号预设 {snapshot.get('account_preset') or '自定义'}\n")
                log.flush()
                env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
                cmd=[sys.executable,"-u",str(ROOT/"workbench_production.py"),str(folder)]
                if director_enabled:
                    cmd.append('--director')
                with subprocess.Popen(cmd,
                                      cwd=ROOT, env=env, text=True, encoding="utf-8", errors="replace",
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
                    for line in process.stdout:
                        log.write(line); log.flush()
                        if line.strip():
                            last = line.strip()
                        stage = re.match(r"([1-5])/5\s+(.+)", last)
                        if stage:
                            self.job_status(project_id,"running",stage[2],progress=int(stage[1])*20)
                        elif last.startswith(("导演正在","正在按 IP","正在用即梦双图")):
                            self.job_status(project_id,"running",last)
                if process.returncode or not self.movie(project_id):
                    raise RuntimeError(last[:700] or "制作未完成，请检查项目中的制作日志。")
                if not self.pace_current(folder):
                    raise RuntimeError("本次导出的红帽口播或逐词时码未确认采用 1.20 倍速，请检查制作日志后重试。")
            summary="导演抽帧审片通过，成片已导出。" if director_enabled else "成片已导出。"
            self.job_status(project_id,"completed",summary,progress=100,output_url=f"/projects/{project_id}/movie.mp4")
        except Exception as exc:
            draft=self.candidate(project_id,self.job_state(project_id))
            if draft:
                status="needs_review" if draft[1]["verdict"]=="revise" else "failed"
                self.job_status(project_id,status,draft[1]["summary"],review=draft[1],
                                candidate_url=f"/projects/{project_id}/candidate.mp4")
            else:
                self.job_status(project_id,"failed",str(exc))


class Handler(BaseHTTPRequestHandler):
    server_version = "Workbench/1"

    def json(self, status, data):
        buf = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(buf)))
        self.end_headers()
        self.wfile.write(buf)

    def file(self, path, mime, filename=None):
        if not path.is_file():
            self.json(404,{"error":"文件不存在，请重新生成。"})
            return
        with path.open("rb") as stream:
            size=os.fstat(stream.fileno()).st_size
            first,last=0,size-1
            byte_range=self.headers.get("Range") if mime=="video/mp4" else None
            if byte_range:
                match=re.fullmatch(r"bytes=(\d{0,19})-(\d{0,19})",byte_range)
                if not match or not any(match.groups()):
                    first=size
                elif match[1]:
                    first=int(match[1])
                    last=min(last,int(match[2])) if match[2] else last
                else:
                    first=max(0,size-int(match[2]))
                if first>last:
                    self.send_response(416)
                    self.send_header("Content-Range",f"bytes */{size}")
                    self.send_header("Content-Length","0")
                    self.end_headers()
                    return
            self.send_response(206 if byte_range else 200)
            self.send_header("Content-Type",mime)
            self.send_header("Content-Length",str(last-first+1))
            if mime=="video/mp4":
                self.send_header("Accept-Ranges","bytes")
            if byte_range:
                self.send_header("Content-Range",f"bytes {first}-{last}/{size}")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Cache-Control","no-cache")
            if filename:
                self.send_header("Content-Disposition","attachment; filename*=UTF-8''"+quote(filename, safe=""))
            self.end_headers()
            if not byte_range:
                shutil.copyfileobj(stream,self.wfile)
                return
            stream.seek(first)
            remaining=last-first+1
            while remaining:
                chunk=stream.read(min(remaining,256*1024))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining-=len(chunk)

    def local_request(self):
        allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        host = self.headers.get("Host","").lower()
        if host not in allowed:
            return False
        origin = self.headers.get("Origin")
        return not origin or origin == "http://"+host

    def do_GET(self):
        if not self.local_request():
            return self.json(403, {"error":"请使用本机工作台地址。"})
        url = urlsplit(self.path).path
        if url.startswith(("/api/blue-assets", "/blue-assets", "/api/account-presets/revlmp/")):
            return self.json(404, {"error":"未找到此操作。"})
        acct=ACCOUNT
        route=f"/api/account-presets/{acct}/style-library"
        color="red"
        jobs=self.server.red_assets
        if url == "/style_library.js":
            return self.file(WEB/"style_library.js", "text/javascript; charset=utf-8")
        if url == route:
            try:
                return self.json(200,style_library.view(self.server.projects,acct))
            except (OSError,ValueError,KeyError,TypeError):
                return self.json(422,{"error":"参考素材库无法读取，请检查安装文件。"})
        if url.startswith(route+"/preview/"):
            try:
                image=style_library.image_for(self.server.projects,url.rsplit("/",1)[1],acct)
                if image:
                    mime={".png":"image/png",".jpg":"image/jpeg",".jpeg":"image/jpeg",".webp":"image/webp"}.get(image.suffix.lower())
                    if mime:return self.file(image,mime)
                return self.json(404,{"error":"未找到参考图。"})
            except (OSError,ValueError,KeyError,TypeError):
                return self.json(422,{"error":"参考图无法读取。"})
        if url in STATIC:
            name,mime = STATIC[url]
            return self.file(WEB/name,mime)
        if url == "/api/config":
            fonts=[{"id":"series","label":"系列默认（B/C 自动）","only":"title"}]
            fonts.extend({"id":k,"label":v[0]} for k,v in FONTS.items())
            return self.json(200, dict(app=APP_ID, fonts=fonts, defaults=DEFAULTS, team=TEAM_BUILD, build=BUILD_LABEL))
        if url == "/api/projects":
            return self.json(200, self.server.list_projects())
        if url == f"/api/{color}-assets":
            return self.json(200, {"items": jobs.recent()})
        generated = re.fullmatch(rf"/(api/{color}-assets/({PROJECT_ID})|{color}-assets/({PROJECT_ID})/(asset\.png|preview\.png|reference\.webp))",url)
        if generated:
            key = generated[2] or generated[3]
            try:
                item = jobs.state(key)
            except (OSError, ValueError):
                return self.json(404, {"error": "未找到这张素材。"})
            if generated[2]: return self.json(200,item)
            if item["status"]!="done": return self.json(409,{"error":"这张素材尚未生成。"})
            folder=jobs.folder(key)
            if generated[4]=="reference.webp":
                ref=item.get("reference",{})
                try:
                    row=next(r for r in style_library.snapshot_entries(folder) if r["id"]==ref.get("reference_id") and r["sha256"]==ref.get("reference_sha256"))
                    return self.file(row["path"],"image/webp")
                except (OSError,ValueError,KeyError,StopIteration):
                    return self.json(404,{"error":"本次使用的参考图无法读取。"})
            if generated[4]=="preview.png":return self.file(folder/"asset.png","image/png")
            return self.file(jobs.folder(key)/"asset.png","image/png",("红帽_" if color=="red" else "蓝帽_")+item["category"]+"_"+key[:8]+".png")
        if url == "/api/account-presets":
            return self.json(200, {"presets": list_presets(self.server.projects)})
        detail = re.fullmatch(rf"/api/projects/({PROJECT_ID})", url)
        if detail:
            try:
                return self.json(200, {"project": self.server.project(detail[1])})
            except FileNotFoundError as exc:
                return self.json(404, {"error": str(exc)})
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                return self.json(422, {"error": "这个项目的本机记录无法读取。"})
        job = re.fullmatch(rf"/api/jobs/({PROJECT_ID})",url)
        if job:
            state = self.server.job_state(job[1])
            if state:
                state=self.server.editing_state(job[1],state)
                project = self.server.projects/job[1]/'production'
                reports = sorted(project.glob('**/work/presenter_provider.json'),key=lambda p:p.stat().st_mtime)
                if reports and reports[-1].resolve().is_relative_to(project.resolve()):
                    record=read_json(reports[-1])
                    state['presenter_receipt']={'mode':record['mode'],'state':record['state'],
                        'stages':[{k:v for k,v in row.items() if k not in ('error',)} for row in record['stages']]}
            return self.json(200,state) if state else self.json(404,{"error":"未找到这次制作任务。"})
        editing = re.fullmatch(rf"/projects/({PROJECT_ID})/jianying\.zip", url)
        if editing:
            return self.editing_draft(editing[1])
        native=re.fullmatch(rf"/projects/({PROJECT_ID})/jianying/([1-9][0-9]{{0,18}})/draft\.jypack", url)
        if native:
            return self.editing_draft(native[1],native_run=int(native[2]))
        portable = re.fullmatch(rf"/projects/({PROJECT_ID})/jianying-portable/([1-9][0-9]{{0,18}})/draft\.jypack", url)
        if portable:
            return self.editing_draft(portable[1], native_run=int(portable[2]), portable=True)
        asset = re.fullmatch(rf"/projects/({PROJECT_ID})/(preview\.png|download\.png|movie\.mp4|candidate\.mp4)",url)
        if asset:
            project, target = asset.groups()
            if target in {"movie.mp4","candidate.mp4"}:
                state=self.server.job_state(project) or {}
                if target=="movie.mp4" and state.get("status")=="completed":
                    movie=self.server.movie(project)
                    if movie:
                        return self.file(movie,"video/mp4",movie.name)
                if target=="candidate.mp4" and state.get("status") in {"failed","needs_review"}:
                    draft=self.server.candidate(project,state)
                    if draft:
                        return self.file(draft[0],"video/mp4")
            else:
                directory = self.server.projects/project
                name = None
                if target=="download.png" and (directory/"manifest.json").is_file():
                    name=Path(read_json(directory/"manifest.json")["brief"]).stem+"_首镜.png"
                return self.file(directory/"preview.png","image/png",name)
        self.json(404, {"error":"未找到此资源。"})

    def editing_draft(self, project_id, native_run=None, *, portable=False):
        from jianying_export import export_project
        try:
            project = self.server.project_folder(project_id)
        except FileNotFoundError:
            return self.json(404, {"error": "没有这个工作台项目。"})
        if not self.server.export_slot.acquire(blocking=False):
            return self.json(429, {"error": "另一个剪映草稿正在打包，稍后再试。"})
        try:
            with self.server.guard:
                state = self.server.job_state(project_id) or {}
                status = state.get("status")
                if not ((status == "completed" and self.server.movie(project_id)) or
                        (status in ("needs_review", "failed") and self.server.candidate(project_id, state))):
                    return self.json(409, {"error": "请在成片或待审片生成后导出剪映工程。"})
                if project_id in self.server.editing_projects:
                    return self.json(409, {"error": "正在导出这个项目。"})
                self.server.editing_projects.add(project_id)
            if native_run is not None and (status != "completed" or state.get("started_ns") != native_run):
                return self.json(409, {"error":"此下载不属于当前已完成的制作，请刷新项目获取本轮草稿。"})
            if native_run is not None and not portable:
                result=jianying_native.verified(project,state)
                if not result:
                    return self.json(409,{"error":"这次制作没有已核验的原生包。请刷新项目并下载可编辑 ZIP。"})
                archive, expected=result
                with archive.open("rb") as stream:
                    # Verify the exact descriptor served. Do not reopen through a mutable path.
                    if (not jianying_native.controlled(archive) or not jianying_native.file_signature(stream)
                            or jianying_native.stream_sha(stream)!=expected):
                        return self.json(409,{"error":"原生包自登记后发生了变化，请刷新项目。"})
                    stream.seek(0)
                    name=safe_name(library_metadata(project).get("name") or project.name)+"_剪映原生草稿.jypack"
                    self.send_response(200)
                    self.send_header("Content-Type",jianying_native.MIME)
                    self.send_header("Cache-Control","no-store")
                    self.send_header("X-Content-Type-Options","nosniff")
                    self.send_header("Content-Disposition","attachment; filename*=UTF-8''"+quote(name,safe=""))
                    self.send_header("Content-Length",str(os.fstat(stream.fileno()).st_size))
                    self.end_headers()
                    shutil.copyfileobj(stream,self.wfile)
                return
            with tempfile.TemporaryDirectory(prefix=".jianying-", dir=self.server.projects) as tmp:
                output = Path(tmp) / "draft.zip"
                export_project(project, output)
                name = library_metadata(project).get("name") or project.name
                if portable:
                    from blue14_portable import export_backup
                    draft = export_backup(output, Path(tmp) / "draft.jypack",
                                          (project/"preview.png") if (project/"preview.png").is_file() else None)
                    self.file(draft, jianying_native.MIME, safe_name(name) + "_剪映可编辑草稿.jypack")
                else:
                    self.file(output, "application/zip", safe_name(name) + "_剪映草稿.zip")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except (ValueError, OSError, KeyError, RuntimeError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
            return self.json(422, {"error": str(exc)})
        finally:
            with self.server.guard:
                self.server.editing_projects.discard(project_id)
            self.server.export_slot.release()

    def body(self, maximum):
        if self.headers.get("Transfer-Encoding"):
            raise ValueError("请用工作台网页重新提交文件。")
        length = int(self.headers.get("Content-Length","0"))
        if not 0 < length <= maximum:
            raise ValueError(f"上传总大小须在 {maximum//MIB or 1} MB 以内。")
        data = self.rfile.read(length)
        if len(data) != length:
            raise ValueError("文件未完整上传，请重试。")
        return data

    def do_POST(self):
        if not self.local_request():
            return self.json(403, {"error":"请从本机工作台提交。"})
        try:
            url = urlsplit(self.path).path
            if url.startswith(("/api/blue-assets", "/blue-assets", "/api/account-presets/revlmp/")):
                return self.json(404, {"error":"未找到此操作。"})
            acct=ACCOUNT
            route=f"/api/account-presets/{acct}/style-library"
            if url == "/api/red-assets":
                jobs=self.server.red_assets
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("素材请求格式须为 JSON。")
                return self.json(202,jobs.submit(json.loads(self.body(8192))))
            if url == route:
                if self.headers.get_content_type()!="multipart/form-data":
                    raise ValueError("请通过参考素材库选择文件。")
                if not self.server.style_upload_slot.acquire(blocking=False):
                    return self.json(429,{"error":"另一批素材正在入库，请稍后重试。"})
                try:
                    result=style_library.add_upload(self.server.projects,self.headers["Content-Type"],
                                                    self.body(style_library.MAX_BATCH),acct)
                    return self.json(201,result)
                finally:
                    self.server.style_upload_slot.release()
            if url == route+"/category":
                if self.headers.get_content_type()!="application/json":
                    raise ValueError("请提交素材编号和分类。")
                data=json.loads(self.body(2048))
                if not isinstance(data,dict):raise ValueError("无效的分类信息。")
                style_library.reclassify(self.server.projects,data.get("id"),data.get("category_id"),acct)
                return self.json(200,{"ok":True})
            manage = re.fullmatch(rf"/api/projects/({PROJECT_ID})/manage", url)
            if manage:
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("请求格式应为 JSON。")
                try:
                    record = self.server.manage_project(manage[1], json.loads(self.body(4096)))
                except FileNotFoundError as exc:
                    return self.json(404, {"error": str(exc)})
                return self.json(200, {"project": record})
            if url=="/api/jobs":
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("请求格式应为 JSON。")
                data = json.loads(self.body(4096))
                pid = data.get("id","") if isinstance(data,dict) else ""
                if not isinstance(pid,str) or not re.fullmatch(PROJECT_ID,pid):
                    raise ValueError("请选择已生成的首镜。")
                director_enabled=data.get("director_enabled",False)
                if not isinstance(director_enabled,bool):
                    raise ValueError("导演选项需要勾选或关闭。")
                self.server.enqueue(pid,director_enabled)
                return self.json(202,{"job_id":pid})
            if url!="/api/preview":
                return self.json(404,{"error":"未找到此操作。"})
            if self.headers.get_content_type() != "multipart/form-data":
                raise ValueError("请选择资料文件后提交。")
            if not self.server.preview_slots.acquire(blocking=False):
                return self.json(429,{"error":"两份首镜正在生成，请稍后重试。"})
            try:
                project_id = uuid.uuid4().hex
                project = self.server.projects/project_id
                project.mkdir()
                try:
                    m = unpack_upload(self.headers["Content-Type"], self.body(MAX_UPLOAD), project)
                    style_library.snapshot_project(project,m)
                    name = m.pop("display_name", None)
                    result = make_preview(project,m)
                    business_name = result["project_name"]
                    attachments = attachments_for(project, m, TYPES)
                    counts = {}
                    for attachment in attachments:
                        role = attachment["role"]
                        counts[role] = counts.get(role, 0) + 1
                    save_json(project / "library.json", {"business_name": business_name, "name": name or business_name})
                    # Publish the manifest last, after all files for this project are complete.
                    save_json(project/"manifest.json",m)
                    if result.get("ready"):
                        commit_default_ip(project, m)
                    result.update(name=name or business_name, business_name=business_name,
                                  attachment_counts=counts, attachment_count=len(attachments))
                except Exception:
                    shutil.rmtree(project)
                    raise
            finally:
                self.server.preview_slots.release()
            base = f"/projects/{project_id}/"
            self.json(201,dict(result,id=project_id,preview_url=base+"preview.png",download_url=base+"download.png"))
        except ProjectConflict as exc:
            self.json(409, {"error": str(exc)})
        except (ValueError, OSError, KeyError, zipfile.BadZipFile, SyntaxError, RuntimeError) as exc:
            self.json(400,{"error":str(exc)})
        except Exception as exc:
            self.log_error("preview failed: %r",exc)
            self.json(500,{"error":"生成失败，请查看启动工作台的窗口。"})


def main():
    parser = argparse.ArgumentParser(description="本机汽车视频制作工作台")
    parser.add_argument("--port",type=int,default=DEFAULT_PORT)
    base = Path(os.environ.get("PIPELINE_WORKSPACE") or Path.home()/"Documents"/"RedHatWorkbench")
    parser.add_argument("--projects",type=Path,default=base)
    parser.add_argument("--open",action="store_true",help="启动后用默认浏览器打开")
    args = parser.parse_args()
    address = f"http://127.0.0.1:{args.port}"
    try:
        server = Workbench(("127.0.0.1",args.port),args.projects.expanduser())
    except OSError:
        try:
            with urlopen(address+"/api/config",timeout=2) as response:
                existing = json.load(response).get("app")==APP_ID
        except (OSError, URLError, ValueError):
            existing = False
        if not existing:
            raise
        if args.open:
            webbrowser.open(address)
        print("工作台已在运行",address)
        return
    print(f"工作台 {address}\n项目保存在 {server.projects}",flush=True)
    if args.open:
        threading.Timer(.3,webbrowser.open,args=(address,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        server.worker.shutdown(wait=True)

if __name__ == "__main__":
    main()
