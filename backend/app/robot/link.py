"""USB-serial link to the robot (contract section 1).

Frame: 0xA5 0x5A | type u8 | len u16 LE | payload | crc16 u16 LE
CRC-16/CCITT-FALSE over type+len+payload. binascii.crc_hqx(data, 0xFFFF) is exactly that
algorithm (poly 0x1021, init 0xFFFF, no reflection, no xorout) and runs in C.

Threads: one reader thread (owns open/reconnect + parsing) and one writer thread (send queue +
2 s pings). Received frames go to `on_frame(type, payload)` which must be cheap — the
controller routes MIC to the audio thread, JPG to the vision worker, JSON to the event loop.
"""

from __future__ import annotations

import binascii
import collections
import json
import logging
import struct
import threading
import time
from typing import Callable

import serial
import serial.tools.list_ports

log = logging.getLogger("app.robot.link")

MAGIC = b"\xA5\x5A"
T_JSON, T_MIC, T_JPG, T_SPK, T_LOG = 0x01, 0x02, 0x03, 0x04, 0x05
VALID_TYPES = {T_JSON, T_MIC, T_JPG, T_SPK, T_LOG}
# Sanity caps so a corrupted length field is rejected at once instead of stalling the parser
# until 64 KB of later traffic has been buffered.
MAX_LEN = {T_JSON: 8192, T_MIC: 6400, T_JPG: 0xFFFF, T_SPK: 6400, T_LOG: 2048}
CH343_VID = 0x1A86

PING_INTERVAL_S = 2.0
RECONNECT_INTERVAL_S = 2.0
ROBOT_ALIVE_S = 5.0  # hb is every 1 s


def crc16(data: bytes) -> int:
    return binascii.crc_hqx(data, 0xFFFF)


def encode_frame(ftype: int, payload: bytes) -> bytes:
    if len(payload) > 0xFFFF:
        raise ValueError("payload too large for one frame")
    body = struct.pack("<BH", ftype, len(payload)) + payload
    return MAGIC + body + struct.pack("<H", crc16(body))


def encode_json(obj: dict) -> bytes:
    return encode_frame(T_JSON, json.dumps(obj, separators=(",", ":")).encode("utf-8"))


class FrameParser:
    """Incremental parser with resync on magic; drops frames with bad CRC."""

    MAX_BUFFER = 512 * 1024

    def __init__(self) -> None:
        self.buf = bytearray()
        self.bad_crc = 0
        self.frames = 0

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        self.buf += data
        out: list[tuple[int, bytes]] = []
        buf = self.buf
        while True:
            idx = buf.find(MAGIC)
            if idx < 0:
                # keep a trailing 0xA5 in case the magic is split across reads
                keep = 1 if buf and buf[-1] == 0xA5 else 0
                del buf[: len(buf) - keep]
                break
            if idx:
                del buf[:idx]
            if len(buf) < 5:
                break
            ftype = buf[2]
            length = buf[3] | (buf[4] << 8)
            if ftype not in VALID_TYPES or length > MAX_LEN[ftype]:
                del buf[:1]
                continue
            total = 7 + length
            if len(buf) < total:
                if len(buf) > self.MAX_BUFFER:
                    del buf[:1]
                    continue
                break
            crc_rx = buf[total - 2] | (buf[total - 1] << 8)
            if crc16(bytes(buf[2 : total - 2])) != crc_rx:
                self.bad_crc += 1
                del buf[:1]  # resync on the next magic
                continue
            out.append((ftype, bytes(buf[5 : total - 2])))
            self.frames += 1
            del buf[:total]
        return out


def find_robot_port() -> str | None:
    try:
        for p in serial.tools.list_ports.comports():
            if p.vid == CH343_VID:
                return p.device
    except Exception:  # pragma: no cover - platform specific
        pass
    return None


