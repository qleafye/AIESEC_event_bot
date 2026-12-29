"""Offline checks for release.py. Run with python deploy/release_261229/test_release.py."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import release


class RestoreTests(unittest.TestCase):
    def test_bad_paths(self):
        for value in ("../x", "/etc/p", "app/../../z", "app/a\x00.py",
                      "a//b", "C:\\b", ".git/config", "x:y"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                release.safe(value)

    def test_missing_and_modified_assets(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            bad = folder / "wrong.zip"
            name = "conference-demo-dashboard"
            with zipfile.ZipFile(bad, "w") as archive:
                for path in release.TARGETS[name]["assets"]:
                    archive.writestr(path, b"wrong")
            with self.assertRaisesRegex(ValueError, "requires"):
                release.context(name, folder, None)
            with self.assertRaisesRegex(ValueError, "Asset mismatch"):
                release.context(name, folder, bad)

    def test_forbid_wrong_source(self):
        with tempfile.TemporaryDirectory() as work:
            name = "youlead27-dashboard"
            with patch.dict(release.TARGETS[name], tree="0"*64):
                with self.assertRaisesRegex(ValueError, "Unverified"):
                    release.context(name, Path(work), None)

    def test_configuration_is_data(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            values = dict(MCP_TAB="1", MAIN_TAB="2", PARTY_TAB="3", BOT_ID="4",
                          WORKBOOK='Test "workbook"', MAIN_TITLE="Main")
            path.write_text(json.dumps(values))
            script = release.render_sheet(path)
            self.assertNotIn(b"@@", script)
            values["BOT_ID"] = '5"; quit()'
            path.write_text(json.dumps(values))
            with self.assertRaises(ValueError):
                release.render_sheet(path)


if __name__ == "__main__":
    unittest.main()