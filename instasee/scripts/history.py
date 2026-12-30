"""Local, project-scoped history of guest-visible profile samples."""
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import unicodedata


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def manifest_path(folder, row):
    """Reuse only an original post inside this project's output directory."""
    root = folder
    if row.get("source_run"):
        root = (folder.parent / row["source_run"]).resolve()
        if (folder.parent.name != "InstaSee-output" or root.parent != folder.parent
                or root.name != row["source_run"]):
            raise ValueError("Invalid media source")
    path = (root / row["manifest"]).resolve()
    if path.name != "post.json" or path.parent.parent != root:
        raise ValueError("Invalid manifest location")
    return path


def load_post(folder, row):
    path = manifest_path(folder, row)
    post = read_json(path)
    if row.get("source_run"):
        if post["url"] != row["url"] or row["snapshot"]["url"] != row["url"]:
            raise ValueError("Mismatched cache record")
        post.update(row["snapshot"])
    return path, post


def usable(path, post, speech):
    if len(post["items"]) != 1:
        return False
    item = post["items"][0]
    if item.get("type") != "video" or (speech and not item.get("has_audio")):
        return False
    files = [Path(item["file"]), Path(item["visuals"]) / "timestamps.csv"]
    if speech:
        files.append(Path(item["transcript"]))
    if item.get("ocr"):
        files.append(Path(item["ocr"]))
    return all(f.resolve().is_relative_to(path.parent) and f.is_file() and f.stat().st_size
               for f in files)


def history(folder, batch):
    """Read sibling indexes newest first. Old runs without a timestamp use file mtime."""
    if folder.parent.name != "InstaSee-output":
        return []
    found = []
    for path in folder.parent.glob("*/profile.json"):
        try:
            if path.parent == folder or path.resolve() != path:
                continue
            data = read_json(path)
            stamp = data.get("started_ns", path.stat().st_mtime_ns)
            if (data["owner"] != batch["owner"] or data["speech"] != batch["speech"]
                    or stamp >= batch["started_ns"]):
                continue
            rows = {r["url"]: r for r in data["reels"]}
            if not all("status" in r for r in rows.values()) or not any(
                    r["status"] == "prepared" for r in rows.values()):
                continue
            found.append((stamp, path.parent, rows))
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            continue
    return sorted(found, reverse=True)


def previous(runs, url, owner, speech, *, need_media=True):
    for _, folder, rows in runs:
        row = rows.get(url)
        if not row or row.get("status") != "prepared":
            continue
        try:
            path, post = load_post(folder, row)
            if (post["url"] == url and post["author"].casefold() == owner
                    and (not need_media or usable(path, post, speech))):
                return path, post, folder.name
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            continue
    return None


def preview(discussion):
    counts, examples = Counter(), {}
    for c in discussion.get("comments", []):
        text = " ".join(unicodedata.normalize("NFKC", c["text"]).casefold().split())
        key = (c["creator"], text)
        counts[key] += 1
        examples[key] = c["text"]
    return counts, examples


def difference(old, new):
    before, after = old.get("discussion", {}), new.get("discussion", {})
    left, right = before.get("reported"), after.get("reported")
    old_counts, _ = preview(before)
    new_counts, examples = preview(after)
    comparable = all(d.get("comments") or d.get("reported") == 0 for d in (before, after))
    added = [{"text": examples[k], "creator": k[0], "count": n}
             for k, n in (new_counts - old_counts).items()] if comparable else []
    captions = [old.get("caption"), new.get("caption")]
    changed = captions[0] != captions[1] if all(captions) else None
    return {"caption_changed": changed, "captions": captions if changed else None,
            "reported": [left, right], "received": [sum(old_counts.values()), sum(new_counts.values())],
            "count_delta": right - left if isinstance(left, int) and isinstance(right, int) else None,
            "preview_changed": old_counts != new_counts if comparable else None,
            "newly_visible": added,
            "no_longer_visible_count": sum((old_counts - new_counts).values()) if comparable else None}


def timestamp(ns):
    return datetime.fromtimestamp(ns / 1e9, timezone.utc).isoformat(timespec="seconds")


def compare(folder, batch, runs):
    # A failed or interrupted refresh must not replace the last full grid.
    baseline = next(((stamp, f, rows) for stamp, f, rows in runs
                     if all(r["status"] == "prepared" for r in rows.values())), None)
    stamp, base, grid = baseline or (None, None, {})
    urls = [r["url"] for r in batch["reels"]]
    report = {"owner": batch["owner"], "baseline": base.name if base else None,
              "started_at": timestamp(batch["started_ns"]), "baseline_at": timestamp(stamp) if base else None,
              "requested_limit": batch["limit"], "sample_size": len(urls),
              "previous_size": len(grid), "first_seen": [], "returning": [],
              "outside_sample": [u for u in grid if u not in urls],
              "changed": [], "unchanged": [], "unverified": [], "incomplete": [],
              "reused": sum(bool(r.get("source_run")) for r in batch["reels"])}
    for row in batch["reels"]:
        url = row["url"]
        if not any(rows.get(url, {}).get("status") == "prepared" for _, _, rows in runs):
            report["first_seen"].append(url)
        elif base and url not in grid:
            report["returning"].append(url)
        if row["status"] != "prepared":
            report["unverified"].append({"url": url, "reason": row["status"]})
            continue
        prior = previous(runs, url, batch["owner"], batch["speech"], need_media=False)
        if not prior:
            if url not in report["first_seen"]:
                report["unverified"].append({"url": url, "reason": "missing_previous_material"})
            continue
        _, old, source = prior
        _, new = load_post(folder, row)
        diff = difference(old, new)
        if diff["preview_changed"] is None or diff["count_delta"] is None or (
                diff["caption_changed"] is None and old.get("caption") != new.get("caption")):
            report["incomplete"].append(url)
        if diff["caption_changed"] or diff["count_delta"] or diff["preview_changed"]:
            report["changed"].append({"url": url, "compared_to": source, **diff})
        elif url not in report["incomplete"]:
            report["unchanged"].append(url)
    return report
