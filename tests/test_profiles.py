import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from instasee.scripts.digest import digest, reactions
from instasee.scripts.post import discussion, request_failure
from instasee.scripts.profile import grid_links, run, username


class ProfileTests(unittest.TestCase):
    def test_profile_and_grid(self):
        for suffix in ("", "/", "/reels/?ref=share"):
            self.assertEqual(username("https://instagram.com/Example.1"+suffix), "example.1")
        for path in ("p/ABCDE", "reels/audio", "reels", "accounts", "name/tagged/"):
            with self.assertRaises(ValueError):
                username("https://instagram.com/"+path)
        with self.assertRaises(ValueError):
            username("https://instagram.com.invalid/user")
        lines = ["/example/reel/Code1/", "https://instagram.com/reel/Code1/?t=1",
                 "https://instagram.com/reels/Code2/"]
        self.assertEqual(len(grid_links("example", lines, 30)), 2)
        for invalid in ["/foreign/reel/Code1/", "/example/p/Code1/", "https://other.invalid/reel/Code1/"]:
            with self.assertRaises(ValueError):
                grid_links("example", [invalid], 30)

    def test_comment_coverage_and_grouping(self):
        rows = [{"id": "1", "author": "private", "text": "Гайд"},
                {"id": "2", "author": "another", "text": "гайд!"},
                {"id": "2", "author": "another", "text": "гайд!"},
                {"id": "3", "author": "a", "text": "Где пример? @private"},
                {"id": "4", "author": "Owner", "text": "Напишите hello@example.test"}]
        result = discussion({"channel": "owner", "comment_count": 8}, [{"comments": rows}]*2)
        self.assertEqual((result["reported"], result["received"]), (8, 4))
        self.assertNotIn("private", str(result))
        self.assertNotIn("example.test", str(result))
        self.assertEqual([(r["kind"], r["count"]) for r in reactions(result)],
                         [("short", 2), ("possible_question", 1), ("creator", 1)])
        self.assertEqual(discussion({}, [])["status"], "unavailable")
        self.assertEqual(discussion({"comment_count": 0}, [])["status"], "none_reported")

    @patch("instasee.scripts.profile.time.sleep")
    @patch("instasee.scripts.profile.collect")
    def test_fifty_resume_and_local_matches(self, collect, sleep):
        def fake(link, speech, owner, output):
            path = output / link.split("/")[-2]
            path.mkdir()
            f = path / "post.json"
            data = {"items": [], "caption": "Инструмент" if path.name == "Code45" else "Пример",
                    "discussion": discussion({"comment_count": 0}, [])}
            f.write_text(json.dumps(data), encoding="utf-8")
            return f, data
        collect.side_effect = fake
        paths = [f"/example/reel/Code{n}/" for n in range(60)]
        self.assertEqual(len(grid_links("example", paths, 30)), 30)
        with self.assertRaises(ValueError):
            grid_links("example", paths, 51)
        links = grid_links("example", paths, 50)
        with tempfile.TemporaryDirectory() as work, patch("builtins.print"):
            root = Path(work)
            for attempt in range(2):
                self.assertEqual(run("example", links, root, False, 50), 0)
            self.assertEqual(collect.call_count, 50)
            records = digest(root / "profile.json", ["инструмент"])
            self.assertEqual(len(records), 50)
            self.assertEqual(records[45]["content_matches"], ["инструмент"])
            with self.assertRaises(ValueError):
                run("another", links, root, False, 50)

    @patch("instasee.scripts.profile.collect", side_effect=ValueError("Login required"))
    def test_guest_gate_stops_batch_without_network_retry(self, collect):
        with tempfile.TemporaryDirectory() as work, patch("builtins.print"):
            links = grid_links("example", ["/reel/Code1/", "/reel/Code2/"], 30)
            self.assertEqual(run("example", links, Path(work), False, 30), 2)
            self.assertEqual(collect.call_count, 1)
            data = json.loads((Path(work) / "profile.json").read_text(encoding="utf-8"))
            self.assertEqual([r["status"] for r in data["reels"]], ["GUEST_ACCESS_LIMITED", "pending"])

    @patch("instasee.scripts.profile.collect", side_effect=ValueError("HTTP Error 429"))
    def test_rate_limit_stops_batch(self, collect):
        self.assertEqual(request_failure("Too Many Requests"), "rate_limited")
        self.assertIsNone(request_failure("Video id abc429"))
        with tempfile.TemporaryDirectory() as work, patch("builtins.print"):
            links = grid_links("example", ["/reel/Code1/", "/reel/Code2/"], 30)
            self.assertEqual(run("example", links, Path(work), False, 30), 2)
            self.assertEqual(collect.call_count, 1)

    @patch("instasee.scripts.profile.collect", side_effect=ValueError("curl: (28)"))
    def test_network_stop_keeps_progress(self, collect):
        with tempfile.TemporaryDirectory() as work, patch("builtins.print"):
            folder = Path(work)
            links = grid_links("example", ["/reel/Code1/", "/reel/Code2/"], 30)
            self.assertEqual(run("example", links, folder, False, 30), 75)
            self.assertEqual(collect.call_count, 1)
            data = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
            self.assertEqual(data["reels"][1]["status"], "pending")
