"""Laptop-side vision: JPEG decode, rotate/mirror, YuNet face detection, SFace recognition,
motion cue, enrollment, annotated frame for MJPEG. Runs in its own worker thread with
latest-frame-wins semantics so the event loop never touches OpenCV.
"""

from __future__ import annotations

import collections
import datetime
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from app.config import BASE_DIR

log = logging.getLogger("app.robot.vision")

MODELS_DIR = BASE_DIR / "models"
YUNET_PATH = MODELS_DIR / "face_detection_yunet_2023mar.onnx"
SFACE_PATH = MODELS_DIR / "face_recognition_sface_2021dec.onnx"
FACES_DIR = Path(os.environ.get("ROBOT_FACES_DIR") or (BASE_DIR / "faces"))

VOTE_WINDOW = 7
VOTE_NEEDED = 3
SWITCH_VOTES_NEEDED = 6  # of the last 7 frames, to replace the person already recognized
UNKNOWN_FRAMES_TO_DROP = 40  # ~5 s at 8 fps of face-but-no-match before "With X" is dropped
MATCH_MIN_LEAD = 0.05  # best person must beat the runner-up by this much (cosine)
ENROLL_TARGET = 8
ENROLL_MIN = 5
ENROLL_SECONDS = 16.0
ENROLL_MAX_SIMILARITY = 0.93  # a new sample this close to one already taken adds nothing
MAX_SAMPLES_PER_PERSON = 60
LOOK_MIN_INTERVAL_S = 0.2  # ~5 Hz
LOOK_MIN_DELTA = 0.1
MOTION_THRESHOLD = 6.0  # mean abs diff (0..255) on the 32x24 grid


def normalize_name(name: str) -> str:
    name = " ".join((name or "").split())
    name = re.sub(r"[^\w .'-]", "", name, flags=re.UNICODE).strip()
    return name.title()[:40]


def safe_filename(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")
    return s or "person"


def _placeholder_jpeg(text: str = "No camera frame yet") -> bytes:
    img = np.full((240, 320, 3), 40, np.uint8)
    cv2.putText(img, text, (22, 125), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (200, 200, 200), 1, cv2.LINE_AA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return buf.tobytes() if ok else b""


PLACEHOLDER_JPEG = _placeholder_jpeg()


@dataclass
class EnrollSession:
    name: str
    deadline: float
    feats: list[np.ndarray] = field(default_factory=list)
    last_add: float = 0.0
    message: str = ""
    done: threading.Event = field(default_factory=threading.Event)


class FaceDB:
    """Enrollment store: faces/<safe>.npy (N x 128 float32) + faces.json metadata."""

    def __init__(self, directory: Path = FACES_DIR) -> None:
        self.dir = directory
        self.dir.mkdir(parents=True, exist_ok=True)
        self.meta_path = self.dir / "faces.json"
        self._lock = threading.Lock()
        self.meta: dict[str, dict] = {}
        self.embeddings: dict[str, np.ndarray] = {}
        self.load()

    def load(self) -> None:
        with self._lock:
            try:
                self.meta = json.loads(self.meta_path.read_text(encoding="utf-8")) if self.meta_path.exists() else {}
            except (OSError, ValueError):
                self.meta = {}
            self.embeddings = {}
            for name, info in list(self.meta.items()):
                path = self.dir / info.get("file", f"{safe_filename(name)}.npy")
                try:
                    arr = np.load(path).astype(np.float32)
                    self.embeddings[name] = self._unit(arr)
                except (OSError, ValueError):
                    self.meta.pop(name, None)

    @staticmethod
    def _unit(arr: np.ndarray) -> np.ndarray:
        arr = arr.reshape(-1, 128).astype(np.float32)
        return arr / np.maximum(np.linalg.norm(arr, axis=1, keepdims=True), 1e-9)

    def _save_meta(self) -> None:
        tmp = self.meta_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.meta, indent=2), encoding="utf-8")
        os.replace(tmp, self.meta_path)

    def add(self, name: str, feats: list[np.ndarray]) -> int:
        new = self._unit(np.stack([f.reshape(-1) for f in feats]))
        with self._lock:
            existing = self.embeddings.get(name)
            arr = new if existing is None else np.concatenate([existing, new])[-MAX_SAMPLES_PER_PERSON:]
            fname = f"{safe_filename(name)}.npy"
            np.save(self.dir / fname, arr)
            now = datetime.datetime.now().isoformat(timespec="seconds")
            info = self.meta.get(name) or {"created_at": now}
            info.update({"file": fname, "samples": int(arr.shape[0]), "updated_at": now})
            self.meta[name] = info
            self.embeddings[name] = arr
            self._save_meta()
            return int(arr.shape[0])

    def delete(self, name: str) -> bool:
        with self._lock:
            key = next((k for k in self.meta if k.lower() == name.lower()), None)
            if key is None:
                return False
            info = self.meta.pop(key)
            self.embeddings.pop(key, None)
            try:
                (self.dir / info.get("file", f"{safe_filename(key)}.npy")).unlink(missing_ok=True)
            except OSError:
                pass
            self._save_meta()
            return True

    def list(self) -> list[dict]:
        with self._lock:
            return [
                {"name": n, "samples": int(i.get("samples", 0)), "created_at": i.get("created_at")}
                for n, i in sorted(self.meta.items())
            ]

    def names(self) -> list[str]:
        with self._lock:
            return list(self.embeddings)

    def match(self, feat: np.ndarray) -> tuple[str | None, float]:
        best, best_score, _ = self.match_margin(feat)
        return best, best_score

    def match_margin(self, feat: np.ndarray) -> tuple[str | None, float, float]:
        """Best match, its score, and how far it is ahead of the next-best PERSON. A small lead
        means two enrolled people look alike in this frame, so the frame should not count."""
        f = feat.reshape(-1).astype(np.float32)
        f = f / max(float(np.linalg.norm(f)), 1e-9)
        scores: list[tuple[float, str]] = []
        with self._lock:
            for name, arr in self.embeddings.items():
                sims = np.sort(arr @ f)[::-1]
                # mean of the top 3 samples: one lucky sample must not decide who it is
                scores.append((float(np.mean(sims[: min(3, sims.size)])), name))
        if not scores:
            return None, -1.0, 0.0
        scores.sort(reverse=True)
        lead = scores[0][0] - scores[1][0] if len(scores) > 1 else 1.0
        return scores[0][1], scores[0][0], lead


