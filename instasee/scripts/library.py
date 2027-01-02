"""Offline project library. Run from the project root, never the skill directory."""
import argparse
from contextlib import closing
import csv
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import sqlite3
import tempfile
from urllib.parse import quote

if __package__:
    from .digest import evidence, normalized, reactions
    from .fetch import canonical
    from .history import load_post, read_json
else:
    from digest import evidence, normalized, reactions
    from fetch import canonical
    from history import load_post, read_json

WEIGHTS = dict(fit=30, benefit=25, novelty=15, feasibility=15, evidence=10, feedback=5)
STATES = ("saved", "planned", "deferred", "implemented", "rejected")
BRIEF = ("name", "goal", "stage", "tools", "existing", "problems", "preferences", "basis")
FIELDS = ("title", "finding", "application", "basis", "test", "effort")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def inside(root, path):
    full = Path(path).resolve()
    if not full.is_relative_to(root):
        raise ValueError("Path outside this project library")
    return full


def connect(root):
    root = Path(root).resolve()
    out = inside(root, root / "InstaSee-output")
    home = inside(out, out / "library")
    home.mkdir(parents=True, exist_ok=True)
    for folder in (out, home):
        ignore = folder / ".gitignore"
        if not ignore.exists():
            with ignore.open("x", encoding="utf-8") as file:
                file.write("*\n")
    db = sqlite3.connect(inside(home, home / "knowledge.sqlite3"), timeout=15)
    db.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS project(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sources(code TEXT PRIMARY KEY, stamp INTEGER, doc TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS ideas(id TEXT PRIMARY KEY, created TEXT, updated TEXT,
            card TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'saved');
        CREATE TABLE IF NOT EXISTS decisions(id TEXT REFERENCES ideas(id), at TEXT, status TEXT, reason TEXT);
    """)
    return db


def asset(root, path, out):
    path = inside(root, path)
    if path.is_file() and path.suffix.lower() in (".jpg", ".mp4"):
        return "../" + quote(path.relative_to(out).as_posix())


def document(out, path, post):
    url, code = canonical(post["url"])
    parts = []
    for item in post["items"]:
        if "error" in item:
            continue
        part = evidence(item, path.parent)
        if item.get("file"):
            part["file"] = asset(path.parent, item["file"], out)
        if item.get("visuals"):
            screen = inside(path.parent, item["visuals"])
            stamps = inside(screen, screen / "timestamps.csv")
            if stamps.is_file():
                with stamps.open(encoding="utf-8-sig", newline="") as file:
                    part["frames"] = [[float(r["seconds"]), asset(screen, screen / r["file"], out)]
                                      for r in csv.DictReader(file)]
        parts.append(part)
    discussion = post.get("discussion", {})
    return {"code": code, "url": url, "caption": post.get("caption") or "",
            "media": parts, "discussion": reactions(discussion),
            "reported": discussion.get("reported"), "received": discussion.get("received", 0)}


def sync(db, root):
    """Import individual posts and profile snapshots locally. Do not fetch any URLs."""
    out = inside(root, root / "InstaSee-output")
    warnings, jobs = [], []
    errors = (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error)
    for file in list(out.glob("*/post.json")) + list(out.glob("*/profile.json")):
        try:
            if file.resolve() != file:
                continue
            data = read_json(file)
            stamp = data.get("started_ns", file.stat().st_mtime_ns)
            if file.name == "post.json":
                jobs.append((stamp, file, None, data))
            else:
                for row in data["reels"]:
                    if row.get("manifest") and row["status"] in ("prepared", "partial"):
                        jobs.append((stamp, file, row, None))
        except errors:
            warnings.append(file.relative_to(out).as_posix())
    changed = 0
    for stamp, file, row, post in sorted(jobs, key=lambda x: x[0]):
        try:
            _, code = canonical((row or post)["url"])
            prev = db.execute("SELECT stamp,doc FROM sources WHERE code=?", (code,)).fetchone()
            if prev and prev[0] >= stamp:
                continue
            if row:
                file, post = load_post(file.parent, row)
            doc = document(out, file, post)
            doc["indexed"] = json.loads(prev[1]).get("indexed", now()) if prev else now()
            if doc["code"] != code:
                raise ValueError("Source mismatch")
            if prev:
                old = json.loads(prev[1])
                # A later metadata-only visit must not discard an earlier transcript.
                if not doc["media"]:
                    doc["media"] = old["media"]
                elif len(doc["media"]) == len(old["media"]):
                    for current, earlier in zip(doc["media"], old["media"]):
                        if all(current.get(k) == earlier.get(k) for k in ("item", "type", "duration")):
                            for field in ("screen", "speech", "file", "frames"):
                                if not current.get(field) and earlier.get(field):
                                    current[field] = earlier[field]
            db.execute("INSERT OR REPLACE INTO sources VALUES (?,?,?)", (code, stamp, encode(doc)))
            changed += 1
        except errors:
            warnings.append(str(row.get("url")) if row else file.name)
    return {"snapshots_imported": changed, "skipped": warnings}


def scores(ratings, weights):
    if set(ratings) != set(WEIGHTS):
        raise ValueError("Expected ratings for " + ", ".join(WEIGHTS))
    total = used = 0
    for key, weight in weights.items():
        value = ratings[key]
        if key == "feedback" and value is None:
            continue
        if type(value) is not int or not 0 <= value <= 5:
            raise ValueError("Ratings must be integers from 0 to 5")
        total += weight * value
        used += weight
    return round(20 * total / used, 1)


def required(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected nonempty text")
    return value.strip()


def reference(ref, docs):
    code = ref["code"]
    item = ref.get("item", 1)
    if code not in docs or type(item) is not int:
        raise ValueError("Unknown source or slide. Run sync first.")
    media = next((p for p in docs[code]["media"] if p["item"] == item), None)
    if not media:
        raise ValueError(f"No slide {item} for {code}")
    result = {"code": code, "item": item}
    if media["type"] == "video":
        t = ref.get("second")
        if type(t) not in (int, float) or not math.isfinite(t) or not 0 <= t < media["duration"]:
            raise ValueError(f"Time outside {code}")
        result["second"] = t
    elif ref.get("second") is not None:
        raise ValueError("Use a slide number for images")
    return result


def settings(db):
    result = {"weights": WEIGHTS}
    result.update({k: json.loads(v) for k, v in db.execute("SELECT key,value FROM project")})
    return result


def sources(db):
    return {code: json.loads(doc) for code, doc in db.execute("SELECT code,doc FROM sources")}


def apply(db, payload):
    """Caller owns the transaction. Updating a card cannot change a decision."""
    if set(payload) - {"project", "ideas"}:
        raise ValueError("Expected project and/or ideas")
    for key, value in payload.get("project", {}).items():
        if key == "weights":
            if (set(value) != set(WEIGHTS) or any(type(n) is not int or n < 0 for n in value.values())
                    or sum(value.values()) != 100 or value["feedback"] == 100):
                raise ValueError("Six nonnegative integer weights must sum to 100, feedback below 100")
        elif key in BRIEF:
            value = required(value)
        else:
            raise ValueError("Unknown project field " + key)
        db.execute("INSERT OR REPLACE INTO project VALUES (?,?)", (key, encode(value)))
    docs, seen = sources(db), set()
    for entry in payload.get("ideas", []):
        key = entry["id"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", key) or key in seen:
            raise ValueError("Use unique, stable lowercase IDs")
        seen.add(key)
        if set(entry) != {*FIELDS, "id", "ratings", "refs"}:
            raise ValueError("Unexpected card fields. Use decide to change a status.")
        card = {k: required(entry[k]) for k in FIELDS}
        refs = [reference(r, docs) for r in entry["refs"]]
        if not refs:
            raise ValueError("At least one reference is required")
        for other_id, other in db.execute("SELECT id,card FROM ideas WHERE id<>?", (key,)):
            if normalized(json.loads(other)["title"]) == normalized(card["title"]):
                raise ValueError(f"Title already saved. Reuse ID {other_id}")
        existing = db.execute("SELECT card FROM ideas WHERE id=?", (key,)).fetchone()
        prior = json.loads(existing[0]) if existing else {}
        card["refs"] = list(prior.get("refs", []))
        for ref in refs:
            if ref not in card["refs"]:
                card["refs"].append(ref)
        ratings = dict(entry["ratings"])
        scores(ratings, WEIGHTS)
        if not any(docs[r["code"]]["discussion"] for r in card["refs"]):
            ratings["feedback"] = None
        card["ratings"] = ratings
        if card != prior:
            stamp = now()
            db.execute("""INSERT INTO ideas(id,created,updated,card) VALUES(?,?,?,?)
                          ON CONFLICT(id) DO UPDATE SET updated=excluded.updated, card=excluded.card""",
                       (key, stamp, stamp, encode(card)))
    return {"cards_received": len(seen)}


def decide(db, key, status, reason):
    reason = required(reason)
    if status not in STATES:
        raise ValueError("Unknown status")
    stamp = now()
    if not db.execute("UPDATE ideas SET status=?,updated=? WHERE id=?", (status, stamp, key)).rowcount:
        raise ValueError("Unknown idea ID")
    db.execute("INSERT INTO decisions VALUES (?,?,?,?)", (key, stamp, status, reason))
    return {"id": key, "status": status, "reason": reason}

def cards(db, docs):
    weights = settings(db)["weights"]
    log = {}
    for key, at, status, reason in db.execute("SELECT * FROM decisions ORDER BY rowid"):
        log.setdefault(key, []).append(dict(at=at, status=status, reason=reason))
    result = []
    for key, created, updated, raw, status in db.execute("SELECT * FROM ideas"):
        card = json.loads(raw)
        for ref in card["refs"]:
            doc = docs[ref["code"]]
            ref["url"] = doc["url"]
            media = next((p for p in doc["media"] if p["item"] == ref["item"]), {})
            if "second" in ref:
                t = ref["second"]
                frames = [f for f in media.get("frames", []) if f[1]]
                if frames:
                    ref["frame_at"], ref["frame"] = min(frames, key=lambda x: abs(t - x[0]))
                if media.get("file"):
                    ref["clip"] = media["file"] + "#t=" + str(t)
            else:
                ref["frame"] = media.get("file")
        if not any(docs[r["code"]]["discussion"] for r in card["refs"]):
            card["ratings"]["feedback"] = None
        card.update(id=key, score=scores(card["ratings"], weights), created=created, updated=updated,
                    status=status, decisions=log.get(key, []))
        result.append(card)
    return sorted(result, key=lambda c: (-c["score"], c["id"]))


def fragments(doc):
    for part in doc["media"]:
        for field in ("speech", "screen"):
            for t, text in part.get(field, []):
                yield field, part["item"], t, text
    yield "caption", None, None, doc["caption"]
    for comment in doc["discussion"]:
        yield "discussion", None, None, comment["text"]


def search(db, query="", status=None, days=None, limit=10):
    words = normalized(query).split()
    docs = sources(db)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds") if days else ""
    hits = {}
    if words:
        for code, doc in docs.items():
            if not status and doc.get("indexed", "") < since:
                continue
            for kind, item, t, text in fragments(doc):
                line = normalized(text)
                if all(w in line for w in words):
                    pos = max(0, line.find(words[0]) - 75)
                    hits[code] = dict(url=doc["url"], kind=kind, item=item, second=t,
                                      text=text[pos:pos + 280])
                    break
    found, related = [], []
    for card in cards(db, docs):
        if status == "open" and card["status"] not in ("saved", "planned"):
            continue
        if status and status != "open" and card["status"] != status:
            continue
        if card["created"] < since:
            continue
        text = normalized(" ".join([card["id"], *(card[k] for k in FIELDS),
                                    *(r["code"] for r in card["refs"]),
                                    *(d["reason"] for d in card["decisions"])]))
        if all(w in text for w in words):
            found.append(card)
        elif any(r["code"] in hits for r in card["refs"]):
            related.append(card)
    found.extend(related)
    if status:
        allowed = {r["code"] for card in found for r in card["refs"]}
        hits = {k: v for k, v in hits.items() if k in allowed}
    return {"ideas": found[:limit], "ideas_found": len(found),
            "matches": list(hits.values())[:limit], "sources_found": len(hits)}


def render(db, root):
    docs = sources(db)
    home = inside(root, root / "InstaSee-output" / "library")
    payload = {"project": settings(db), "ideas": cards(db, docs), "sources": len(docs)}
    template = Path(__file__).with_name("library.html").read_text(encoding="utf-8")
    page = template.replace("/*DATA*/", encode(payload).replace("<", "\\u003c"))
    with tempfile.NamedTemporaryFile("w", dir=home, encoding="utf-8", delete=False) as file:
        file.write(page)
    target = home / "index.html"
    Path(file.name).replace(target)
    return {"sources": len(docs), "ideas": len(payload["ideas"]), "library": str(target)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("sync", "context", "render"):
        sub.add_parser(action)
    sub.add_parser("apply").add_argument("file", type=Path)
    choice = sub.add_parser("decide")
    choice.add_argument("id")
    choice.add_argument("status", choices=STATES)
    choice.add_argument("--reason", required=True)
    find = sub.add_parser("search")
    find.add_argument("query", nargs="?", default="")
    find.add_argument("--status", choices=(*STATES, "open"))
    find.add_argument("--days", type=int)
    find.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    root = Path.cwd().resolve()
    try:
        with closing(connect(root)) as db, db:
            if args.action == "context":
                result = {"project": settings(db), "ideas": [
                    {k: c[k] for k in ("id", "title", "score", "status")} |
                    {"last": (c["decisions"] or [None])[-1]} for c in cards(db, sources(db))]}
            elif args.action == "search":
                if args.limit < 1 or (args.days is not None and not 1 <= args.days <= 36500):
                    raise ValueError("Choose a positive limit and 1 to 36500 days")
                result = search(db, args.query, args.status, args.days, args.limit)
            else:
                result = {}
                if args.action == "sync":
                    result = sync(db, root)
                elif args.action == "apply":
                    file = inside(root / "InstaSee-output", args.file)
                    result = apply(db, read_json(file))
                elif args.action == "decide":
                    result = decide(db, args.id, args.status, args.reason)
                result.update(render(db, root))
        print(encode(result))
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
