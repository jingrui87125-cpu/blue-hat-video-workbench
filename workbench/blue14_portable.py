"""Convert a workbench Jianying ZIP export to a portable Jianying desktop backup.

Use the same draft root marker as the blue-cap episode 14 project restored in
Jianying Pro 11.9.1. Inputs remain untouched. A new output is installed atomically.
"""

import argparse
from collections import Counter
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import struct
import tempfile
import zipfile


DRAFT_ROOT = "##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##"
EXPORT_ROOT = "__WORKBENCH_DRAFT_ROOT__"
BUFFER = 1024 * 1024
DRAFT_FILES = ("draft_content.json", "draft_meta_info.json", "draft_virtual_store.json")


def checked_path(name):
    parts = name.split("/")
    if (not name or name.startswith("/") or "\\" in name or ":" in name
            or any(p in ("", ".", "..") or p.rstrip(" .") != p for p in parts)):
        raise ValueError(f"非法素材路径 {name!r}")
    return name


def read_json(archive, name):
    if archive.getinfo(name).file_size > 128 * BUFFER:
        raise ValueError("草稿元数据过大")
    return json.loads(archive.read(name).decode("utf-8-sig"))


def write_json(archive, name, data):
    archive.writestr(name, json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode(),
                     compress_type=zipfile.ZIP_DEFLATED)


def portable_path(raw):
    prefix = EXPORT_ROOT + "/Resources/"
    if not raw.startswith(prefix):
        raise ValueError("请使用工作台导出的原始 ZIP，其中需要保留素材相对路径")
    checked_path(raw[len(EXPORT_ROOT) + 1:])
    return DRAFT_ROOT + raw[len(EXPORT_ROOT):]


def reconcile(content, meta, virtual):
    """The bin and timeline must refer to the same local material IDs."""
    if content["id"] != meta["draft_id"] or content["duration"] != meta["tm_duration"]:
        raise ValueError("时间线和媒体库属于不同草稿")
    timeline = {}
    for kind in ("videos", "audios"):
        for row in content["materials"][kind]:
            ident = row["local_material_id"]
            row["path"] = portable_path(row["path"])
            if ident in timeline and timeline[ident] != row["path"]:
                raise ValueError("素材编号同时指向多个文件")
            timeline[ident] = row["path"]
    media_bin = {}
    for bucket in meta["draft_materials"]:
        for row in bucket.get("value", []):
            row["file_Path"] = portable_path(row["file_Path"])
            media_bin[row["id"]] = row["file_Path"]
    virtual_ids = {row["child_id"] for group in virtual["draft_virtual_store"]
                   for row in group.get("value", []) if "child_id" in row}
    if not timeline or timeline != media_bin or set(timeline) != virtual_ids:
        raise ValueError("素材库与时间线不一致")
    meta["draft_fold_path"] = "."
    meta["draft_root_path"] = ""
    for row in content["materials"].get("texts", []):
        # The exporter writes a path and a second copy inside its serialised styles.
        for field in ("font_path", "content"):
            if isinstance(row.get(field), str):
                row[field] = row[field].replace(EXPORT_ROOT + "/Fonts/", DRAFT_ROOT + "/Fonts/")
    return {path[len(DRAFT_ROOT) + 1:] for path in timeline.values()}


def copy_member(source, member, output, name, expected):
    """Stream even long videos and verify them against the workbench export manifest."""
    digest = hashlib.sha256()
    with source.open(member) as reader, output.open(name, "w") as writer:
        while chunk := reader.read(BUFFER):
            digest.update(chunk)
            writer.write(chunk)
    if digest.hexdigest() != expected:
        raise ValueError(f"素材校验未通过 {name}")


def write_cover(output, cover_path):
    from PIL import Image
    if cover_path:
        with Image.open(cover_path) as source:
            image = source.convert("RGB")
            image.thumbnail((1080, 1920))
    else:
        image = Image.new("RGB", (108, 192), (32, 54, 79))
    with io.BytesIO() as buffer:
        image.save(buffer, format="JPEG")
        output.writestr("draft_cover.jpg", buffer.getvalue())


