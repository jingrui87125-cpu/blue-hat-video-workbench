"""Display metadata for existing workbench projects. Media and job IDs stay in place."""
import json
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from import_script import read_script


class ProjectConflict(ValueError):
    pass


def display_name(value):
    if not isinstance(value, str):
        raise ValueError("请填写项目显示名。")
    name = value.strip()
    if not name or len(name) > 120 or re.search(r"[\x00-\x1f\x7f]", name):
        raise ValueError("项目显示名须为 1 至 120 个可打印字符。")
    return name


def local_file(folder, relative):
    """Only regular files below this project, with no junction/symlink hops."""
    if not isinstance(relative, str):
        return None
    path = Path(relative)
    if path.anchor or ".." in path.parts:
        return None
    target = folder / path
    if target.is_file() and target.resolve() == target:
        return target
    return None


def library_metadata(folder):
    path = folder / "library.json"
    if path.resolve() != path:
        raise ValueError("项目管理记录路径无效。")
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("location", "active") not in ("active", "archive", "trash"):
        raise ValueError("项目管理记录损坏。")
    return data


@lru_cache(maxsize=256)
def legacy_word_title(brief, modified_ns):
    # Old previews persisted the opening headline, while the business title is in the brief.
    try:
        return read_script(brief)["title"]
    except (OSError, ValueError, IndexError, AttributeError, KeyError, BadZipFile, ParseError):
        return brief.stem


def attachments_for(folder, manifest, roles):
    attachments = []
    for role in roles:
        paths = manifest.get(role, [])
        for relative in paths if isinstance(paths, list) else [paths]:
            path = local_file(folder, relative)
            if path:
                attachments.append({"role": role, "name": path.name})
    return attachments


def project_record(folder, manifest, preview, meta, job, roles):
    brief = local_file(folder, manifest.get("brief"))
    title = meta.get("business_name") or preview.get("project_name")
    if not title and brief:
        title = legacy_word_title(brief, brief.stat().st_mtime_ns) if brief.suffix.lower() == ".docx" else brief.stem
    title = title or Path(str(manifest.get("brief") or folder.name)).stem
    created = (folder / "manifest.json").stat().st_mtime
    updated = max([created] + [path.stat().st_mtime for name in ("library.json", "job.json", "preview_assets.json")
                              if (path := local_file(folder, name))])
    base = f"/projects/{folder.name}/"
    ready = bool(preview.get("ready"))
    has_image = bool(local_file(folder, "preview.png"))
    return {
        "id": folder.name, "name": meta.get("name") or title, "business_name": title,
        "account_preset": manifest.get("account_preset"),
        "favorite": bool(meta.get("favorite")), "location": meta.get("location", "active"),
        "created_at": datetime.fromtimestamp(created, timezone.utc).isoformat(timespec="milliseconds"),
        "updated_at": datetime.fromtimestamp(updated, timezone.utc).isoformat(timespec="milliseconds"),
        "preview_url": base + "preview.png" if has_image else None,
        "download_url": base + "download.png" if has_image else None,
        "ready": ready, "status": job["status"] if job else ("ready" if ready else "draft"),
        "job": job, "attachments": attachments_for(folder, manifest, roles),
    }


def apply_management(meta, data, job):
    if not isinstance(data, dict):
        raise ValueError("请求格式应为 JSON 对象。")
    action = data.get("action")
    if action not in ("favorite", "unfavorite", "rename", "archive", "unarchive", "trash", "restore"):
        raise ValueError("未知的项目管理操作。")
    location = meta.get("location", "active")
    if job and job["status"] in ("queued", "running") and action in ("archive", "trash"):
        raise ProjectConflict("本机正在制作这个项目，请在任务结束后操作。")
    if location == "trash" and action not in ("restore", "trash"):
        raise ProjectConflict("请先从回收站恢复这个项目。")
    updated = dict(meta)
    if action in ("favorite", "unfavorite"):
        updated["favorite"] = action == "favorite"
    elif action == "rename":
        updated["name"] = display_name(data.get("name"))
    elif action == "archive":
        updated["location"] = "archive"
    elif action == "unarchive":
        updated["location"] = "active"
    elif action == "trash" and location != "trash":
        updated.update(location="trash", trashed_from=location)
    elif action == "restore" and location == "trash":
        updated["location"] = updated.pop("trashed_from", "active")
    return updated
