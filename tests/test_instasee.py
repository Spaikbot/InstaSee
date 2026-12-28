import csv
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from instasee.scripts.fetch import DNSFailure, canonical, fetch, probe, run_downloader


ROOT = Path(__file__).resolve().parents[1]


class InstaSeeTest(unittest.TestCase):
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
            self.assertEqual(cached.read_bytes(), b"untouched")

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
