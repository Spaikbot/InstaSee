"""Install helpers in a dedicated per-user virtual environment."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import venv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--speech", action="store_true", help="Add local speech recognition")
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        parser.error("Use Python 3.11 or newer (3.12 recommended)")
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            parser.error(f"Install {tool} on PATH and retry")
    root = Path(__file__).resolve().parents[1]
    env = Path.home() / ".cache" / "instasee" / "venv"
    python = env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not python.is_file():
        venv.create(env, with_pip=True)
    reqs = ["-r", str(root / "requirements.txt")]
    if args.speech:
        reqs.extend(["-r", str(root / "requirements-speech.txt")])
    subprocess.run([str(python), "-I", "-m", "pip", "install", "--disable-pip-version-check",
                    "--upgrade", *reqs], check=True)
    print(python)


if __name__ == "__main__":
    main()
