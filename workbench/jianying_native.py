"""Register an actual, manually checked Jianying desktop backup for one completed workbench run."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
from functools import lru_cache

FORMAT = "jianying-desktop-backup-v1"
MIME = "application/vnd.bytedance.jypack"
NATIVE_HEADER = b"JY\x03\x04"


def controlled(path):
    return path.resolve(strict=True) == path


def regular(path):
    return controlled(path) and stat.S_ISREG(path.stat().st_mode)


def read_small(path, limit=32768):
    if not regular(path) or path.stat().st_size > limit:
        raise ValueError("项目记录不是有效的本地文件。")
    return path.read_text(encoding="utf-8-sig")


def stamp(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def file_stamp(path):
    # On Windows a renamed file's path.stat() and fstat() can disagree on ctime.
    # Use descriptor metadata for both the cache key and the before/after check.
    with path.open("rb") as f:
        return stamp(os.fstat(f.fileno()))


def stream_sha(f):
    f.seek(0)
    return hashlib.file_digest(f, "sha256").hexdigest()


@lru_cache(maxsize=40)
def content_sha(path, stat_key):
    with path.open("rb") as f:
        if stamp(os.fstat(f.fileno())) != stat_key:
            raise ValueError("正在更新文件，请稍后重试。")
        result = stream_sha(f)
        if stamp(os.fstat(f.fileno())) != stat_key:
            raise ValueError("文件在读取时发生变化。")
        return result


def scope(project, state):
    if not re.fullmatch(r"[a-f0-9]{32}", project.name) or not controlled(project):
        raise ValueError("需要工作台内的原项目目录。")
    started = (state or {}).get("started_ns")
    if (not isinstance(state, dict) or state.get("status") != "completed"
            or type(started) is not int or not 0 < started < 2**63):
        raise ValueError("请先完成本轮制作，再从这轮成片登记原生包。")
    task = project/"production"
    raw = Path(read_small(task/"final_video.txt").strip())
    movie = raw if raw.is_absolute() else task/raw
    if not movie.is_relative_to(task) or movie.suffix.lower() != ".mp4" or not regular(movie):
        raise ValueError("当前成片缺失或位于项目之外。")
    return started, movie, task/"jianying-native"/str(started)


def file_signature(f):
    f.seek(0)
    return os.fstat(f.fileno()).st_size > 30 and f.read(4) == NATIVE_HEADER


def register(project, source, *, confirmed=False):
    if not confirmed:
        raise ValueError("请在剪映中用本轮草稿备份并包含素材，重新打开确认后再登记。")
    project = Path(project).absolute()
    # An operator can select an actual backup on a mapped team drive. Resolve the
    # selected input once. Output and HTTP serving stay inside the project.
    source = Path(source).resolve(strict=True)
    state = json.loads(read_small(project/"job.json"))
    started, movie, target = scope(project, state)
    if not (source.suffix.lower() == ".jypack" and regular(source)):
        raise ValueError("请选择剪映实际导出的 .jypack。")
    with source.open("rb") as f:
        if not file_signature(f):
            raise ValueError("所选文件没有剪映原生归档标识，不能用 ZIP 更名替代。")
    for d in (target.parent,target):
        if d.is_symlink() or d.resolve() != d:
            raise ValueError("原生包目录不能指向其他位置。")
        d.mkdir(exist_ok=True)
    archive = target/"draft.jypack"
    receipt = target/"receipt.json"
    for dest in (archive, receipt):
        if dest.is_symlink() or dest.resolve() != dest:
            raise ValueError("原生交付路径不能指向其他位置。")
    with tempfile.TemporaryDirectory(dir=target) as temp:
        temp = Path(temp)
        copied = temp/"draft.jypack"
        shutil.copyfile(source, copied)
        with copied.open("rb") as f:
            if not file_signature(f):
                raise ValueError("复制过程中原文件发生变化。")
            archive_sha = stream_sha(f)
        data = dict(format=FORMAT, project=project.name, started_ns=started, verified_with_media=True,
                    movie=movie.relative_to(project).as_posix(), movie_sha256=content_sha(movie,file_stamp(movie)),
                    archive_bytes=copied.stat().st_size, archive_sha256=archive_sha)
        out=temp/"receipt.json"
        out.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
        if scope(project,json.loads(read_small(project/"job.json"))) != (started,movie,target):
            raise ValueError("项目已经进入新一轮制作，没有登记此次原生包。")
        os.replace(copied,archive)
        os.replace(out,receipt)
    return archive


def verified(project,state):
    """Never accept receipt-controlled file paths. Look up only this run's fixed filenames."""
    try:
        started=(state or {}).get("started_ns")
        if (state or {}).get("status") != "completed" or type(started) is not int:
            return None
        # Most projects do not have a hand-published native backup.
        if not (project/"production"/"jianying-native"/str(started)/"receipt.json").is_file():
            return None
        started,movie,target=scope(project,state)
        receipt=target/"receipt.json";archive=target/"draft.jypack"
        data=json.loads(read_small(receipt))
        if not (regular(archive) and archive.stat().st_nlink == 1 and isinstance(data,dict)
                and data.get("format")==FORMAT and data.get("verified_with_media") is True
                and data.get("project")==project.name and data.get("started_ns")==started
                and data.get("movie")==movie.relative_to(project).as_posix()
                and data.get("archive_bytes")==archive.stat().st_size):
            return None
        with archive.open("rb") as f:
            if not file_signature(f):
                return None
        if (content_sha(movie, file_stamp(movie))!=data.get("movie_sha256")
                or content_sha(archive, file_stamp(archive))!=data.get("archive_sha256")):
            return None
        return archive,data["archive_sha256"]
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError):
        return None


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="登记剪映专业版实际生成、含素材且已重新打开核对的原生草稿归档。")
    p.add_argument("project",type=Path,help="本期工作台项目目录")
    p.add_argument("archive",type=Path,help="剪映备份生成的 .jypack")
    p.add_argument("--verified-in-jianying",action="store_true",help="确认已在剪映打开归档核对本轮时间线及素材")
    args=p.parse_args()
    try:
        print(register(args.project,args.archive,confirmed=args.verified_in_jianying))
    except (ValueError,OSError,RuntimeError) as exc:
        p.exit(1,str(exc)+"\n")