class RobotLink:
    def __init__(
        self,
        get_config: Callable[[], dict],
        on_frame: Callable[[int, bytes], None],
        on_connection: Callable[[bool], None],
        make_cfg: Callable[[], dict],
    ) -> None:
        self._get_config = get_config
        self._on_frame = on_frame
        self._on_connection = on_connection
        self._make_cfg = make_cfg

        self._ser: serial.Serial | None = None
        self._ser_lock = threading.Lock()
        self._queue: collections.deque[tuple[int, bytes]] = collections.deque()
        self._qcond = threading.Condition()
        self._running = False
        self._enabled = True
        self._port_override: str | None = None
        self._reader: threading.Thread | None = None
        self._writer: threading.Thread | None = None
        self._reconnect_now = threading.Event()

        self.port: str | None = None
        self.last_rx = 0.0
        self.cfg_sent_at = 0.0
        self.hello: dict = {}
        self._last_open_error: str | None = None

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._reader = threading.Thread(target=self._reader_loop, name="robot-link-rx", daemon=True)
        self._writer = threading.Thread(target=self._writer_loop, name="robot-link-tx", daemon=True)
        self._reader.start()
        self._writer.start()

    def stop(self) -> None:
        self._running = False
        self._reconnect_now.set()
        with self._qcond:
            self._qcond.notify_all()
        self._close()
        for t in (self._reader, self._writer):
            if t is not None:
                t.join(timeout=2)

    def connect(self, port: str | None = None) -> None:
        self._port_override = None if (port in (None, "", "auto")) else port
        self._enabled = True
        self._close()
        self._reconnect_now.set()

    def disconnect(self) -> None:
        self._enabled = False
        self._close()

    def reconnect(self) -> None:
        """Re-open with current config (port/baud changed)."""
        self._close()
        self._reconnect_now.set()

    # ---------------------------------------------------------------- state
    @property
    def is_open(self) -> bool:
        return self._ser is not None

    @property
    def robot_alive(self) -> bool:
        return self.is_open and (time.monotonic() - self.last_rx) < ROBOT_ALIVE_S

    @property
    def enabled(self) -> bool:
        return self._enabled

    # ---------------------------------------------------------------- sending
    def send_frame(self, ftype: int, payload: bytes) -> bool:
        if self._ser is None:
            return False
        with self._qcond:
            # Bound memory if the port stalls: drop oldest SPK frames first.
            if len(self._queue) > 400:
                self._queue = collections.deque(f for f in self._queue if f[0] != T_SPK)
            self._queue.append((ftype, payload))
            self._qcond.notify()
        return True

    def send_json(self, obj: dict) -> bool:
        return self.send_frame(T_JSON, json.dumps(obj, separators=(",", ":")).encode("utf-8"))

    def flush_speaker(self) -> None:
        with self._qcond:
            self._queue = collections.deque(f for f in self._queue if f[0] != T_SPK)

    def send_cfg(self) -> None:
        cfg = {"t": "cfg", **self._make_cfg()}
        if self.send_json(cfg):
            self.cfg_sent_at = time.monotonic()

    # ---------------------------------------------------------------- internals
    def _resolve_port(self) -> str | None:
        if self._port_override:
            return self._port_override
        configured = str(self._get_config().get("serial_port") or "auto")
        if configured.lower() == "auto":
            return find_robot_port()
        return configured

    def _open(self) -> bool:
        port = self._resolve_port()
        if not port:
            if self._last_open_error != "noport":
                log.info("Robot not found (no CH343 USB serial port) - retrying every 2 s")
                self._last_open_error = "noport"
            return False
        baud = int(self._get_config().get("baud") or 2000000)
        ser = serial.Serial()
        ser.port = port
        ser.baudrate = baud
        ser.bytesize = serial.EIGHTBITS
        ser.parity = serial.PARITY_NONE
        ser.stopbits = serial.STOPBITS_ONE
        ser.timeout = 0.02
        ser.write_timeout = 2
        # Must be set BEFORE open, otherwise the auto-reset circuit reboots the ESP32.
        ser.dtr = False
        ser.rts = False
        try:
            ser.open()
        except (serial.SerialException, OSError, ValueError) as exc:
            msg = f"{port}: {exc}"
            if self._last_open_error != msg:
                log.warning("Cannot open robot port %s (%s) - retrying every 2 s", port, exc)
                self._last_open_error = msg
            return False
        try:
            ser.set_buffer_size(rx_size=1 << 20, tx_size=1 << 18)
        except Exception:
            pass
        self._last_open_error = None
        with self._ser_lock:
            self._ser = ser
        self.port = port
        self.last_rx = 0.0
        self.hello = {}
        log.info("Serial port %s opened @ %d baud", port, baud)
        # Send cfg straight away: the robot may already be past its hello phase.
        self.send_cfg()
        try:
            self._on_connection(True)
        except Exception:
            log.exception("on_connection handler failed")
        return True

    def _close(self) -> None:
        with self._ser_lock:
            ser, self._ser = self._ser, None
        if ser is None:
            return
        with self._qcond:
            self._queue.clear()
        try:
            ser.close()
        except Exception:
            pass
        log.info("Serial port %s closed", self.port)
        self.port = None
        try:
            self._on_connection(False)
        except Exception:
            log.exception("on_connection handler failed")

    def _reader_loop(self) -> None:
        parser = FrameParser()
        while self._running:
            if self._ser is None:
                if self._enabled and self._open():
                    parser = FrameParser()
                    continue
                self._reconnect_now.wait(RECONNECT_INTERVAL_S)
                self._reconnect_now.clear()
                continue
            ser = self._ser
            try:
                n = ser.in_waiting
                data = ser.read(n if n > 0 else 1)
            except (serial.SerialException, OSError, TypeError, AttributeError) as exc:
                if self._ser is ser:
                    log.warning("Serial read failed (%s) - robot unplugged?", exc)
                    self._close()
                continue
            if not data:
                continue
            for ftype, payload in parser.feed(data):
                self.last_rx = time.monotonic()
                if ftype == T_JSON:
                    self._maybe_handle_hello(payload)
                try:
                    self._on_frame(ftype, payload)
                except Exception:
                    log.exception("Frame handler failed (type %d)", ftype)

    def _maybe_handle_hello(self, payload: bytes) -> None:
        if b'"hello"' not in payload:
            return
        try:
            msg = json.loads(payload)
        except ValueError:
            return
        if msg.get("t") == "hello":
            first = not self.hello
            self.hello = msg
            if first:
                log.info(
                    "Robot hello: fw=%s reset=%s psram=%s", msg.get("fw"), msg.get("reset"), msg.get("psram")
                )
            self.send_cfg()

    def _writer_loop(self) -> None:
        last_ping = 0.0
        while self._running:
            item = None
            with self._qcond:
                if not self._queue:
                    self._qcond.wait(timeout=0.25)
                if self._queue:
                    item = self._queue.popleft()
            ser = self._ser
            if ser is None:
                continue
            now = time.monotonic()
            frames: list[bytes] = []
            if now - last_ping >= PING_INTERVAL_S:
                frames.append(encode_json({"t": "ping"}))
                last_ping = now
            if item is not None:
                frames.append(encode_frame(*item))
            if not frames:
                continue
            try:
                ser.write(b"".join(frames))
            except (serial.SerialException, serial.SerialTimeoutException, OSError, TypeError, AttributeError) as exc:
                if self._ser is ser:
                    log.warning("Serial write failed (%s)", exc)
                    self._close()
