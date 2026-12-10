"""Install pinned upstream runtime components into the new Red Hat application directory."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
LOCK = json.loads((HERE / "dependencies.json").read_text("utf8"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download_release(item, destination):
    """Short validated ranges avoid restarting a large download on unstable connections."""
    size = item["size"]
    chunk = 2 * 1024 * 1024
    with destination.open("wb") as target:
        target.truncate(size)
    def receive(start):
        end = min(start + chunk, size) - 1
        for attempt in range(4):
            request = urllib.request.Request(item["url"],
                     headers={"User-Agent": "RedHatWorkbench/1", "Accept-Encoding": "identity", "Range": f"bytes={start}-{end}"})
            try:
                with urllib.request.urlopen(request, timeout=35) as response:
                    if response.status != 206 or response.headers.get("Content-Range") != f"bytes {start}-{end}/{size}":
                        raise OSError("Range unavailable")
                    data = response.read(end-start+2)
                if len(data) != end-start+1:
                    raise OSError("Incomplete release asset range")
                with destination.open("r+b") as target:
                    target.seek(start)
                    target.write(data)
                return
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(1+attempt)
    with ThreadPoolExecutor(max_workers=6) as workers:
        for _ in workers.map(receive, range(0, size, chunk)):
            pass


def download_stream(url, dest):
    request = urllib.request.Request(url, headers={"User-Agent": "RedHatWorkbench/1"})
    with urllib.request.urlopen(request, timeout=60) as response, dest.open("wb") as out:
        shutil.copyfileobj(response, out, length=1024 * 1024)


def fetch(item, cache):
    dest = cache / item["name"]
    if dest.is_file() and digest(dest) == item["sha256"]:
        return dest
    cache.mkdir(parents=True, exist_ok=True)
    print("Downloading " + dest.name, flush=True)
    for attempt in range(3):
        with tempfile.NamedTemporaryFile(dir=cache, suffix=".part", delete=False) as temp:
            part = Path(temp.name)
        try:
            if "size" in item:
                try:
                    download_release(item, part)
                except OSError:
                    download_stream(item["url"], part)
            else:
                download_stream(item["url"], part)
            if digest(part) != item["sha256"]:
                raise ValueError("Unexpected SHA-256 for " + item["name"])
            os.replace(part, dest)
            return dest
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
        finally:
            part.unlink(missing_ok=True)


def filesystem_path(path):
    """Use Unicode extended Win32 paths for installer I/O even with long paths disabled."""
    if os.name != "nt":
        return path
    absolute = os.path.abspath(path)
    if absolute.startswith("\\\\?\\"):
        return Path(absolute)
    if absolute.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + absolute[2:])
    return Path("\\\\?\\" + absolute)


def safe_file(root, name):
    member = PurePosixPath(name)
    if "\\" in name or ":" in name or member.is_absolute() or ".." in member.parts:
        raise ValueError("Invalid archive member")
    target = (root / name).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Invalid archive path")
    return target


def unpack_zip(archive, root, wheel=False):
    root = filesystem_path(root).resolve()
    with zipfile.ZipFile(archive) as z:
        for entry in z.infolist():
            if entry.is_dir():
                continue
            name = entry.filename
            pieces = name.split("/", 2)
            if wheel and len(pieces) >= 3 and pieces[0].endswith(".data"):
                if pieces[1] in ("purelib", "platlib"):
                    name = pieces[2]
                elif pieces[1] == "scripts":
                    continue
            dest = safe_file(root, name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(entry) as source, dest.open("wb") as output:
                shutil.copyfileobj(source, output)


def has_shotcut(path):
    return all((path / exe).is_file() for exe in ("melt.exe", "ffmpeg.exe", "ffprobe.exe"))


def install_shotcut(target, cache):
    candidates = [Path(os.environ[k]) / "Programs/Shotcut" if k == "LOCALAPPDATA" else Path(os.environ[k]) / "Shotcut"
                  for k in ("LOCALAPPDATA", "ProgramFiles") if os.environ.get(k)]
    if os.environ.get("SHOTCUT_HOME"):
        candidates.insert(0, Path(os.environ["SHOTCUT_HOME"]))
    if os.environ.get("REDHAT_FORCE_PORTABLE_SHOTCUT") != "1":
        for candidate in candidates:
            if has_shotcut(candidate):
                return candidate.resolve()
    dest = target / "shotcut-portable"
    disk_dest = filesystem_path(dest)
    unpack_zip(fetch(LOCK["shotcut"], cache), disk_dest)
    renderer = next(f.parent for f in disk_dest.rglob("melt.exe") if has_shotcut(f.parent))
    return dest / renderer.relative_to(disk_dest)


def install(target, cache):
    cache = filesystem_path(cache)
    wheels = LOCK["windows_wheels"]
    with ThreadPoolExecutor(max_workers=5) as executor:
        jobs = [executor.submit(fetch, wheel, cache / "wheels") for wheel in wheels]
        shotcut = executor.submit(install_shotcut, target, cache)
        for result in jobs:
            unpack_zip(result.result(), target / "python/site", wheel=True)
        renderer = shotcut.result()
    (target / "shotcut-path.txt").write_text(str(renderer), encoding="utf8")
    print("Runtime ready", flush=True)


if __name__ == "__main__":
    install(HERE.parent, Path(sys.argv[1]).resolve())
