import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blue14_portable import DRAFT_ROOT, EXPORT_ROOT, export_backup


def workbench_fixture(path, bad_digest=False):
    media_name = "Resources/0001_旁白.wav"
    reference = EXPORT_ROOT + "/" + media_name
    font_path = EXPORT_ROOT + "/Fonts/font.ttf"
    content = {
        "id": "example", "duration": 100000,
        "tracks": [{"type": "audio", "segments": [{"material_id": "audio"}]}],
        "materials": {"audios": [{"id": "audio", "path": reference, "local_material_id": "asset"}],
                      "videos": [], "texts": [{"font_path": font_path,
                                               "content": json.dumps({"font": {"path": font_path}})}]}}
    meta = {"draft_id": "example", "tm_duration": 100000, "draft_materials": [
        {"value": [{"id": "asset", "file_Path": reference}]}]}
    virtual = {"draft_virtual_store": [{"value": [{"child_id": "asset"}]}]}
    files = {media_name: b"media bytes", "Fonts/font.ttf": b"font bytes"}
    for name, value in (("draft_content.json", content), ("draft_meta_info.json", meta),
                        ("draft_virtual_store.json", virtual)):
        files[name] = json.dumps(value).encode()
    entries = []
    with zipfile.ZipFile(path, "w") as output:
        for name, data in files.items():
            expected = hashlib.sha256(data).hexdigest()
            if bad_digest and name == media_name:
                expected = "0" * 64
            entries.append(dict(path=name, size=len(data), sha256=expected))
            output.writestr("Example/" + name, data)
        output.writestr("workbench-package.json", json.dumps(dict(
            schema=1, draft_id="example", folder="Example", files=entries)))


def read_native(path):
    """Independent reader of local headers, followed by central directory and trailer."""
    result = {}
    with path.open("rb") as handle:
        while handle.read(4) == b"JY\x03\x04":
            header = struct.unpack("<5H3I2H", handle.read(26))
            name = handle.read(header[-2]).decode("utf8")
            handle.read(header[-1])
            raw = handle.read(header[6])
            data = zlib.decompress(raw, wbits=-15) if header[2] == 8 else raw
            if len(data) != header[7] or zlib.crc32(data) != header[5]:
                raise ValueError(name)
            result[name] = data
        handle.seek(-22, 2)
        trailer = struct.unpack("<4s4H2IH", handle.read(22))
        if trailer[0] != b"JY\x05\x06" or trailer[4] != len(result):
            raise ValueError("bad entry count")
        handle.seek(trailer[6])
        for _ in result:
            header = struct.unpack("<4s6H3I5H2I", handle.read(46))
            if header[0] != b"JY\x01\x02":
                raise ValueError("bad directory")
            name = handle.read(header[10]).decode("utf8")
            if name not in result:
                raise ValueError(name)
            handle.seek(header[11] + header[12], 1)
    return result


class PortableDraftTest(unittest.TestCase):
    def test_original_timing_and_paths_survive_with_embedded_media(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "draft.zip", root / "draft.jypack"
            workbench_fixture(source)
            export_backup(source, output)
            data = read_native(output)
            draft = json.loads(data["draft_content.json"])
            bin_entry = json.loads(data["draft_meta_info.json"])["draft_materials"][0]["value"][0]
            expected = DRAFT_ROOT + "/Resources/0001_旁白.wav"
            self.assertEqual(draft["materials"]["audios"][0]["path"], expected)
            self.assertEqual(bin_entry["file_Path"], expected)
            self.assertEqual(draft["tracks"][0]["segments"][0]["material_id"], "audio")
            self.assertEqual(json.loads(draft["materials"]["texts"][0]["content"])["font"]["path"],
                             DRAFT_ROOT + "/Fonts/font.ttf")
            self.assertEqual(data["Fonts/font.ttf"], b"font bytes")
            self.assertEqual([v for k, v in data.items() if k.startswith("ImportedMaterials/Used/")],
                             [b"media bytes"])

    def test_corrupt_export_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "draft.zip", root / "draft.jypack"
            workbench_fixture(source, bad_digest=True)
            output.write_bytes(b"previous file")
            with self.assertRaises(ValueError):
                export_backup(source, output)
            self.assertEqual(output.read_bytes(), b"previous file")
            self.assertFalse(list(root.glob("*.partial")))


if __name__ == "__main__":
    unittest.main()
