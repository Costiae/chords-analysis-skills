import hashlib
from importlib import import_module
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


bundle = import_module("10_bundle")


class BundleViewsTest(unittest.TestCase):
    def test_two_folders_share_one_viewer_and_keep_matching_review(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            piano, band, review = (root / name for name in ("piano", "band", "review"))
            for folder in (piano, band, review):
                folder.mkdir()
            for folder, title in ((piano, "Piano take"), (band, "Band take")):
                (folder / "take.chords.json").write_text(json.dumps({"song": {"title": title}}), encoding="utf-8")
                (folder / "take.player.html").write_text('<script id="chord-edit-data"></script>', encoding="utf-8")
                (folder / "take.analysis.md").write_text(
                    "<!-- chords-analysis:combined-report -->\n## Harmonic function\n- **Dm**", encoding="utf-8")
                (folder / "take.map.md").write_text("duplicate map", encoding="utf-8")
            digest = hashlib.sha256((piano / "take.chords.json").read_bytes()).hexdigest()
            (review / "review-manifest.json").write_text(
                json.dumps({"tracks": [{"baseline_sha256": digest, "slug": "piano"}]}), encoding="utf-8")
            (review / "index.html").touch()

            tracks = bundle.collect(root, track_dirs=[piano, band], review_dirs=[review])
            page = bundle.render(tracks, None, root)
            self.assertEqual(page.count("<iframe "), 1)
            self.assertIn('href="piano/take.player.html?edit=1"', page)
            self.assertIn('href="review/index.html#piano"', page)
            self.assertNotIn('href="band/take.map.md"', page)
            self.assertIn("<strong>Dm</strong>", page)
            self.assertIn("<details", page)
            self.assertNotIn("harmony-review", {entry["suffix"] for entry in tracks[1]["files"]})

    def test_report_escapes_markup_and_keeps_tables(self):
        page = bundle.report_html("> Note with **bold**\n\n| Key | Evidence |\n|---|---|\n| A | <script> |")
        self.assertIn("<blockquote>Note with <strong>bold</strong></blockquote>", page)
        self.assertIn("<th>Key</th>", page)
        self.assertIn("<td>&lt;script&gt;</td>", page)


if __name__ == "__main__":
    unittest.main()
