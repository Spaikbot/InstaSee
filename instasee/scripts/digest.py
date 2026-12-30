"""Make the evidence from a long run readable in batches, without new network calls."""
import argparse
import csv
import json
from pathlib import Path
import re
import unicodedata


def read(path):
    return Path(path).read_text(encoding="utf-8-sig")


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def reactions(discussion):
    # Group repeated replies, retaining frequency, speaker and the original wording.
    groups = {}
    for row in discussion.get("comments", []):
        key = (row["creator"], normalized(row["text"]).strip(" .!"))
        if key in groups:
            groups[key]["count"] += 1
            continue
        text = row["text"]
        if row["creator"]:
            kind = "creator"
        elif not re.search(r"\w", text.replace("[…]", "")):
            kind = "reaction"
        elif "?" in text or re.match(r"^(как|где|почему|зачем|когда|сколько|how|where|why)\b", key[1]):
            kind = "possible_question"
        elif len(key[1].split()) == 1:
            kind = "short"
        else:
            kind = "viewer"
        groups[key] = {"kind": kind, "count": 1, "text": text}
    return list(groups.values())


def evidence(item, root):
    def local(field):
        path = Path(item[field]).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Evidence must be within its own post directory")
        return path

    result = {"item": item["index"], "type": item.get("type"), "duration": item.get("seconds")}
    if "error" in item:
        return {**result, "error": item["error"]}
    if "transcript" in item:
        result["speech"] = [[s["start"], s["text"]] for s in
                            json.loads(read(local("transcript")))["segments"]]
    if "ocr" in item:
        stamps = {}
        if "visuals" in item:
            csv_file = local("visuals") / "timestamps.csv"
            stamps = {r["file"]: float(r["seconds"]) for r in csv.DictReader(read(csv_file).splitlines())}
        seen, screen = set(), []
        for frame in json.loads(read(local("ocr")))["frames"]:
            lines = []
            for line in frame["text"].splitlines():
                key = normalized(line)
                if key and key not in seen:
                    lines.append(line)
                    seen.add(key)
            if lines:
                screen.append([stamps.get(frame["file"]), " | ".join(lines)])
        result["screen"] = screen
    return result


def digest(index, terms=()):
    index = Path(index).resolve()
    data = json.loads(read(index))
    records = []
    for n, row in enumerate(data["reels"], 1):
        entry = {"number": n, **row}
        records.append(entry)
        if not row.get("manifest"):
            continue
        path = (index.parent / row["manifest"]).resolve()
        if not path.is_relative_to(index.parent):
            raise ValueError("Invalid manifest location")
        post = json.loads(read(path))
        discussion = post.get("discussion", {})
        entry.update(caption=post.get("caption"), received=discussion.get("received", 0),
                     reported=discussion.get("reported"), discussion=reactions(discussion),
                     media=[evidence(i, path.parent) for i in post["items"]])
        content = normalized(" ".join([entry["caption"] or ""] +
                             [text for item in entry["media"] for field in ("speech", "screen")
                              for _, text in item.get(field, [])]))
        audience = normalized(" ".join(c["text"] for c in entry["discussion"]
                                      if c["kind"] in ("viewer", "possible_question")))
        entry["content_matches"] = [t for t in terms if normalized(t) in content]
        entry["viewer_matches"] = [t for t in terms if normalized(t) in audience]
    return records


def export(index, terms=()):
    index = Path(index)
    records = digest(index, terms)
    with (index.parent / "evidence.jsonl").open("w", encoding="utf-8") as file:
        for entry in records:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
    # This is a reading order only. It never excludes a clip or infers sentiment.
    ordered = sorted(records, key=lambda e: (
        len(e.get("content_matches", [])), len(e.get("viewer_matches", []))), reverse=True)
    compact = [{k: v for k, v in e.items() if k not in ("media", "discussion")} for e in ordered]
    (index.parent / "overview.json").write_text(json.dumps(compact, indent=2, ensure_ascii=False),
                                                encoding="utf-8")
    print(json.dumps({"clips": len(records), "comments_seen": sum(e.get("received", 0) for e in records),
                      "folder": str(index.parent)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=Path)
    parser.add_argument("--terms", nargs="+", default=[])
    args = parser.parse_args()
    export(args.index, list(dict.fromkeys(t for t in args.terms if t.strip())))
