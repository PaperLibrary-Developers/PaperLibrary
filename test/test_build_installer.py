import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from tools.build_installer import build, NAME


class InstallerPayload(unittest.TestCase):
    def test_rejects_nonportable_or_incomplete_zip_without_replacing_existing_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / NAME
            target.write_bytes(b"previous build")
            archive = root / "payload.zip"
            for extra, error in [("Data/preferences.json", "Invalid Windows payload"),
                                 ("public/index.html", "Incomplete installer")]:
                with zipfile.ZipFile(archive, "w") as pack:
                    pack.writestr("version.json", json.dumps({"version":"2.0.0"}))
                    pack.writestr("PaperLibrary.exe", b"MZ")
                    pack.writestr(extra, b"test")
                with self.assertRaisesRegex(ValueError, error):
                    build(archive, root, "2.0.0", "10.0.17763")
                self.assertEqual(target.read_bytes(), b"previous build")
