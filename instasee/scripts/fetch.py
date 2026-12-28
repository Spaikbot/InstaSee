"""Fetch one selected public Reel, without browser cookies or account access."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit


def canonical(link):
    p = urlsplit(link.strip())
    if p.scheme != "https" or p.netloc.lower() not in {
        "instagram.com", "www.instagram.com", "m.instagram.com"
    }:
        raise ValueError("Expected an https://www.instagram.com/ link")
    match = re.fullmatch(
        r"/(?:(?!share/)[A-Za-z0-9._]{1,30}/)?(reels?|p|tv)/([A-Za-z0-9_-]{5,32})/?",
        p.path,
    )
    if not match or match[2] == "audio":
        raise ValueError("Use the direct Reel or post link after resolving any share link")
    kind, code = match.groups()
    return f"https://www.instagram.com/{kind}/{code}/", code


def probe(path):
    data = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries",
        "stream=codec_type:format=duration", "-of", "json", str(path)
    ]))
    kinds = {s["codec_type"] for s in data["streams"]}
    if "video" not in kinds or float(data["format"].get("duration", 0)) <= 0:
        raise ValueError("No usable video stream")
    return {"file": str(path), "seconds": float(data["format"]["duration"]),
            "has_audio": "audio" in kinds}


def fetch(link, speech=False):
    url, code = canonical(link)
    dest = Path.cwd() / "InstaSee-output" / code
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / ("spoken.mp4" if speech else "visual.mp4")
    if out.exists():
        return probe(out)
    with TemporaryDirectory(dir=dest) as work:
        video = "bestvideo[ext=mp4][acodec=none]"
        formats = f"{video}+bestaudio[ext=m4a]/best[ext=mp4]/{video}" if speech else video
        subprocess.run([
            sys.executable, "-B", "-P", "-m", "yt_dlp", "--ignore-config",
            "--no-plugin-dirs", "--no-cache-dir", "--no-playlist", "--playlist-items", "1",
            "--socket-timeout", "18", "--retries", "1", "--extractor-retries", "1",
            "--no-overwrites", "--no-progress", "--no-mtime",
            "--merge-output-format", "mp4", "-f", formats, "-o", "clip.%(ext)s", "--", url
        ], cwd=work, check=True, timeout=240)
        clip = Path(work) / "clip.mp4"
        meta = probe(clip)
        if speech and not meta["has_audio"]:
            out = dest / "visual.mp4"
        if not out.exists():
            clip.rename(out)
    return probe(out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("link")
    parser.add_argument("--speech", action="store_true",
                        help="Include the original spoken track of a speech video")
    args = parser.parse_args()
    try:
        print(json.dumps(fetch(args.link, args.speech), ensure_ascii=False))
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
