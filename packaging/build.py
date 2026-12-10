"""Build the Windows x64 public installer on Windows using the .NET Framework C# compiler."""
from pathlib import Path
import argparse
import os
import shutil
import subprocess
import tempfile
import zipfile

from provision import LOCK, fetch

PACK = Path(__file__).resolve().parent
ROOT = PACK.parent


def build(destination, cache):
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    if not compiler.is_file():
        raise FileNotFoundError("Windows x64 .NET Framework compiler is required")
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        stage = Path(staging)
        exe = stage / "RedHat-Workbench-Win64-Setup.exe"
        subprocess.run([str(compiler), "/nologo", "/optimize+", "/platform:x64", "/target:exe", "/utf8output", "/codepage:65001",
                        "/reference:System.IO.Compression.dll", "/reference:System.IO.Compression.FileSystem.dll",
                        "/reference:Microsoft.CSharp.dll", "/out:" + str(exe), str(PACK/"Setup.cs")], check=True)
        source_files = sorted((ROOT/"workbench").rglob("*"))
        excluded_dirs = {"__pycache__", ".venv", ".git", ".pytest_cache"}
        blue_assets = (ROOT/"workbench/assets/account_presets/revlmp", ROOT/"workbench/assets/blue_style_refs")
        blue_examples = {"蓝帽离线首帧.csv", "原厂额定功率.webp"}
        with zipfile.ZipFile(exe, "a", compression=zipfile.ZIP_DEFLATED, compresslevel=4) as output:
            for f in source_files:
                if not f.is_file() or set(f.parts)&excluded_dirs or f.name.startswith(".") or f.suffix.lower() in (".pyc",".pyo"):
                    continue
                if any(f.is_relative_to(folder) for folder in blue_assets):
                    continue
                if f.parent == ROOT/"workbench/examples" and f.name in blue_examples:
                    continue
                output.write(f, f.relative_to(ROOT).as_posix())
            for f in [PACK/"launch.py",PACK/"dependencies.json",PACK/"provision.py",ROOT/"LICENSE"]:
                output.write(f, f.relative_to(ROOT).as_posix())
            with zipfile.ZipFile(fetch(LOCK["python"], cache)) as runtime:
                for entry in runtime.infolist():
                    if entry.is_dir():
                        continue
                    data = runtime.read(entry)
                    if entry.filename == "python312._pth":
                        data = b"python312.zip\n.\nsite\n../workbench\n../packaging\nimport site\n"
                    output.writestr("python/"+entry.filename, data)
        with zipfile.ZipFile(exe) as archive:
            if archive.testzip():
                raise ValueError("Installer ZIP integrity check failed")
        os.replace(exe, destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=Path.home()/".cache/redhat-workbench-build")
    args = parser.parse_args()
    build(args.out, args.cache)
