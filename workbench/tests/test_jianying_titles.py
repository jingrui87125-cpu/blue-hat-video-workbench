import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from jianying_export import TITLE_FONT, TITLE_TRACK, export_project


def picture(root, folder, ident, label, metadata=None, **properties):
    filename = ident+".png"
    Image.new("RGBA",(200,100),"#FFFFFF").save(folder/filename)
    node = ET.SubElement(root,"producer",id=ident,out="19")
    for key,value in {"resource":filename,"shotcut:caption":label,**properties}.items():
        ET.SubElement(node,"property",name=key).text=value
    affine = ET.SubElement(node,"filter",{"in":"0","out":"19"})
    for key,value in {"mlt_service":"affine","transition.rect":"0=80 100 900 150 1;10=90 400 900 160 1",
                       "transition.distort":"1"}.items():
        ET.SubElement(affine,"property",name=key).text=value
    if metadata:
        (folder/(ident+".json")).write_text(json.dumps(metadata),encoding="utf-8")


def setup_project(project, preset):
    (project/"manifest.json").write_text(json.dumps({"account_preset":preset}),encoding="utf8")
    production = project/"production"
    production.mkdir()
    root = ET.Element("mlt")
    ET.SubElement(root,"profile",width="1080",height="1920",frame_rate_num="30",frame_rate_den="1")
    picture(root,production,"card","C · 540 WHP",{"style":"C","text":"540 WHP","lines":["540 WHP"],"metal":True})
    picture(root,production,"title","B · TECHNICAL TITLE",
            {"style":"B","text":"TECHNICAL TITLE","lines":["TECHNICAL","TITLE"],"metal":False})
    picture(root,production,"launch","起步失败",**{"workbench:jianying-text":json.dumps(
        {"lines":["FAILED LAUNCH"],"colors":["#FFBC7B"],"rect":[180,138,720,110]})})
    picture(root,production,"caption","Launch",**{"shotcut:detail":"Launch"})
    titles = ET.SubElement(root,"playlist",id="title_overlay")
    ET.SubElement(titles,"property",name="shotcut:name").text="参数与花字"
    ET.SubElement(titles,"entry",producer="card",**{"in":"0","out":"19"})
    ET.SubElement(titles,"blank",length="10")
    ET.SubElement(titles,"entry",producer="title",**{"in":"0","out":"19"})
    ET.SubElement(titles,"entry",producer="launch",**{"in":"0","out":"19"})
    subtitles = ET.SubElement(root,"playlist",id="subtitles")
    ET.SubElement(subtitles,"property",name="shotcut:name").text="逐词口播字幕"
    ET.SubElement(subtitles,"entry",producer="caption",**{"in":"0","out":"19"})
    tractor = ET.SubElement(root,"tractor",out="79")
    for name in ("title_overlay","subtitles"):
        ET.SubElement(tractor,"track",producer=name)
    (production/"样片_成片.mp4").touch()
    (production/"final_video.txt").write_text("样片_成片.mp4",encoding="utf-8")
    ET.ElementTree(root).write(production/"样片_时间线.mlt",encoding="utf-8")


class TitleExportTests(unittest.TestCase):
    def read_package(self, target):
        with ZipFile(target) as z:
            self.assertIsNone(z.testzip())
            package = json.loads(z.read("workbench-package.json"))
            folder = package["folder"]+"/"
            draft = json.loads(z.read(folder+"draft_content.json"))
            fonts = {r["path"] for r in package["files"] if r["path"].startswith("Fonts/")}
            for record in package["files"]:
                self.assertEqual(hashlib.sha256(z.read(folder+record["path"])).hexdigest(),record["sha256"])
            return draft,fonts

    def test_red_title_text_timing_and_cards(self):
        with tempfile.TemporaryDirectory() as td:
            project=Path(td).resolve()
            setup_project(project,"torqlyncars")
            package=project/"edit.zip"
            export_project(project,package)
            draft,fonts=self.read_package(package)
            self.assertIn("Fonts/"+TITLE_FONT.name,fonts)
            tracks={t["name"]:t for t in draft["tracks"]}
            title=tracks[TITLE_TRACK]
            self.assertEqual(title["type"],"text")
            self.assertEqual(len(tracks["参数卡片（可独立替换）"]["segments"]),1)
            self.assertEqual([v["material_name"] for v in draft["materials"]["videos"]],["card.png"])
            seg1,seg2=title["segments"]
            self.assertEqual(seg1["target_timerange"],{"start":1_000_000,"duration":666_667})
            self.assertEqual(seg2["target_timerange"],{"start":1_666_667,"duration":666_666})
            self.assertAlmostEqual(seg1["clip"]["transform"]["y"],.5)
            self.assertAlmostEqual(seg2["clip"]["transform"]["y"],1-386/1920)
            materials={m["id"]:json.loads(m["content"]) for m in draft["materials"]["texts"]}
            self.assertEqual(materials[seg1["material_id"]]["text"],"TECHNICAL\nTITLE")
            self.assertEqual(materials[seg2["material_id"]]["text"],"FAILED LAUNCH")
            self.assertEqual([s["range"] for s in materials[seg1["material_id"]]["styles"]],[[0,10],[10,15]])
            self.assertEqual(len(tracks["逐词口播字幕"]["segments"]),1)
            powershell=shutil.which("powershell.exe")
            if powershell:
                extracted,destination=project/"extracted",project/"drafts"
                destination.mkdir()
                with ZipFile(package) as drafted:
                    drafted.extractall(extracted)
                subprocess.run([powershell,"-NoProfile","-ExecutionPolicy","Bypass","-File",
                     str(extracted/"install-draft.ps1"),"-DraftRoot",str(destination),"-NoLaunch"],
                     check=True,capture_output=True,timeout=30)
                result=json.loads(next(destination.glob("*/draft_content.json")).read_text(encoding="utf-8"))
                title_fonts={m.get("font_path","") for m in result["materials"]["texts"]}
                self.assertTrue(any(Path(p).is_file() for p in title_fonts if p.endswith(TITLE_FONT.name)))

    def test_blue_retains_original_image_track(self):
        with tempfile.TemporaryDirectory() as td:
            project=Path(td).resolve()
            setup_project(project,"revlmp")
            package=project/"edit.zip"
            export_project(project,package)
            draft,fonts=self.read_package(package)
            tracks={t["name"]:t for t in draft["tracks"]}
            self.assertNotIn(TITLE_TRACK,tracks)
            self.assertNotIn("Fonts/"+TITLE_FONT.name,fonts)
            self.assertEqual(len(tracks["参数与花字"]["segments"]),3)


if __name__=="__main__":
    unittest.main()
