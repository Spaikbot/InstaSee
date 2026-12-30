import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from instasee.scripts.fetch import DNSFailure, canonical, fetch, network_error, probe, run_downloader
from instasee.scripts.post import collect, image_url


ROOT = Path(__file__).resolve().parents[1]


class InstaSeeTest(unittest.TestCase):
    def test_proxy_timeout_is_not_a_private_post_or_dns_error(self):
        self.assertEqual(network_error("curl: (28) Failed to connect over proxy 127.0.0.1"),
                         "NETWORK_CONNECTION_FAILED")
        self.assertEqual(network_error("curl: (6) Could not resolve host"), "DNS_LOOKUP_FAILED")
        self.assertIsNone(network_error("HTTP Error 403: Forbidden"))
        self.assertIsNone(network_error("Login required"))

    def test_image_origin(self):
        self.assertTrue(image_url("https://scontent.cdninstagram.com/example.jpg"))
        for link in ["https://cdninstagram.com.example.org/x", "http://pics.fbcdn.net/x",
                     "https://cdninstagram.com@localhost/x", "file:///example"]:
            self.assertFalse(image_url(link))

    @patch("instasee.scripts.post.probe")
    @patch("instasee.scripts.post.photo")
    @patch("instasee.scripts.post.YoutubeDL")
    def test_mixed_post_including_failed_slide(self, downloader, photo, probe):
        client = downloader.return_value.__enter__.return_value
        client.params = {"outtmpl": {}}
        client.extract_info.return_value = {
            "_type": "playlist", "channel": "example", "description": "Пример 💬",
            "entries": [{"thumbnails": [{"url": "one"}, {"url": "two"}]},
                        {"formats": [{"format_id": "v1"}]}, None, {"thumbnails": [{}]}]}
        photo.side_effect = [{"file": "one.jpg"}, {"file": "four.jpg"}]
        probe.return_value = {"file": "two.mp4", "has_audio": False}
        with tempfile.TemporaryDirectory() as work, patch.object(Path, "cwd", return_value=Path(work)):
            path, data = collect("https://www.instagram.com/p/Test_01/?x=secret")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), data)
            self.assertEqual(data["caption"], "Пример 💬")
            self.assertEqual(data["count"], 4)
            self.assertEqual([x.get("file") for x in data["items"]],
                             ["one.jpg", "two.mp4", None, "four.jpg"])
            self.assertEqual(data["items"][2]["error"], "MEDIA_UNAVAILABLE")
            self.assertNotIn("secret", path.read_text(encoding="utf-8"))
            self.assertEqual(client.process_video_result.call_count, 1)
            opts = downloader.call_args.args[0]
            self.assertIsNone(opts["cookiefile"])
            self.assertIsNone(opts["cookiesfrombrowser"])
            self.assertFalse(opts["usenetrc"])

    @patch("instasee.scripts.fetch.subprocess.run")
    def test_dns_errors(self, run):
        for error in ("curl: (6) Could not resolve host: www.instagram.com",
                      "[Errno 11001] getaddrinfo failed", "Failed to resolve 'cdninstagram.com'",
                      "Temporary failure in name resolution"):
            with self.subTest(error=error), self.assertRaises(DNSFailure):
                run.return_value = subprocess.CompletedProcess([], 1, stderr="ERROR: " + error)
                run_downloader([], ".")

    @patch("instasee.scripts.fetch.sys.stderr")
    @patch("instasee.scripts.fetch.subprocess.run")
    def test_dns_warning_is_not_a_terminal_error(self, run, stderr):
        warning = "WARNING: curl: (6) Could not resolve host\n"
        run.return_value = subprocess.CompletedProcess([], 0, stderr=warning)
        run_downloader([], ".")
        run.return_value = subprocess.CompletedProcess([], 1, stderr=warning+"ERROR: Login required")
        with self.assertRaises(subprocess.CalledProcessError):
            run_downloader([], ".")

    @patch("instasee.scripts.fetch.run_downloader")
    def test_check_bypasses_cache_without_writing(self, run):
        with tempfile.TemporaryDirectory() as work, patch.object(Path, "cwd", return_value=Path(work)):
            cached = Path(work) / "InstaSee-output" / "Test_01" / "visual.mp4"
            cached.parent.mkdir(parents=True)
            cached.write_bytes(b"untouched")
            result = fetch("https://www.instagram.com/reel/Test_01/", check=True)
            self.assertTrue(result["metadata_accessible"])
            self.assertFalse(result["downloaded"])
            self.assertIn("--simulate", run.call_args.args[0])
            for flag in ("--ignore-config", "--no-cookies", "--no-cookies-from-browser"):
                self.assertIn(flag, run.call_args.args[0])
            self.assertEqual(cached.read_bytes(), b"untouched")

    @patch("instasee.scripts.fetch.sys.stderr")
    @patch("instasee.scripts.fetch.subprocess.run")
    def test_guest_output_no_sign_in_prompts(self, run, stderr):
        hint = "Login required. Use --cookies-from-browser to sign in"
        run.return_value = subprocess.CompletedProcess([], 0, stderr="WARNING: " + hint)
        run_downloader([], ".")
        stderr.write.assert_not_called()
        run.return_value = subprocess.CompletedProcess([], 1, stderr="ERROR: " + hint)
        with self.assertRaises(subprocess.CalledProcessError):
            run_downloader([], ".")
        output = "".join(c.args[0] for c in stderr.write.call_args_list)
        self.assertEqual(json.loads(output), {"error": "GUEST_ACCESS_LIMITED"})

    def test_strip_tracking(self):
        for kind in ("p", "reel", "reels", "tv"):
            self.assertEqual(canonical(f"https://m.instagram.com/name/{kind}/Test_01/?x=1"),
                             (f"https://www.instagram.com/{kind}/Test_01/", "Test_01"))

    def test_reject_other_destinations(self):
        for link in ("http://instagram.com/p/ABCDE", "https://instagram.com.evil.test/p/ABCDE",
                     "https://instagram.com@evil.test/p/ABCDE", "https://instagram.com/share/reel/ABCDE",
                     "https://instagram.com/reels/audio/12345", "https://instagram.com/p/../abcde"):
            with self.subTest(link=link), self.assertRaises(ValueError):
                canonical(link)

    def test_local_clip(self):
        with tempfile.TemporaryDirectory() as work:
            src = Path(work) / "sample file.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=s=160x240:r=24:d=3", "-f", "lavfi", "-i",
                            "anullsrc=d=3", "-c:v", "mpeg4", "-c:a", "aac", str(src)], check=True)
            self.assertTrue(probe(src)["has_audio"])
            silent = Path(work) / "silent.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-c:v", "copy",
                            "-an", str(silent)], check=True)
            self.assertFalse(probe(silent)["has_audio"])
            review = Path(work) / "screen"
            subprocess.run([sys.executable, str(ROOT / "instasee/scripts/frames.py"),
                            str(silent), str(review), "--review"], cwd=work, check=True)
            with (review / "timestamps.csv").open(encoding="utf-8-sig") as f:
                seconds = [float(r["seconds"]) for r in csv.DictReader(f)]
            self.assertEqual(seconds[0], 0)
            self.assertGreaterEqual(seconds[-1], 2.9)
            self.assertLessEqual(max(b-a for a,b in zip(seconds, seconds[1:])), 1.05)
            self.assertFalse((review / "frames.zip").exists())
            for name, options, count in (("overview", [], 12), ("step", ["--every", "0.5"], 6),
                                          ("chosen", ["--times", "0", "0.75", "2.1"], 3)):
                dest = Path(work) / name
                subprocess.run([sys.executable, str(ROOT / "instasee/scripts/frames.py"),
                                str(src), str(dest), *options], cwd=work, check=True)
                self.assertTrue((dest / "sheet-01.jpg").is_file())
                with ZipFile(dest / "frames.zip") as archive:
                    self.assertIsNone(archive.testzip())
                    self.assertEqual(len(archive.namelist()), count + 1)
                    rows = list(csv.DictReader(archive.read("timestamps.csv").decode("utf-8-sig").splitlines()))
                    self.assertEqual(len(rows), count)
                    if name == "chosen":
                        self.assertAlmostEqual(float(rows[-1]["seconds"]), 51 / 24, places=4)


if __name__ == "__main__":
    unittest.main()
