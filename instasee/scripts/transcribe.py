"""Optional local speech recognition for a video or audio file."""
import argparse
import json
from pathlib import Path
import subprocess


def transcribe(media, output, model_name, language):
    from faster_whisper import WhisperModel
    import numpy as np

    pcm = subprocess.check_output([
        "ffmpeg", "-nostdin", "-v", "error", "-i", str(media),
        "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"
    ])
    if not pcm:
        raise ValueError("The file contains no usable audio samples")
    cache = Path.home() / ".cache" / "instasee" / "models"
    settings = dict(device="cpu", compute_type="int8", download_root=str(cache))
    try:
        model = WhisperModel(model_name, local_files_only=True, **settings)
    except FileNotFoundError:
        model = WhisperModel(model_name, **settings)
    segments, info = model.transcribe(
        np.frombuffer(pcm, dtype="<f4"), language=language, vad_filter=True, beam_size=3,
        condition_on_previous_text=False,
    )
    rows = [{"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip()}
            for s in segments if s.text.strip()]
    data = {"language": info.language if rows else None, "duration": info.duration,
            "model": model_name, "segments": rows}
    with output.open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"{len(rows)} speech segments, language: {data['language']}, file: {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("media", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--model", default="base", choices=("tiny", "base", "small", "medium"))
    parser.add_argument("--language", help="Optional language code, e.g. ru")
    args = parser.parse_args()
    if not args.media.is_file() or args.output.exists():
        parser.error("Provide an existing input file and a new output file")
    try:
        transcribe(args.media.resolve(), args.output.resolve(), args.model, args.language)
    except ImportError as e:
        parser.error(f"{e}. Install requirements-speech.txt in the active environment.")
    except (ValueError, subprocess.CalledProcessError, FileNotFoundError) as e:
        parser.error(str(e))


if __name__ == "__main__":
    main()
