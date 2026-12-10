"""Import licensed reference cards from a locally installed RevLMP catalogue."""
from argparse import ArgumentParser
from pathlib import Path
import json
import uuid
from urllib.parse import quote

from style_library import add_upload, MAX_FILE, IMAGES


def import_catalog(catalog, projects):
    catalog = Path(catalog).resolve(strict=True)
    source = catalog.parent
    data = json.loads(catalog.read_text(encoding="utf-8-sig"))
    if data.get("account") != "revlmp" or not isinstance(data.get("entries"), list):
        raise ValueError("请选择蓝帽工作台 assets/blue_style_refs/catalog.json。")
    imported = 0
    for item in data["entries"]:
        path = (source / item["path"]).resolve(strict=True)
        if (not path.is_relative_to(source) or path.suffix.lower() not in IMAGES
                or not path.is_file() or path.stat().st_size > MAX_FILE):
            raise ValueError("素材目录、格式或大小无效。")
        boundary = uuid.uuid4().hex
        categories = json.dumps([item["category_id"]])
        label = Path(str(item.get("name") or path.name)).stem + path.suffix.lower()
        header = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="assignments"\r\n\r\n'
            f'{categories}\r\n--{boundary}\r\nContent-Disposition: form-data; name="files"; '
            f"filename*=UTF-8''{quote(label, safe='')}\r\n"
            'Content-Type: application/octet-stream\r\n\r\n'
        )
        body = header.encode("ascii") + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode("ascii")
        result = add_upload(projects, "multipart/form-data; boundary="+boundary, body)
        imported += result.get("added", 0)
    return imported


if __name__ == "__main__":
    parser = ArgumentParser(description="把本地蓝帽参考图按原分类导入本机工作台")
    parser.add_argument("catalog", type=Path, help="旧蓝帽参考库的 catalog.json")
    parser.add_argument("--projects", type=Path, default=Path.home()/"Documents"/"BlueHatWorkbench")
    args = parser.parse_args()
    print("新增参考素材", import_catalog(args.catalog, args.projects), "张")