def native_headers(path):
    """The 11.9 backup layout uses JY signatures in classic local and central records."""
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        first_central = archive.start_dir
        if bad := archive.testzip():
            raise ValueError("压缩文件校验失败 " + bad)
    with path.open("r+b") as handle:
        def change(offset, signature):
            handle.seek(offset)
            if handle.read(4) != b"PK" + signature:
                raise ValueError("归档目录格式异常")
            handle.seek(offset)
            handle.write(b"JY")
        for entry in entries:
            change(entry.header_offset, b"\x03\x04")
        cursor = first_central
        for _ in entries:
            change(cursor, b"\x01\x02")
            handle.seek(cursor + 28)
            name_len, extra_len, comment_len = struct.unpack("<HHH", handle.read(6))
            cursor += 46 + name_len + extra_len + comment_len
        change(cursor, b"\x05\x06")


def export_backup(input_zip, destination, cover=None):
    input_zip = Path(input_zip).resolve(strict=True)
    destination = Path(destination)
    if destination.suffix.lower() != ".jypack" or destination.resolve() == input_zip:
        raise ValueError("请指定独立的 .jypack 输出文件")
    with zipfile.ZipFile(input_zip) as source:
        duplicates = Counter(item.filename.casefold() for item in source.infolist())
        if any(n > 1 for n in duplicates.values()):
            raise ValueError("输入包含重复的归档路径")
        manifest = read_json(source, "workbench-package.json")
        if manifest["schema"] != 1:
            raise ValueError("未识别的工作台 ZIP 版本")
        folder = checked_path(manifest["folder"]) + "/"
        records = {checked_path(row["path"]): row for row in manifest["files"]}
        def checked_json(name):
            raw = source.getinfo(folder + name)
            if raw.file_size != records[name]["size"] or raw.file_size > 128 * BUFFER:
                raise ValueError("草稿大小异常")
            data = source.read(raw)
            if hashlib.sha256(data).hexdigest() != records[name]["sha256"]:
                raise ValueError("草稿与导出清单不符")
            return json.loads(data.decode("utf-8-sig"))
        content, meta, virtual = (checked_json(name) for name in DRAFT_FILES)
        media = reconcile(content, meta, virtual)
        if content["id"] != manifest["draft_id"]:
            raise ValueError("草稿编号与导出清单不符")
        keep = sorted(media | {name for name in records if name.startswith(("Fonts/", "licenses/"))})
        destination.parent.mkdir(exist_ok=True, parents=True)
        descriptors, name = tempfile.mkstemp(dir=destination.parent, suffix=".partial")
        os.close(descriptors)
        tmp = Path(name)
        try:
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED,
                                 compresslevel=1, allowZip64=False) as output:
                for key, data in zip(DRAFT_FILES, (content, meta, virtual)):
                    write_json(output, key, data)
                write_cover(output, cover)
                for key in keep:
                    record = records[key]
                    member = source.getinfo(folder + key)
                    if member.file_size != record["size"]:
                        raise ValueError("素材长度与导出清单不符")
                    digest = record["sha256"]
                    copy_member(source, member, output, key, digest)
                    if key in media:
                        # All workbench exports assign unique numeric prefixes to media names.
                        asset = PurePosixPath(key)
                        mirror = f"ImportedMaterials/Used/{asset.stem}_{int(digest[:16], 16)}{asset.suffix}"
                        copy_member(source, member, output, mirror, digest)
            native_headers(tmp)
            os.replace(tmp, destination)
        finally:
            tmp.unlink(missing_ok=True)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="将工作台的剪映 ZIP 转成含素材的 .jypack")
    parser.add_argument("workbench_zip", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cover", type=Path, help="可选 JPG/PNG 封面")
    args = parser.parse_args()
    try:
        print(export_backup(args.workbench_zip, args.output, args.cover))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, zipfile.LargeZipFile) as error:
        parser.exit(1, str(error) + "\n")
