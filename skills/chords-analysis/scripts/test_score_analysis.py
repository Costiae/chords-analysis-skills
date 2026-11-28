import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from band_score import BAND_SCRIPTS
from score_analysis import analyze, compact_score


def score_fixture():
    return {"version": 1, "title": "Timing fixture", "time": [4, 4], "tempo": 120,
            "bars": [{"length": 1}, {"time": [3, 4], "tempo": 90}],
            "tracks": [
                {"bar": 1, "part": "bass", "events": [[0, 36, 2]]},
                {"bar": 2, "part": "keys_rh", "events": [
                    ["0", 60, "1/3", None, {"tuplet": [3, 2]}],
                    ["1/3", None, "1/3", None, {"tuplet": [3, 2]}],
                    ["2/3", 67, "1/3", None, {"tuplet": [3, 2]}]]},
                {"bar": 2, "part": "drums", "events": [
                    [0, [36, 42], "1/2", None, {"grace": [[38, "1/4"], [42, "1/4"]]}]]},
            ]}


class ScoreAnalysisTests(unittest.TestCase):
    def test_musicxml_keeps_written_and_sounding_pitch(self):
        xml = """<score-partwise version="4.0"><part-list><score-part id="P1">
          <part-name>Clarinet</part-name></score-part></part-list><part id="P1">
          <measure number="1"><attributes><divisions>1</divisions>
          <transpose><diatonic>-1</diatonic><chromatic>-2</chromatic></transpose>
          </attributes><note><pitch><step>C</step><octave>4</octave></pitch><duration>1</duration>
          <type>quarter</type></note></measure></part></score-partwise>"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clarinet.musicxml"
            path.write_text(xml, encoding="utf-8")
            head = analyze(path)["parts"][0]["events"][0]["heads"][0]
        self.assertEqual((head["written_midi"], head["midi"], head["spelling"]), (60, 58, "C4"))

    def test_compact_events_keep_pickup_and_exact_tuplet_positions(self):
        doc = compact_score(score_fixture())
        self.assertEqual(doc["measures"][1]["start_q"], "1")
        self.assertEqual(doc["measures"][1]["quarter_bpm"], 90)
        keys = next(p for p in doc["parts"] if p["id"] == "keys_rh")
        self.assertEqual(keys["events"][1]["kind"], "rest")
        self.assertEqual(keys["events"][2]["start_q"], "5/3")
        self.assertEqual(keys["events"][2]["duration_q"], "1/3")

    def test_musicxml_preserves_simultaneous_drum_ids_and_tab_tie(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            events, xml, mxl = (work / name for name in ("events.json", "score.musicxml", "score.mxl"))
            events.write_text(json.dumps(score_fixture()), encoding="utf-8")
            subprocess.run([sys.executable, str(BAND_SCRIPTS / "score_events.py"), "build",
                            "--events", str(events), "--output", str(xml)], check=True, capture_output=True)
            with zipfile.ZipFile(mxl, "w") as archive:
                archive.write(xml, xml.name)
                archive.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="score.musicxml"/></rootfiles></container>')
            for path in (xml, mxl):
                doc = analyze(path)
                drum = next(p for p in doc["parts"] if p["name"] == "鼓")
                event = next(e for e in drum["events"] if e["kind"] == "unpitched" and not e["grace"])
                self.assertEqual([n["drum_midi"] for n in event["heads"]], [36, 42])
                self.assertEqual(event["midi"], [])
                self.assertEqual([e["heads"][0]["drum_midi"] for e in drum["events"] if e["grace"]], [38, 42])
                bass = next(p for p in doc["parts"] if p["name"] == "贝斯")
                heads = [e["heads"][0] for e in bass["events"] if e["kind"] == "note"]
                self.assertEqual([h["tie"] for h in heads], ["start", "stop"])
                self.assertEqual(heads[0]["tab"], heads[1]["tab"])
                self.assertEqual(sum(bass["summary"]["onsets_by_measure"].values()), 1)


if __name__ == "__main__":
    unittest.main()
