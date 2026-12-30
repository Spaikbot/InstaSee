"""Fetch one selected public Reel, without browser cookies or account access."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit


class DNSFailure(Exception):
    """The downloader could not resolve a host in this execution environment."""


class ConnectionFailure(Exception):
    """Network connection failed before a response could be read."""


def is_dns_failure(error):
    return bool(re.search(
        r"could not resolve (?:host|proxy)|failed to resolve|getaddrinfo failed|"
        r"temporary failure in name resolution|name or service not known|"
        r"nodename nor servname provided|timeout while contacting DNS servers|"
        r"\b(?:EAI_AGAIN|ENOTFOUND|WSAHOST_NOT_FOUND)\b|\bcurl: \([56]\)",
        str(error), re.I))


def network_error(error):
    if is_dns_failure(error):
        return "DNS_LOOKUP_FAILED"
    if isinstance(error, (TimeoutError, ConnectionError)) or re.search(
            r"curl: \((?:7|28)\)|failed to connect|could not connect|connection refused|"
            r"(?:connect(?:ion)?|read) timed out|network is unreachable|proxyerror|"
            r"\b(?:ETIMEDOUT|ECONNREFUSED|ENETUNREACH)\b", str(error), re.I):
        return "NETWORK_CONNECTION_FAILED"
    return None


def guest_limited(error):
    return bool(re.search(
        r"\blog[ -]?in\b|\bsign[ -]?(?:in|up)\b|login_required|"
        r"authentication required|--cookies|--username|private (?:post|account|video)",
        str(error), re.I))


def run_downloader(command, work):
    result = subprocess.run(command, cwd=work, timeout=240, stderr=subprocess.PIPE,
                            text=True, errors="replace")
    if result.returncode:
        # A recoverable DNS warning may precede an unrelated terminal error.
        error = result.stderr.rsplit("ERROR:", 1)[-1]
        if is_dns_failure(error):
            raise DNSFailure("Host lookup failed. In a restricted Codex session request "
                             "network access for this command and retry once. "
                             "This does not establish that the Reel is private or missing.")
        if network_error(error):
            raise ConnectionFailure("Check whether this command has network access.")
    if result.stderr and guest_limited(result.stderr):
        # yt-dlp can suggest browser cookies even on an otherwise successful run.
        if result.returncode:
            print(json.dumps({"error": "GUEST_ACCESS_LIMITED"}), file=sys.stderr)
    elif result.stderr:
        sys.stderr.write(result.stderr)
    result.check_returncode()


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


def fetch(link, speech=False, check=False):
    url, code = canonical(link)
    dest = Path.cwd() / "InstaSee-output" / code
    out = dest / ("spoken.mp4" if speech else "visual.mp4")
    if not check and out.exists():
        return probe(out)
    if not check:
        dest.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=None if check else dest) as work:
        video = "bestvideo[ext=mp4][acodec=none]"
        formats = f"{video}+bestaudio[ext=m4a]/best[ext=mp4]/{video}" if speech else video
        command = [
            sys.executable, "-B", "-P", "-m", "yt_dlp", "--ignore-config",
            "--no-plugin-dirs", "--no-cache-dir", "--no-cookies", "--no-cookies-from-browser",
            "--no-playlist", "--playlist-items", "1",
            "--socket-timeout", "18", "--retries", "1", "--extractor-retries", "1",
            "--no-overwrites", "--no-progress", "--no-mtime",
            "--merge-output-format", "mp4", "-f", formats, "-o", "clip.%(ext)s"
        ]
        if check:
            command.append("--simulate")
        run_downloader([*command, "--", url], work)
        if check:
            return {"id": code, "metadata_accessible": True, "downloaded": False}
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
    parser.add_argument("--check", action="store_true",
                        help="Check live Instagram metadata and format selection, ignoring saved files")
    parser.add_argument("--speech", action="store_true",
                        help="Include the original spoken track of a speech video")
    args = parser.parse_args()
    try:
        print(json.dumps(fetch(args.link, args.speech, args.check), ensure_ascii=False))
    except DNSFailure as error:
        print(json.dumps({"error": "DNS_LOOKUP_FAILED", "message": str(error)}), file=sys.stderr)
        sys.exit(75)
    except ConnectionFailure as error:
        print(json.dumps({"error": "NETWORK_CONNECTION_FAILED", "message": str(error)}), file=sys.stderr)
        sys.exit(75)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