class VisionWorker:
    def __init__(
        self,
        get_config: Callable[[], dict],
        send_look: Callable[[float], None],
        on_event: Callable[[str, dict], None],
    ) -> None:
        self._get_config = get_config
        self._send_look = send_look
        self._on_event = on_event
        self.faces = FaceDB()

        self._model_lock = threading.Lock()
        self._detector = None
        self._recognizer = None
        self.models_ok = False
        try:
            self._detector = cv2.FaceDetectorYN.create(str(YUNET_PATH), "", (320, 320), 0.8, 0.3, 50)
            self._recognizer = cv2.FaceRecognizerSF.create(str(SFACE_PATH), "")
            self.models_ok = True
        except cv2.error as exc:
            log.error("Face models failed to load (%s) - run download_models.py", exc)

        self._pending: bytes | None = None
        self._cond = threading.Condition()
        self._running = False
        self._thread: threading.Thread | None = None

        # results (read from other threads; assignments are atomic under the GIL)
        self._frame_lock = threading.Lock()
        self.latest_jpeg: bytes | None = None
        self.frame_seq = 0
        self.frame_time = 0.0
        self.last_face_time = 0.0
        self.last_motion_time = 0.0
        self.face_count = 0
        self.face_x: float | None = None
        self.person: str | None = None  # current vote winner
        self.score = 0.0
        self.last_recognized: dict[str, float] = {}  # name -> monotonic time
        self._votes: collections.deque[str | None] = collections.deque(maxlen=VOTE_WINDOW)
        self._unknown_streak = 0
        self._prev_small: np.ndarray | None = None
        self._last_look = 0.0
        self._last_look_x: float | None = None
        self.enroll: EnrollSession | None = None
        self.frames_processed = 0

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="robot-vision", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        with self._cond:
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def submit(self, jpeg: bytes) -> None:
        with self._cond:
            self._pending = jpeg  # latest frame wins
            self._cond.notify()

    def _loop(self) -> None:
        while self._running:
            with self._cond:
                while self._pending is None and self._running:
                    self._cond.wait(timeout=0.5)
                jpeg, self._pending = self._pending, None
            if jpeg is None:
                continue
            try:
                self.process(jpeg)
            except Exception:
                log.exception("Vision frame failed")

    # ---------------------------------------------------------------- per frame
    def transform(self, img: np.ndarray) -> np.ndarray:
        cfg = self._get_config()
        rot = int(cfg.get("camera_rotation", 90)) % 360
        if rot == 90:
            img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
        elif rot == 180:
            img = cv2.rotate(img, cv2.ROTATE_180)
        elif rot == 270:
            img = cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
        if cfg.get("camera_mirror"):
            img = cv2.flip(img, 1)
        return img

    def detect(self, img: np.ndarray) -> np.ndarray:
        if not self.models_ok:
            return np.zeros((0, 15), np.float32)
        h, w = img.shape[:2]
        with self._model_lock:
            self._detector.setInputSize((w, h))
            _, faces = self._detector.detect(img)
        return faces if faces is not None else np.zeros((0, 15), np.float32)

    def embed(self, img: np.ndarray, face: np.ndarray) -> np.ndarray:
        with self._model_lock:
            aligned = self._recognizer.alignCrop(img, face)
            return self._recognizer.feature(aligned).reshape(-1).copy()

    def process(self, jpeg: bytes) -> None:
        raw = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if raw is None:
            return
        img = self.transform(raw)
        now = time.monotonic()
        cfg = self._get_config()
        h, w = img.shape[:2]

        # motion cue on a 32x24 grid
        small = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (32, 24), interpolation=cv2.INTER_AREA).astype(np.int16)
        if self._prev_small is not None and float(np.mean(np.abs(small - self._prev_small))) > MOTION_THRESHOLD:
            self.last_motion_time = now
        self._prev_small = small

        faces = self.detect(img)
        self.face_count = len(faces)
        label, score = None, 0.0
        annotated = img.copy()
        if len(faces):
            self.last_face_time = now
            areas = faces[:, 2] * faces[:, 3]
            main = faces[int(np.argmax(areas))]
            x, y, fw, fh = main[:4]
            cx = (x + fw / 2) / w * 2 - 1  # -1..1 in the displayed frame
            self.face_x = float(cx)
            self._maybe_look(cx, bool(cfg.get("camera_mirror")), now)

            names = self.faces.names()
            sess = self.enroll
            feat = None
            if names or (sess and not sess.done.is_set()):
                feat = self.embed(img, main)
            if names and feat is not None:
                best, best_score, lead = self.faces.match_margin(feat)
                score = best_score
                label = best if best_score >= float(cfg.get("face_threshold", 0.36)) and lead >= MATCH_MIN_LEAD else None
            self._votes.append(label)
            if sess and not sess.done.is_set() and feat is not None:
                self._enroll_frame(sess, feat, main, len(faces), now)
            for f in faces:
                fx, fy, fw2, fh2 = (int(v) for v in f[:4])
                is_main = f is main or np.array_equal(f, main)
                color = (0, 200, 0) if (is_main and label) else (0, 200, 255)
                cv2.rectangle(annotated, (fx, fy), (fx + fw2, fy + fh2), color, 2)
                if is_main:
                    text = f"{label} {score:.2f}" if label else (f"? {score:.2f}" if names else "face")
                    cv2.putText(annotated, text, (fx, max(12, fy - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
        else:
            self.face_x = None

        # vote: recognized if >=3 of the last 5 face frames agree
        prev_person = self.person
        if len(faces):
            counts = collections.Counter(v for v in self._votes if v)
            winner = counts.most_common(1)[0] if counts else None
            if self.person is None:
                if winner and winner[1] >= VOTE_NEEDED:
                    self.person = winner[0]
                    self._unknown_streak = 0
            else:
                # Sticky: the person in front does not change because of a few odd frames.
                # Someone else must win a clear majority; "nobody" needs a long unknown run.
                if winner and winner[0] != self.person and winner[1] >= SWITCH_VOTES_NEEDED:
                    self.person = winner[0]
                    self._unknown_streak = 0
                elif label == self.person:
                    self._unknown_streak = 0
                else:
                    self._unknown_streak += 1
                    if self._unknown_streak >= UNKNOWN_FRAMES_TO_DROP:
                        self.person = None
                        self._unknown_streak = 0
                        self._votes.clear()
            if self.person:
                self.last_recognized[self.person] = now
            self.score = float(score)
        elif now - self.last_face_time > float(cfg.get("presence_timeout_s", 8)):
            self.person = None
            self.score = 0.0
            self._votes.clear()
        if self.person != prev_person:
            if self.person:
                log.info("Face recognized: %s (score %.2f)", self.person, self.score)
            self._on_event("face", {"person": self.person, "score": round(self.score, 3)})

        sess = self.enroll
        if sess and not sess.done.is_set():
            cv2.putText(annotated, f"Enrolling {sess.name}: {len(sess.feats)}/{ENROLL_TARGET}", (6, h - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 0), 1, cv2.LINE_AA)
        ok, buf = cv2.imencode(".jpg", annotated, [cv2.IMWRITE_JPEG_QUALITY, 75])
        if ok:
            with self._frame_lock:
                self.latest_jpeg = buf.tobytes()
                self.frame_seq += 1
                self.frame_time = now
        self.frames_processed += 1

    def _maybe_look(self, cx: float, mirrored: bool, now: float) -> None:
        # Unmirrored frame = the camera's own view: a person on the image right is on the
        # robot's right, i.e. the viewer's screen-left -> negative x. Mirrored = selfie view.
        x = float(np.clip(cx if mirrored else -cx, -1.0, 1.0))
        if now - self._last_look < LOOK_MIN_INTERVAL_S:
            return
        if self._last_look_x is not None and abs(x - self._last_look_x) <= LOOK_MIN_DELTA:
            return
        self._last_look = now
        self._last_look_x = x
        try:
            self._send_look(round(x, 2))
        except Exception:
            pass

    # ---------------------------------------------------------------- state helpers
    def presence(self, timeout_s: float) -> bool:
        return self.last_face_time > 0 and (time.monotonic() - self.last_face_time) <= timeout_s

    def seen_within(self, name: str, seconds: float) -> bool:
        t = self.last_recognized.get(name)
        return t is not None and (time.monotonic() - t) <= seconds

    def jpeg(self) -> tuple[bytes, int]:
        with self._frame_lock:
            return (self.latest_jpeg or PLACEHOLDER_JPEG), self.frame_seq

    # ---------------------------------------------------------------- enrollment
    def _enroll_frame(self, sess: EnrollSession, feat: np.ndarray, face: np.ndarray, n_faces: int, now: float) -> None:
        if n_faces != 1:
            sess.message = "Only one face should be in view"
            return
        if float(face[-1]) < 0.85 or min(face[2], face[3]) < 50:
            sess.message = "Come a little closer to the camera"
            return
        if now - sess.last_add < 0.25:
            return
        # Eight copies of one pose make a brittle profile: only keep samples that add something.
        unit = feat.reshape(-1) / max(float(np.linalg.norm(feat)), 1e-9)
        if sess.feats and now < sess.deadline - 4.0:
            prev = np.stack([f.reshape(-1) / max(float(np.linalg.norm(f)), 1e-9) for f in sess.feats])
            if float(np.max(prev @ unit)) > ENROLL_MAX_SIMILARITY:
                sess.message = "Slowly turn your head a little"
                return
        sess.feats.append(feat)
        sess.last_add = now
        self._on_event("enroll_progress", {"name": sess.name, "samples": len(sess.feats), "target": ENROLL_TARGET})
        if len(sess.feats) >= ENROLL_TARGET:
            sess.done.set()

    def enroll_live(self, name: str) -> dict:
        """Blocking (call from a worker thread). Collects embeddings from robot frames."""
        if not self.models_ok:
            return {"ok": False, "samples": 0, "message": "Face models are not loaded"}
        sess = EnrollSession(name=name, deadline=time.monotonic() + ENROLL_SECONDS)
        self.enroll = sess
        self._on_event("enroll_progress", {"name": name, "samples": 0, "target": ENROLL_TARGET})
        try:
            sess.done.wait(timeout=ENROLL_SECONDS)
        finally:
            sess.done.set()
            self.enroll = None
        n = len(sess.feats)
        if n < ENROLL_MIN:
            hint = sess.message or ("No camera frames — is the robot connected?" if self.frame_time == 0 else "No clear face seen")
            return {"ok": False, "samples": n, "message": f"Only {n} good samples (need {ENROLL_MIN}). {hint}"}
        total = self.faces.add(name, sess.feats)
        self._votes.clear()
        log.info("Enrolled %s live: %d new samples (%d total)", name, n, total)
        return {"ok": True, "samples": total, "message": f"Enrolled {name} with {n} new samples"}

    def enroll_photos(self, name: str, photos: list[bytes]) -> dict:
        """Blocking. Largest face per photo; camera rotation is NOT applied to uploads."""
        if not self.models_ok:
            return {"ok": False, "samples": 0, "message": "Face models are not loaded"}
        feats, skipped = [], 0
        for data in photos:
            img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                skipped += 1
                continue
            h, w = img.shape[:2]
            scale = 960.0 / max(h, w)
            if scale < 1.0:
                img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
            faces = self.detect(img)
            if not len(faces):
                skipped += 1
                continue
            main = faces[int(np.argmax(faces[:, 2] * faces[:, 3]))]
            feats.append(self.embed(img, main))
        if not feats:
            return {"ok": False, "samples": 0, "message": f"No face found in {len(photos)} photo(s)"}
        total = self.faces.add(name, feats)
        self._votes.clear()
        msg = f"Enrolled {name} from {len(feats)} photo(s)" + (f", {skipped} skipped (no face)" if skipped else "")
        log.info(msg)
        return {"ok": True, "samples": total, "message": msg}
