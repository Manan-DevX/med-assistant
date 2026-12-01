"""Idempotent model downloader for the robot (face detection/recognition + Vosk wake word).

Skips anything already present. Run from backend/:  .venv/Scripts/python download_models.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

MODELS = Path(__file__).resolve().parent / "models"

FILES = {
    "face_detection_yunet_2023mar.onnx": "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "face_recognition_sface_2021dec.onnx": "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}
VOSK = {
    "vosk-model-small-en-in-0.4": "https://alphacephei.com/vosk/models/vosk-model-small-en-in-0.4.zip",
    "vosk-model-small-en-us-0.15": "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip",
}


def _download(url: str, dest: Path) -> None:
    print(f"  downloading {url}")
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=60) as resp, open(tmp, "wb") as fh:
        shutil.copyfileobj(resp, fh)
    tmp.replace(dest)


def main() -> int:
    MODELS.mkdir(parents=True, exist_ok=True)
    failures = 0
    for name, url in FILES.items():
        dest = MODELS / name
        if dest.exists() and dest.stat().st_size > 0:
            print(f"ok      {name}")
            continue
        try:
            _download(url, dest)
            print(f"fetched {name}")
        except Exception as exc:
            failures += 1
            print(f"FAILED  {name}: {exc}")
    for name, url in VOSK.items():
        dest = MODELS / name
        if (dest / "am" / "final.mdl").exists():
            print(f"ok      {name}")
            continue
        try:
            with tempfile.TemporaryDirectory() as td:
                zpath = Path(td) / f"{name}.zip"
                _download(url, zpath)
                with zipfile.ZipFile(zpath) as zf:
                    zf.extractall(MODELS)
            print(f"fetched {name}")
        except Exception as exc:
            failures += 1
            print(f"FAILED  {name}: {exc}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
