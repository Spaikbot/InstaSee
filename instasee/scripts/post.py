"""Collect a single public Instagram post and an ordered inventory for the chat."""
import argparse
from io import BytesIO
import json
import re
from pathlib import Path
import subprocess
import sys
from tempfile import mkdtemp
from urllib.parse import urlsplit

from PIL import Image, ImageOps
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError
from yt_dlp.networking.exceptions import RequestError

if __package__:
    from .fetch import canonical, guest_limited, network_error, probe
else:
    from fetch import canonical, guest_limited, network_error, probe


def request_failure(error):
    if re.search(r"\bHTTP(?: Error)?[ :]+429\b|too many requests", str(error), re.I):
        return "rate_limited"
    return network_error(error) or ("GUEST_ACCESS_LIMITED" if guest_limited(error) else None)


class Log:
    def debug(self, message):
        pass

    def warning(self, message):
        self.failure = request_failure(message) or self.failure

    def error(self, message):
        self.failure = request_failure(message) or self.failure

    failure = None


def image_url(url):
    p = urlsplit(url)
    return (p.scheme == "https" and not p.username and not p.password
            and p.port in (None, 443) and (p.hostname or "").endswith(
                (".cdninstagram.com", ".fbcdn.net", ".instagram.com")))


def photo(ydl, item, folder):
    # Instagram supplies multiple resolutions of the same slide. Retain one.
    for candidate in reversed(item.get("thumbnails") or []):
        url = candidate.get("url") or ""
        if not image_url(url):
            continue
        try:
            with ydl.urlopen(url) as response:
                data = response.read(24 * 1024 * 1024 + 1)
            if len(data) > 24 * 1024 * 1024:
                continue
            with Image.open(BytesIO(data)) as img:
                frame = ImageOps.exif_transpose(img).convert("RGB")
                path = folder / "image.jpg"
                frame.save(path, quality=96, subsampling=0)
                return {"file": str(path), "width": frame.width, "height": frame.height}
        except (OSError, RequestError, ValueError) as error:
            if request_failure(error):
                raise
    raise ValueError("No readable image")


def review(record, folder):
    source = record["file"]
    scripts = Path(__file__).resolve().parent
    tasks = [("visuals", "frames.py", "screen", ["--review"])]
    if record["has_audio"]:
        tasks.append(("transcript", "transcribe.py", "speech.json", []))
    for key, script, name, args in tasks:
        target = folder / name
        result = subprocess.run([sys.executable, "-B", str(scripts / script),
                                 source, str(target), *args])
        if result.returncode:
            record[key + "_error"] = result.returncode
        else:
            record[key] = str(target)


def screen_text(record, folder, caption):
    """Provide optional OCR hints. Inspect the images even if OCR succeeds."""
    if sys.platform != "win32":
        return
    source = record.get("visuals") if record["type"] == "video" else folder
    if not source:
        return
    language = "ru" if any("а" <= c <= "я" for c in (caption or "").lower()) else "en"
    if record.get("transcript"):
        language = json.loads(Path(record["transcript"]).read_text(encoding="utf-8")).get("language") or language
    target = folder / "ocr.json"
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-File",
                        str(Path(__file__).with_name("ocr.ps1").resolve()),
                        "-Folder", str(source), "-OutputFile", str(target), "-Language", language],
                       check=True, timeout=300)
        record["ocr"] = str(target)
    except (OSError, subprocess.SubprocessError):
        record["ocr_status"] = "Read the images directly"


def discussion(raw, entries):
    """Keep the public preview once per post. Never copy account IDs or profiles."""
    comments = raw.get("comments") or next(
        (e["comments"] for e in entries if e and e.get("comments")), [])
    total = raw.get("comment_count")
    owner = (raw.get("channel") or "").casefold()
    seen, rows = set(), []
    for comment in comments:
        if not isinstance(comment, dict):
            continue
        text = " ".join((comment.get("text") or "").split())
        key = comment.get("id") or (comment.get("author"), text)
        if not text or key in seen:
            continue
        seen.add(key)
        text = re.sub(r"(?i)https?://\S+|[\w.+-]*@[\w.-]+|\+?\d[\d ()-]{8,}\d", "[…]", text)
        rows.append({"text": text, "creator": bool(owner and owner == (comment.get("author") or "").casefold()),
                     "likes": comment.get("like_count")})
    return {"reported": total, "received": len(rows),
            "status": "preview" if rows else ("none_reported" if total == 0 else "unavailable"),
            "comments": rows}


