"""Export an evenly spaced overview or selected moments, keeping source timestamps."""
import argparse
import csv
import json
import math
from pathlib import Path
import re
import subprocess
from zipfile import ZipFile

from PIL import Image, ImageDraw, ImageFont


def stamp(seconds):
    mins, ms = divmod(round(seconds * 1000), 60000)
    return f"{mins:02}:{ms // 1000:02}.{ms % 1000:03}"


def font(size):
    for face in ("consolab.ttf", "DejaVuSansMono.ttf"):
        try:
            return ImageFont.truetype(face, size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


def contact_sheet(rows, dest, duration):
    with Image.open(rows[0][0]) as first:
        width = 294 if first.height > first.width else 408
        height = round(width * first.height / first.width)
    cols = min(len(rows), 4 if width == 294 else 3)
    gap, head, bar = 16, 74, 42
    w = gap + (width + gap) * cols
    h = head + math.ceil(len(rows) / cols) * (height + bar + gap)
    board = Image.new("RGB", (w, h), "#111419")
    pen = ImageDraw.Draw(board)
    pen.text((gap, 21), "InstaSee", font=font(28), fill="#ddfc72")
    pen.text((w-gap, 27), stamp(duration), font=font(18), anchor="ra", fill="#cbd3df")
    for i, (file, pts, number) in enumerate(rows):
        x = gap + i % cols * (width + gap)
        y = head + i // cols * (height + bar + gap)
        with Image.open(file) as frame:
            board.paste(frame.resize((width, height), Image.Resampling.LANCZOS), (x, y))
        y += height
        pen.rectangle((x, y, x+width-1, y+bar-1), fill="#222831")
        pen.text((x+12, y+10), f"{number:02}", font=font(18), fill="#ddfc72")
        pen.text((x+width-12, y+10), stamp(pts), font=font(18), anchor="ra", fill="white")
    board.save(dest, quality=93, subsampling=0)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("video", type=Path)
    parser.add_argument("output", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--times", type=float, nargs="+")
    group.add_argument("--every", type=float)
    group.add_argument("--review", action="store_true",
                       help="Sample throughout the clip and at scene changes, without creating an archive")
    args = parser.parse_args()
    video = args.video.resolve(strict=True)
    info = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=duration:format=duration", "-of", "json", str(video)
    ])
    meta = json.loads(info)
    duration = float(meta["streams"][0].get("duration") or meta["format"]["duration"])
    if args.times:
        times = sorted(set(args.times))
        if not all(0 <= t < duration for t in times):
            parser.error("Choose seconds inside the video")
        # Ignore floating point noise at exact frame boundaries.
        expr = "+".join(f"gte(t+1e-8,{t})*lt(prev_pts*TB+1e-8,{t})" for t in times)
        expr = f"if(isnan(prev_pts),gte(t+1e-8,{times[0]}),{expr})"
    elif args.review:
        # Inspect every decoded frame for cuts, retain at least one sample per second.
        expr = ("isnan(prev_selected_t)+gte(t-prev_selected_t,0.99999)"
                "+gt(scene,0.12)*gte(t-prev_selected_t,0.12)"
                f"+gte(t,{max(0,duration-0.1)})*lt(prev_selected_t,{max(0,duration-0.1)})")
    else:
        step = args.every if args.every is not None else duration / 12
        if not math.isfinite(step) or step <= 0:
            parser.error("Interval must be positive")
        expr = f"isnan(prev_selected_t)+gte(t+1e-8,selected_n*{step})"
    dest = args.output.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    scale = ",scale=720:1280:force_original_aspect_ratio=decrease" if args.review else ""
    result = subprocess.run([
        "ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", str(video),
        "-an", "-vf", f"setpts=PTS-STARTPTS,select='{expr}',showinfo{scale}",
        "-fps_mode", "vfr", "-q:v", "2", "frame-%05d.jpg"
    ], cwd=dest, stderr=subprocess.PIPE, text=True, errors="replace")
    if result.returncode:
        raise SystemExit(result.stderr[-1200:])
    pts = re.findall(r"\bpts_time:\s*([0-9.eE+-]+)", result.stderr)
    files = sorted(dest.glob("frame-*.jpg"))
    if not files or len(files) != len(pts):
        raise SystemExit("Unable to match video frames and timestamps")
    rows = [(file, float(t), i) for i, (file, t) in enumerate(zip(files, pts), 1)]
    with (dest / "timestamps.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["file", "time", "seconds"])
        writer.writerows((file.name, stamp(t), t) for file, t, _ in rows)
    for i in range(0, len(rows), 12):
        contact_sheet(rows[i:i+12], dest / f"sheet-{1 + i//12:02}.jpg", duration)
    if not args.review:
        with ZipFile(dest / "frames.zip", "x") as archive:
            for file in files + [dest / "timestamps.csv"]:
                archive.write(file, file.name)
    print(f"{len(files)} frames, {stamp(duration)} duration, output: {dest}")
    if args.times and len(files) != len(times):
        print("Some requested times share one frame or fall after the last frame. Check timestamps.csv.")


if __name__ == "__main__":
    main()
