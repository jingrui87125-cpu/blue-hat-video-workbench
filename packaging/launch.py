"""Start the public workbench on loopback, or configure local provider credentials."""
from pathlib import Path
import getpass
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "workbench"
sys.path.insert(0, str(APP))


def configure():
    from windows_credentials import write_key
    print("红帽视频工作台 · 密钥写入当前 Windows 用户的凭据管理器。按 Enter 跳过一项。")
    for key, name in (("elevenlabs", "ElevenLabs Skyler"), ("toookens", "Toookens"), ("director", "OpenAI 导演")):
        value = getpass.getpass(name + " API key: ")
        if value.strip():
            try:
                write_key(key, value)
            except (ValueError, OSError) as error:
                note = str(error) if isinstance(error, ValueError) else "Windows 凭据管理器未能保存此项。"
                print(name + "：" + note)
            else:
                print(name + " 已保存。")
    input("按 Enter 关闭。")


def start():
    shotcut = Path((ROOT / "shotcut-path.txt").read_text("utf8"))
    env = os.environ
    env.update(SHOTCUT_HOME=str(shotcut), WORKBENCH_TEAM="1",
               PYTHONUTF8="1",
               VIDEO_IMAGE_PROVIDER="toookens", PYTHONDONTWRITEBYTECODE="1")
    for exe in ("ffmpeg","ffprobe","melt"):
        env[exe.upper()] = str(shotcut / (exe + ".exe"))
    env["PATH"] = str(shotcut) + os.pathsep + env["PATH"]
    env.setdefault("PIPELINE_WORKSPACE", str(Path.home() / "Documents/RedHatWorkbench"))
    from workbench import Workbench, APP_ID
    open_browser = "--headless" not in sys.argv
    if "--check" in sys.argv:
        import numpy, PIL.Image, pocketsphinx, red_skyler
        for exe in ("ffmpeg.exe", "ffprobe.exe", "melt.exe"):
            if not (shotcut / exe).is_file():
                raise FileNotFoundError(exe)
        print("Red Hat environment OK", flush=True)
        return
    first = int(os.environ.get("REDHAT_PORT", "8925"))
    for port in range(first, first + 11):
        url = "http://127.0.0.1:" + str(port)
        try:
            server = Workbench(("127.0.0.1", port), Path(env["PIPELINE_WORKSPACE"]))
        except OSError:
            try:
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url+"/api/config", timeout=0.75) as reply:
                    if json.load(reply).get("app") == APP_ID:
                        if open_browser:
                            webbrowser.open(url)
                        return
            except (OSError, ValueError):
                pass
            continue
        try:
            if open_browser:
                threading.Timer(0.3, webbrowser.open, args=(url,)).start()
            print(url, flush=True)
            server.serve_forever()
        finally:
            server.server_close()
            server.worker.shutdown(wait=True)
        return
    raise RuntimeError(f"{first}–{first+10} 端口均不可用。")


if __name__ == "__main__":
    if "--keys" in sys.argv:
        configure()
    else:
        start()
