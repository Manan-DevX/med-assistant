"""Serial probe for the Sunny robot firmware (docs/PLAN.md contract).

Usage:
    backend/.venv/Scripts/python.exe tools/serial_probe.py OUT_DIR [--port COM12] [--seconds 25]

Opens the port (dtr/rts False before open), sends cfg + ping every 2 s, prints JSON/LOG,
counts MIC frames/s and CRC errors, saves the first JPEG to OUT_DIR/probe_first.jpg,
cycles expressions, sends a text overlay, then plays a 1 s 440 Hz tone over SPK and
checks that spk_done arrives. Exits 0 when all checks pass.
"""
import argparse
import json
import math
import os
import struct
import sys
import time

import serial

MAGIC = b"\xA5\x5A"
T_JSON, T_MIC, T_JPG, T_SPK, T_LOG = 1, 2, 3, 4, 5


def crc16(data: bytes, crc: int = 0xFFFF) -> int:
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def frame(t: int, payload: bytes) -> bytes:
    hdr = struct.pack("<BH", t, len(payload))
    return MAGIC + hdr + payload + struct.pack("<H", crc16(hdr + payload))


def jmsg(obj) -> bytes:
    return frame(T_JSON, json.dumps(obj, separators=(",", ":")).encode())


class Parser:
    def __init__(self):
        self.buf = bytearray()
        self.crc_errors = 0

    def feed(self, data: bytes):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(MAGIC)
            if i < 0:
                del self.buf[:-1]
                break
            if i:
                del self.buf[:i]
            if len(self.buf) < 5:
                break
            t, ln = struct.unpack_from("<BH", self.buf, 2)
            if t not in (1, 2, 3, 4, 5) or ln > 65000:
                del self.buf[:1]
                continue
            if len(self.buf) < 7 + ln:
                break
            body = bytes(self.buf[2:5 + ln])
            (crc,) = struct.unpack_from("<H", self.buf, 5 + ln)
            if crc16(body) != crc:
                self.crc_errors += 1
                del self.buf[:1]
                continue
            out.append((t, body[3:]))
            del self.buf[:7 + ln]
        return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir")
    ap.add_argument("--port", default="COM12")
    ap.add_argument("--seconds", type=float, default=25)
    ap.add_argument("--fps", type=int, default=2, help="cam_fps to request (0/2/8)")
    ap.add_argument("--spk-secs", type=float, default=1.0, help="length of the 440 Hz test tone")
    a = ap.parse_args()
    os.makedirs(a.out_dir, exist_ok=True)

    ser = serial.Serial()
    ser.port = a.port
    ser.baudrate = 2_000_000
    ser.timeout = 0.02
    ser.dtr = False
    ser.rts = False
    ser.open()

    p = Parser()
    t0 = time.time()
    last_ping = 0.0
    mic_frames = 0
    mic_window = []  # (time, count) per second
    mic_sec_start, mic_sec_count = time.time(), 0
    jpg_count, jpg_saved = 0, None
    hello = None
    hbs = 0
    spk_done_at = None
    spk_sent_at = None
    spk_phase = 0
    spk_off, pcm = 0, b""
    expr_list = ["happy", "sad", "surprised", "angry", "sleepy", "love", "thinking", "listening",
                 "talking", "wink", "neutral"]
    expr_i, last_expr = 0, 0.0
    text_sent = False
    mic_during_spk = 0
    pongs = 0

    ser.write(jmsg({"t": "cfg", "cam_fps": a.fps, "volume": 0.6}))
    try:
        while time.time() - t0 < a.seconds:
            now = time.time()
            data = ser.read(65536)
            for t, pl in p.feed(data):
                if t == T_MIC:
                    mic_frames += 1
                    mic_sec_count += 1
                    if len(pl) != 640:
                        print("MIC bad length", len(pl))
                    if spk_sent_at and not spk_done_at:
                        mic_during_spk += 1
                elif t == T_JPG:
                    jpg_count += 1
                    if jpg_saved is None:
                        jpg_saved = os.path.join(a.out_dir, "probe_first.jpg")
                        with open(jpg_saved, "wb") as f:
                            f.write(pl)
                        print(f"JPG saved {len(pl)} bytes -> {jpg_saved}")
                elif t == T_LOG:
                    print(f"[{now - t0:5.1f}] LOG {pl.decode(errors='replace')}")
                elif t == T_JSON:
                    try:
                        m = json.loads(pl)
                    except Exception:
                        print("bad JSON", pl)
                        continue
                    k = m.get("t")
                    if k == "hello":
                        hello = m
                        print(f"[{now - t0:5.1f}] HELLO {m}")
                    elif k == "hb":
                        hbs += 1
                        print(f"[{now - t0:5.1f}] hb {m}")
                    elif k == "pong":
                        pongs += 1
                    elif k == "spk_done":
                        spk_done_at = now
                        print(f"[{now - t0:5.1f}] spk_done "
                              f"({(now - spk_sent_at) if spk_sent_at else -1:.2f}s after spk_start)")
                    else:
                        print(f"[{now - t0:5.1f}] {m}")
            if now - mic_sec_start >= 1.0:
                mic_window.append(mic_sec_count / (now - mic_sec_start))
                mic_sec_start, mic_sec_count = now, 0

            if now - last_ping >= 2.0:
                last_ping = now
                ser.write(jmsg({"t": "ping"}))
                if not hello or now - t0 < 3:
                    ser.write(jmsg({"t": "cfg", "cam_fps": a.fps, "volume": 0.6}))

            el = now - t0
            if 3 < el < 15 and now - last_expr > 1.0 and expr_i < len(expr_list):
                ser.write(jmsg({"t": "expr", "name": expr_list[expr_i]}))
                ser.write(jmsg({"t": "look", "x": math.sin(expr_i)}))
                expr_i += 1
                last_expr = now
            if el > 8 and not text_sent:
                text_sent = True
                ser.write(jmsg({"t": "text", "line1": "Time for your Metformin", "line2": "500 mg after food",
                                "icon": "pill", "ms": 5000}))
            if el > 15 and spk_phase == 0:
                spk_phase = 1
                spk_sent_at = now
                ser.write(jmsg({"t": "spk_start"}))
                n = int(16000 * a.spk_secs)
                pcm = b"".join(struct.pack("<h", int(0.5 * 32767 * math.sin(2 * math.pi * 440 * i / 16000)))
                               for i in range(n))
                spk_off = 0
            if spk_phase == 1 and spk_off < len(pcm):
                # ~1.0 s lead, then paced in real time; 3200-sample (6400-byte) frames
                allowed = int((1.0 + (now - spk_sent_at)) * 32000)
                while spk_off < len(pcm) and spk_off < allowed:
                    ser.write(frame(T_SPK, pcm[spk_off:spk_off + 6400]))
                    spk_off += 6400
                if spk_off >= len(pcm):
                    ser.write(jmsg({"t": "spk_end"}))
            if spk_phase == 1 and spk_done_at and spk_off >= len(pcm):
                spk_phase = 2
                ser.write(jmsg({"t": "tone", "name": "ding"}))
    finally:
        ser.write(jmsg({"t": "expr", "name": "neutral"}))
        ser.write(jmsg({"t": "text", "line1": "", "ms": 0}))
        time.sleep(0.1)
        ser.close()

    steady = mic_window[3:] if len(mic_window) > 6 else mic_window
    # exclude seconds affected by speaker playback (mic muted on purpose)
    mic_rate = max(steady) if steady else 0
    med = sorted(steady)[len(steady) // 2] if steady else 0
    print("\n===== PROBE SUMMARY =====")
    print(f"hello: {hello}")
    print(f"hb count: {hbs}, pongs: {pongs}")
    print(f"MIC frames total {mic_frames}, per-second median {med:.1f}, max {mic_rate:.1f}")
    print(f"MIC per-second series: {[round(x) for x in mic_window]}")
    print(f"MIC frames between spk_start and spk_done: {mic_during_spk}")
    print(f"JPG frames: {jpg_count}, first saved: {jpg_saved}")
    print(f"CRC errors: {p.crc_errors}")
    print(f"spk_done: {'yes' if spk_done_at else 'NO'}"
          + (f" after {spk_done_at - spk_sent_at:.2f}s" if spk_done_at else ""))
    ok = bool(hello) and 45 <= med <= 55 and p.crc_errors == 0 and jpg_saved and spk_done_at
    print("RESULT:", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
