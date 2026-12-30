import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from instasee.scripts.digest import digest
from instasee.scripts.history import difference, manifest_path, read_json
from instasee.scripts.post import refresh
from instasee.scripts.profile import run


def link(n):
    return f"https://www.instagram.com/reel/Code{n}/"


def sample(url, owner):
    return {"url": url, "author": owner, "count": 1, "caption": "First",
            "discussion": {"received": 0, "reported": 0, "comments": []}}


def fake_collect(url, speech, owner, output):
    folder = output / url.split("/")[-2]
    screen = folder / "screen"
    screen.mkdir(parents=True)
    (screen / "timestamps.csv").write_text("file,seconds\n", encoding="utf-8")
    (folder / "video.mp4").write_bytes(b"placeholder")
    item = {"type": "video", "index": 1, "file": str(folder / "video.mp4"),
            "visuals": str(screen), "has_audio": speech}
    if speech:
        transcript = folder / "speech.json"
        transcript.write_text('{"segments":[{"start":0,"text":"Voice"}]}', encoding="utf-8")
        item["transcript"] = str(transcript)
    post = {**sample(url, owner), "items": [item]}
    path = folder / "post.json"
    path.write_text(json.dumps(post), encoding="utf-8")
    return path, post


class HistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "InstaSee-output"
        self.collect = self.enterContext(patch("instasee.scripts.profile.collect", side_effect=fake_collect))
        self.refresh = self.enterContext(patch("instasee.scripts.profile.refresh", side_effect=sample))
        self.enterContext(patch("instasee.scripts.profile.prepare_media"))
        self.enterContext(patch("instasee.scripts.profile.time.sleep"))
        self.enterContext(patch("builtins.print"))

    def review(self, name, ids, owner="example", speech=True, code=0, force=False):
        folder = self.root / name
        result = run(owner, [link(n) for n in ids], folder, speech, 30, refresh_media=force)
        self.assertEqual(result, code)
        return read_json(folder / "changes.json")

    def test_overlap_return_and_resume(self):
        first = self.review("first", range(30))
        self.assertIsNone(first["baseline"])
        self.assertEqual(len(first["first_seen"]), 30)
        original = self.root / "first" / "Code2" / "post.json"
        snapshot = original.read_bytes()
        self.collect.reset_mock()
        second = self.review("second", reversed(range(2, 32)))
        self.assertEqual(second["baseline"], "first")
        self.assertEqual(second["first_seen"], [link(31), link(30)])
        self.assertEqual(second["outside_sample"], [link(0), link(1)])
        self.assertEqual(second["reused"], 28)
        self.assertEqual(len(second["unchanged"]), 28)
        self.assertEqual(self.review("second", reversed(range(2, 32))), second)
        self.assertEqual(self.collect.call_count, 2)
        self.assertEqual(self.refresh.call_count, 28)
        third = self.review("third", [0, 2])
        self.assertEqual(third["returning"], [link(0)])
        self.assertEqual(third["reused"], 2)
        self.assertEqual(original.read_bytes(), snapshot)
        self.assertEqual(digest(self.root / "third/profile.json")[1]["media"][0]["speech"], [[0, "Voice"]])

    def test_compare_latest_snapshot_while_reusing_original(self):
        self.review("one", [1])
        def changed(url, owner):
            return {**sample(url, owner), "caption": "Edited",
                    "discussion": {"received": 1, "reported": 4,
                                   "comments": [{"creator": False, "text": "Question?"}]}}
        self.refresh.side_effect = changed
        diff = self.review("two", [1])["changed"][0]
        self.assertTrue(diff["caption_changed"])
        self.assertEqual(diff["count_delta"], 4)
        self.assertEqual(diff["newly_visible"][0]["text"], "Question?")
        self.assertEqual(digest(self.root / "two/profile.json")[0]["caption"], "Edited")
        self.assertEqual(self.review("three", [1])["unchanged"], [link(1)])
        self.assertEqual(self.collect.call_count, 1)
        self.assertEqual(digest(self.root / "one/profile.json")[0]["caption"], "First")

    def test_guest_gate_never_falls_back_to_old_comments(self):
        self.review("first", [1, 2])
        self.refresh.side_effect = ValueError("Login required")
        changes = self.review("gate", [1, 2], code=2)
        self.assertEqual(len(changes["unverified"]), 2)
        self.assertFalse(changes["unchanged"])
        self.assertNotIn("discussion", digest(self.root / "gate/profile.json")[0])
        self.refresh.side_effect = sample
        self.assertEqual(self.review("next", [1, 2])["baseline"], "first")

    def test_scope_and_missing_cache(self):
        self.review("old", [1, 2])
        self.assertIsNone(self.review("different", [1], "another")["baseline"])
        self.assertIsNone(self.review("silent", [1], speech=False)["baseline"])
        (self.root / "old/Code1/speech.json").unlink()
        self.assertEqual(self.review("restored", [1, 2])["reused"], 1)
        self.assertEqual(self.review("force", [1, 2], force=True)["reused"], 0)
        self.root = self.root.parent / "other" / "InstaSee-output"
        self.assertIsNone(self.review("first", [1])["baseline"])
        with self.assertRaises(ValueError):
            manifest_path(self.root / "first", {"source_run": "../outside", "manifest": "a/post.json"})

    def test_counts_reordering_and_limited_preview(self):
        def post(texts, total):
            return {"discussion": {"comments": [{"creator": False, "text": t} for t in texts],
                                   "reported": total}}
        old = post(["Why?", "Guide"], 8)
        shuffled = post(["guide", "WHY?"], 8)
        self.assertFalse(difference(old, shuffled)["preview_changed"])
        changed = difference(old, post(["Guide", "Guide"], 8))
        self.assertTrue(changed["preview_changed"])
        self.assertEqual(changed["newly_visible"][0]["count"], 1)
        missing = difference(old, post([], None))
        self.assertIsNone(missing["preview_changed"])
        self.assertIsNone(missing["count_delta"])
        self.assertIsNone(missing["no_longer_visible_count"])

    @patch("instasee.scripts.post.YoutubeDL")
    def test_preview_uses_guest_metadata_only(self, downloader):
        ydl = downloader.return_value.__enter__.return_value
        ydl.extract_info.return_value = {"channel": "example", "description": "Visible"}
        self.assertEqual(refresh(link(1), "example")["caption"], "Visible")
        ydl.extract_info.assert_called_once_with(link(1), download=False, process=False)
        ydl.process_video_result.assert_not_called()
        with self.assertRaisesRegex(ValueError, "PROFILE_MISMATCH"):
            refresh(link(1), "another")
