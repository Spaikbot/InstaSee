from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest

from instasee.scripts import library as lib


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


class LibraryTests(unittest.TestCase):
    def setUp(self):
        work = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(work).resolve()
        self.db = self.enterContext(closing(lib.connect(self.root)))
        self.out = self.root / "InstaSee-output"
        folder = self.out / "post1"
        folder.mkdir()
        (folder / "video.mp4").write_bytes(b"placeholder")
        (folder / "frame-1.jpg").write_bytes(b"frame")
        (folder / "timestamps.csv").write_text("file,seconds\nframe-1.jpg,2.4\n", encoding="utf-8")
        write(folder / "speech.json", {"segments": [{"start": 2, "text": "Ручной фокус"}]})
        write(folder / "ocr.json", {"frames": [{"file": "frame-1.jpg", "text": "Camera 17"}]})
        self.post = dict(url="https://www.instagram.com/reel/Code1/?utm=ignored",
                         caption="Studio </script>", items=[dict(
                             index=1, type="video", seconds=8, file=str(folder / "video.mp4"),
                             visuals=str(folder), transcript=str(folder / "speech.json"),
                             ocr=str(folder / "ocr.json"))])
        write(folder / "post.json", self.post)
        with self.db:
            lib.sync(self.db, self.root)
        self.card = dict(id="focus", title="Проверка резкости", finding="Пример", application="Снять тест",
                         basis="Бриф", test="Сравнить резкость", effort="Низкая",
                         ratings=dict(fit=5, benefit=4, novelty=3, feasibility=2, evidence=1, feedback=0),
                         refs=[dict(code="Code1", second=2)])
        self.batch = {"project": {"goal": "Фото"}, "ideas": [self.card]}

    def save(self):
        with self.db:
            lib.apply(self.db, self.batch)

    def test_scoring_and_custom_weights(self):
        self.save()
        row = lib.search(self.db)["ideas"][0]
        self.assertIsNone(row["ratings"]["feedback"])
        self.assertEqual(row["score"], round(20 * 335 / 95, 1))
        self.assertEqual(lib.scores(self.card["ratings"], lib.WEIGHTS), 67)
        self.batch["project"] = {"weights": {k: 100 if k == "fit" else 0 for k in lib.WEIGHTS}}
        self.save()
        self.assertEqual(lib.search(self.db)["ideas"][0]["score"], 100)
        self.assertEqual(lib.settings(self.db)["goal"], "Фото")
        self.batch["project"]["weights"]["fit"] = 101
        with self.assertRaises(ValueError):
            self.save()

    def test_search_with_timestamps_and_comments(self):
        self.save()
        a = lib.search(self.db, "фОкУс", "open")
        self.assertEqual(a["matches"][0]["second"], 2)
        self.assertEqual(a["ideas"][0]["refs"][0]["frame_at"], 2.4)
        self.assertEqual(lib.search(self.db, "camera")["matches"][0]["second"], 2.4)
        self.assertEqual(lib.search(self.db, "studio")["matches"][0]["kind"], "caption")
        self.assertEqual(lib.search(self.db, "резкост", days=1)["ideas_found"], 1)
        self.assertNotIn("utm", a["matches"][0]["url"])
        self.assertEqual(lib.sync(self.db, self.root)["snapshots_imported"], 0)
        profile = self.out / "visit"
        profile.mkdir()
        snapshot = dict(url=self.post["url"], discussion={"received": 1, "reported": 2,
                         "comments": [{"creator": False, "text": "Почему?"}]})
        write(profile / "profile.json", {"started_ns": 10**19 // 2, "reels": [dict(
            url=self.post["url"], status="prepared", source_run="visit-first",
            manifest="reel/post.json", snapshot=snapshot)]})
        source = self.out / "visit-first/reel"
        source.mkdir(parents=True)
        write(source / "post.json", dict(self.post, items=[]))
        # Supply metadata only. The previous media should stay searchable.
        self.assertFalse(lib.sync(self.db, self.root)["skipped"])
        self.assertEqual(lib.search(self.db, "почему")["matches"][0]["kind"], "discussion")
        self.assertEqual(lib.search(self.db, "camera")["matches"][0]["second"], 2.4)
        self.assertEqual(len(lib.sources(self.db)), 1)

    def test_decisions_survive_reimport_and_reopen(self):
        self.save()
        with self.db:
            lib.decide(self.db, "focus", "rejected", "Дорого")
        self.card["title"] = "Новый вариант"
        self.card["refs"] = [dict(code="Code1", second=4)]
        self.save()
        self.save()
        with closing(lib.connect(self.root)) as reopened:
            self.assertFalse(lib.search(reopened, status="open")["ideas"])
            row = lib.search(reopened, "дорого", "rejected")["ideas"][0]
            self.assertEqual(len(row["refs"]), 2)
            lib.decide(reopened, "focus", "implemented", "Проверено")
            self.assertEqual(len(lib.search(reopened)["ideas"][0]["decisions"]), 2)
            self.assertEqual(lib.search(reopened, status="open")["ideas_found"], 0)

    def test_atomic_validation_and_duplicate_guard(self):
        for bad in [{"second": 8, "code": "Code1"}, {"second": -1, "code": "Code1"},
                    {"second": 0, "code": "Missing"}, {"item": 2, "code": "Code1"}]:
            self.card["refs"] = [bad]
            with self.assertRaises(ValueError):
                self.save()
            self.assertNotIn("goal", lib.settings(self.db))
        self.card["refs"] = [dict(second=1, code="Code1")]
        self.save()
        self.card["id"] = "other"
        with self.assertRaises(ValueError):
            self.save()
        self.card["id"] = "focus"
        self.card["ratings"]["benefit"] = 6
        with self.assertRaises(ValueError):
            self.save()

    def test_project_isolation_and_safe_html(self):
        self.card["title"] = "</script><script>alert('x')</script>"
        self.save()
        output = lib.render(self.db, self.root)
        page = Path(output["library"]).read_text(encoding="utf-8")
        self.assertNotIn(self.card["title"], page)
        self.assertIn("frame-1.jpg", page)
        self.assertNotIn(str(self.root), page)
        with closing(lib.connect(self.root / "separate")) as other:
            self.assertFalse(lib.sources(other))
            self.assertNotIn("goal", lib.settings(other))
            self.assertFalse(lib.search(other)["ideas"])
        with self.assertRaises(ValueError):
            lib.inside(self.out, self.root / "outside")

    def test_carousel_slide(self):
        folder = self.out / "post2"
        folder.mkdir()
        (folder / "image.jpg").write_bytes(b"frame")
        write(folder / "post.json", dict(url="https://instagram.com/p/Photo1/", items=[
            dict(index=1, error="unavailable"), dict(index=2, type="image", file=str(folder / "image.jpg"))]))
        lib.sync(self.db, self.root)
        self.card["refs"] = [dict(code="Photo1", item=2)]
        self.save()
        self.assertTrue(lib.search(self.db)["ideas"][0]["refs"][0]["frame"].endswith("image.jpg"))