def prepare_media(manifest, post):
    for record in post["items"]:
        if "file" in record:
            dest = Path(record["file"]).parent
            if record["type"] == "video":
                review(record, dest)
            screen_text(record, dest, post["caption"])
            manifest.write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")


def client(log, speech=False, owner=None):
    video = "bestvideo[ext=mp4][acodec=none]"
    if owner:
        video = "bestvideo[ext=mp4][acodec=none][height<=1280]"
    options = dict(quiet=True, logger=log, cachedir=False, socket_timeout=18,
                   cookiefile=None, cookiesfrombrowser=None, usenetrc=False,
                   retries=1, extractor_retries=1, ignore_no_formats_error=True,
                   merge_output_format="mp4", noprogress=True, updatetime=False,
                   format=f"{video}+bestaudio[ext=m4a]/best[ext=mp4]/{video}" if speech else video)
    return YoutubeDL(options)


def extract(ydl, url, owner):
    raw = ydl.extract_info(url, download=False, process=False)
    if not raw:
        raise ValueError("Instagram returned no post data")
    if owner and (raw.get("channel") or "").casefold() != owner.casefold():
        raise ValueError("PROFILE_MISMATCH")
    entries = list(raw["entries"]) if raw.get("_type") == "playlist" else [raw]
    if not entries:
        raise ValueError("No post items returned")
    return {"url": url, "author": raw.get("channel"),
            "caption": raw.get("description") or next(
                (i["description"] for i in entries if i and i.get("description")), None),
            "discussion": discussion(raw, entries), "count": len(entries)}, entries


def refresh(link, owner):
    """Recheck the public preview without fetching video or audio."""
    url, _ = canonical(link)
    with client(Log(), owner=owner) as ydl:
        snapshot, _ = extract(ydl, url, owner)
        return snapshot


def collect(link, speech=False, prepare=False, *, owner=None, output=None):
    url, code = canonical(link)
    log = Log()
    with client(log, speech, owner) as ydl:
        post, entries = extract(ydl, url, owner)
        base = output or Path.cwd() / "InstaSee-output"
        base.mkdir(exist_ok=True)
        ignore = base / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8")
        folder = Path(mkdtemp(prefix=code + "-", dir=base))
        manifest = folder / "post.json"
        post["items"] = []
        for number, item in enumerate(entries, 1):
            dest = folder / f"{number:02}"
            dest.mkdir()
            result = {"index": number}
            post["items"].append(result)
            log.failure = None
            try:
                if not item:
                    raise ValueError("Missing slide")
                if item.get("formats") or item.get("duration"):
                    result["type"] = "video"
                    # Process only the selected entry, never another post or feed.
                    ydl.params["outtmpl"]["default"] = str(dest).replace("%", "%%") + "/video.%(ext)s"
                    ydl.params["ignore_no_formats_error"] = False
                    ydl.process_video_result(item, download=True)
                    result.update(probe(dest / "video.mp4"))
                else:
                    result["type"] = "image"
                    result.update(photo(ydl, item, dest))
            except (DownloadError, RequestError, OSError, ValueError, subprocess.SubprocessError) as exc:
                result["error"] = request_failure(exc) or log.failure or "MEDIA_UNAVAILABLE"
            manifest.write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")
        if prepare:
            prepare_media(manifest, post)
        return manifest, post


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("link")
    parser.add_argument("--speech", action="store_true", help="Include spoken tracks")
    parser.add_argument("--review", action="store_true", help="Sample visuals and transcribe locally")
    args = parser.parse_args()
    try:
        path, post = collect(args.link, args.speech, args.review)
    except (DownloadError, RequestError, OSError, ValueError) as error:
        if failure := network_error(error):
            print(json.dumps({"error": failure}), file=sys.stderr)
            return 75
        print(json.dumps({"error": request_failure(error) or "POST_UNAVAILABLE"}), file=sys.stderr)
        return 1
    failures = [i["index"] for i in post["items"] if any(k.endswith("error") for k in i)]
    summary = {"manifest": str(path), "items": post["count"], "incomplete": failures}
    for item in post["items"]:
        if item.get("error") in ("DNS_LOOKUP_FAILED", "NETWORK_CONNECTION_FAILED"):
            summary["error"] = item["error"]
            break
    print(json.dumps(summary))
    return 75 if "error" in summary else (2 if failures else 0)


if __name__ == "__main__":
    sys.exit(main())
