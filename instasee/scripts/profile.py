"""Review the Reels grid visible to the user. Save progress after each clip."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit

from yt_dlp.utils import DownloadError
from yt_dlp.networking.exceptions import RequestError

if __package__:
    from .post import collect, prepare_media, request_failure, refresh
    from .history import history, previous, compare, manifest_path
    from .fetch import canonical
else:
    from post import collect, prepare_media, request_failure, refresh
    from history import history, previous, compare, manifest_path
    from fetch import canonical


def username(link):
    p = urlsplit(link.strip())
    m = re.fullmatch(r"/([A-Za-z0-9._]{1,30})(?:/reels)?/?", p.path)
    if (p.scheme != "https" or p.netloc.lower() not in ("instagram.com", "www.instagram.com", "m.instagram.com")
            or not m or m[1].lower() in {"p", "reel", "reels", "tv", "explore", "accounts",
                                         "direct", "stories", "share", "audio", ".", ".."}):
        raise ValueError("Expected an Instagram profile or its Reels tab")
    return m[1].lower()


def grid_links(owner, lines, limit):
    if not 1 <= limit <= 50:
        raise ValueError("Choose 1 to 50 Reels")
    selected = {}
    for line in lines:
        link = line.strip()
        if not link:
            continue
        if link.startswith("/"):
            link = "https://www.instagram.com" + link
        _, code = canonical(link)
        parts = urlsplit(link).path.strip("/").split("/")
        if parts[-2] not in ("reel", "reels") or (len(parts) == 3 and parts[0].lower() != owner):
            raise ValueError("Use only Reel links from the selected profile")
        selected[code] = f"https://www.instagram.com/reel/{code}/"
        if len(selected) == limit:
            break
    if not selected:
        raise ValueError("No visible Reels in the supplied grid")
    return list(selected.values())


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def analyze(path):
    post = json.loads(path.read_text(encoding="utf-8"))
    prepare_media(path, post)
    return "partial" if any(k.endswith("error") for i in post["items"] for k in i) else "prepared"


def run(owner, links, folder, speech, limit, refresh_media=False):
    folder = folder.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "profile.json"
    if not path.exists() and any(p.name not in {"links.txt", ".gitignore"} for p in folder.iterdir()):
        raise ValueError("Use a new folder for the batch, separate from project files.")
    if not (folder / ".gitignore").exists():
        with (folder / ".gitignore").open("x", encoding="utf-8") as file:
            file.write("*\n")
    batch = {"owner": owner, "limit": limit, "speech": speech, "started_ns": time.time_ns(),
             "refresh_media": refresh_media,
             "reels": [{"url": link, "status": "pending"} for link in links]}
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
        if (saved["owner"] != owner or saved["speech"] != speech or
                saved.get("refresh_media", False) != refresh_media or
                [r["url"] for r in saved["reels"]] != links):
            raise ValueError("Different input. Choose a new output directory.")
        batch = saved
        batch.setdefault("started_ns", path.stat().st_mtime_ns)
        batch["limit"] = limit
    runs = history(folder, batch)
    save(path, batch)
    jobs = []
    def update(wait=False):
        for job, row in list(jobs):
            if wait or job.done():
                try:
                    row["status"] = job.result()
                except (ValueError, OSError, KeyError):
                    row["status"] = "processing_failed"
                jobs.remove((job, row))
                save(path, batch)
    failures = 0
    with ThreadPoolExecutor(max_workers=1) as pool:
        for i, row in enumerate(batch["reels"], 1):
            update()
            if row["status"] == "prepared" and row.get("manifest"):
                if manifest_path(folder, row).is_file():
                    continue
            for key in ("manifest", "source_run", "snapshot"):
                row.pop(key, None)
            print(f"{i}/{len(links)} {row['url']}", flush=True)
            try:
                cached = None if refresh_media else previous(runs, row["url"], owner, speech)
                if cached:
                    original, _, _ = cached
                    snapshot = refresh(row["url"], owner)
                    if snapshot["count"] != 1:
                        raise ValueError("Unexpected media count")
                    source = original.parent.parent
                    row.update(source_run=source.name, manifest=original.relative_to(source).as_posix(),
                               snapshot=snapshot, status="prepared")
                else:
                    manifest, post = collect(row["url"], speech, owner=owner, output=folder)
                    row.update(manifest=manifest.relative_to(folder).as_posix(), status="downloaded")
                    error = next((r.get("error") for r in post["items"] if r.get("error")), None)
                    if error:
                        row["status"] = error
                    else:
                        jobs.append((pool.submit(analyze, manifest), row))
            except (OSError, RequestError, ValueError, DownloadError) as exc:
                row["status"] = request_failure(exc) or (
                    "other_owner" if str(exc) == "PROFILE_MISMATCH" else "unavailable")
            save(path, batch)
            failures = 0 if row["status"] in ("downloaded", "prepared") else failures + 1
            if failures >= 3 or row["status"] in (
                    "DNS_LOOKUP_FAILED", "NETWORK_CONNECTION_FAILED", "rate_limited", "GUEST_ACCESS_LIMITED"):
                break
            if i < len(links):
                time.sleep(1)
        update(True)
    statuses = [r["status"] for r in batch["reels"]]
    changes = compare(folder, batch, runs)
    save(folder / "changes.json", changes)
    summary = {"index": str(path), "found": len(links), "prepared": statuses.count("prepared"),
               "pending": statuses.count("pending"), "baseline": changes["baseline"],
               "reused": changes["reused"], "first_seen": len(changes["first_seen"]),
               "changed": len(changes["changed"])}
    if "rate_limited" in statuses:
        summary["rate_limited"] = True
    if "GUEST_ACCESS_LIMITED" in statuses:
        summary["guest_access_limited"] = True
    for status in statuses:
        if status in ("DNS_LOOKUP_FAILED", "NETWORK_CONNECTION_FAILED"):
            summary["error"] = status
    print(json.dumps(summary))
    return 75 if "error" in summary else (2 if summary["prepared"] < len(links) else 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile")
    parser.add_argument("--links", type=Path, required=True, help="Visible grid links, one per line")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--speech", action="store_true", help="For a selection of spoken clips")
    parser.add_argument("--refresh-media", action="store_true", help="Reprocess even previously seen media")
    args = parser.parse_args()
    try:
        owner = username(args.profile)
        links = grid_links(owner, args.links.read_text(encoding="utf-8-sig").splitlines(), args.limit)
        return run(owner, links, args.output, args.speech, args.limit, args.refresh_media)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
