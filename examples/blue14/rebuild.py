"""Rebuild the native episode 14 sound-editing timeline using the original local stems."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "workbench"))
from blue14_portable import DRAFT_FILES, export_backup


def rebuild(picture, sounds, destination, cover=None):
    edit = HERE / "edit"
    records = []
    with tempfile.TemporaryDirectory(prefix="blue14-") as location:
        staging = Path(location) / "draft.zip"
        with zipfile.ZipFile(staging, "w") as archive:
            for name in DRAFT_FILES:
                raw = (edit / name).read_bytes()
                archive.writestr("episode14/" + name, raw)
                records.append(dict(path=name, size=len(raw), sha256=hashlib.sha256(raw).hexdigest()))
            for name, info in json.loads((edit / "media.json").read_text(encoding="utf-8")).items():
                original = picture if info["input"] == "picture" else sounds / info["input"]
                if not original.is_file():
                    raise FileNotFoundError(original)
                if original.stat().st_size != info["bytes"]:
                    raise ValueError(f"素材大小与成片源文件不符 {original.name}")
                # The converter checks the actual bytes against each expected hash.
                archive.write(original, "episode14/" + name)
                records.append(dict(path=name, size=info["bytes"], sha256=info["sha256"]))
            project = json.loads((edit / "draft_content.json").read_text(encoding="utf-8"))
            manifest = dict(schema=1, folder="episode14", draft_id=project["id"], files=records)
            archive.writestr("workbench-package.json", json.dumps(manifest, ensure_ascii=False))
        return export_backup(staging, destination, cover)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="使用第14期的原始画面轨与45个声音片段重建剪映工程")
    parser.add_argument("--picture", required=True, type=Path, help="原始的无声 MP4 画面轨")
    parser.add_argument("--sounds", required=True, type=Path, help="包含 000.wav 至 044.wav 的目录")
    parser.add_argument("--output", required=True, type=Path, help="输出 .jypack 路径")
    parser.add_argument("--cover", type=Path)
    args = parser.parse_args()
    try:
        print(rebuild(args.picture, args.sounds, args.output, args.cover))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, zipfile.LargeZipFile) as err:
        parser.exit(1, str(err) + "\n")
