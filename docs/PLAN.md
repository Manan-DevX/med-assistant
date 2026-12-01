# ElderCompanion on real hardware — build plan & shared contract

Planner/reviewer: Fable 5.1. Coders: Opus 5.5. Hardware facts: files/PROJECT_BRIEF.md, files/PROJECT_HISTORY.md, files/robot_audit.ino (all 12 audit tests PASS).

## Environment facts (already verified)
- Robot enumerates as `COM12`, USB VID 0x1A86 PID 0x55D3 ("USB-Enhanced-SERIAL CH343").
- arduino-cli: `"/c/Program Files/Arduino IDE/resources/app/lib/backend/resources/arduino-cli.exe"` (v1.6.0), esp32 core 3.3.12, libs installed: GFX Library for Arduino 1.7.0, ArduinoJson 7.4.3.
- Backend venv `backend/.venv` (Python 3.12) has: pyserial, numpy, scipy, opencv-python 5.1, vosk 0.3.45, noisereduce (+ existing fastapi, google-genai 1.2.0).
- Models already downloaded in `backend/models/`: `face_detection_yunet_2023mar.onnx`, `face_recognition_sface_2021dec.onnx`, `vosk-model-small-en-in-0.4/`, `vosk-model-small-en-us-0.15/`.
- Vosk vocab check: there is no words.txt. Grammar with an out-of-vocab word logs `WARNING ... Ignoring word missing in vocabulary: '<w>'` (stderr, C-level, needs vosk.SetLogLevel(0)). "sunny" and "mitra" ARE in the en-in vocab.
- `backend/.env` holds GEMINI_API_KEY and model names — never print it; don't change model names.

## Key decisions
- Transport: USB serial (CH343) @ 2,000,000 baud, framed binary. Wi-Fi OFF on the robot.
- All vision on the laptop (OpenCV YuNet + SFace). Robot streams JPEG QVGA.
- Wake word: Vosk grammar mode, robot name default **"Sunny"** (configurable).
- Conversation: existing Gemini audio-understanding -> JSON -> Gemini TTS pipeline (not Live API).
- Identity rule: the enrolled elder (e.g. "Manan") is greeted by name; reminders are addressed to them; with `strict_identity` on, only a recognized elder (seen within `identity_grace_s`) can confirm a reminder by voice or DONE. Otherwise robot says "Please come in front of me so I can see it's you, <name>" and does not mark it taken. Anyone may chat.
- Power: do NOT plug the second (native) USB-C port — GPIO19 is the amp's I2S DIN and also native USB D-.
- PIR: 35 s warm-up, debounce (HIGH on two polls 50 ms apart), PIR = attention signal only (eyes glance, camera fps 2->8). Presence is decided on the laptop from faces (`presence_timeout_s`).
- Audio: robot `>>8` to 24-bit, DC-block (y = x - x1 + 0.995*y1), gain `mic_gain` (default 8), saturate to int16. Laptop: noisereduce + peak-normalize -3 dBFS on utterances. Speaker: 200 Hz HPF, peak-normalize, soft-clip limiter 0.9, robot `volume` default 0.6, hard cap 0.75 (old 0.25).

## CONTRACT

### 1. Serial framing (robot <-> laptop)
`0xA5 0x5A | type u8 | len u16 LE | payload[len] | crc16 u16 LE`
CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflect, no xorout) over type + len (2 bytes) + payload. Baud 2,000,000 8N1. Laptop opens with dtr=False, rts=False set BEFORE open. Receivers resync on magic and drop frames with bad CRC.

| type | dir | payload |
|---|---|---|
| 0x01 JSON | both | UTF-8 JSON object, key `t` = message name |
| 0x02 MIC | R->L | 320 samples int16 LE mono 16 kHz (20 ms) |
| 0x03 JPG | R->L | one JPEG frame (QVGA 320x240, sensor-native orientation — laptop rotates) |
| 0x04 SPK | L->R | int16 LE mono 16 kHz, 320–3200 samples per frame |
| 0x05 LOG | R->L | UTF-8 text line |

Robot -> laptop JSON:
- `{"t":"hello","fw":"1.0","reset":"POWERON|BROWNOUT|SW|PANIC|WDT|OTHER","psram":8388608,"mic_slot":0}` — on boot and every 2 s until a `cfg` is received.
- `{"t":"btn","name":"talk|done","state":"down|up"}`
- `{"t":"pir","left":0|1,"right":0|1}` — on (debounced) change, only after warm-up.
- `{"t":"spk_done"}` — ring drained after `spk_end` (also sent if playback was aborted).
- `{"t":"hb","mic":0.12,"spk_buf_ms":0,"up":1234,"warm":true}` — every 1 s (mic = recent RMS 0..1 of the 16-bit signal after gain; up = uptime s; warm = PIR warm-up finished).
- `{"t":"pong"}` reply to ping.

Laptop -> robot JSON:
- `{"t":"cfg","volume":0.6,"mic_gain":8,"pir_swap":false,"cam_fps":2,"led":true}` — any subset; robot persists to NVS (Preferences) and applies. First `cfg` marks the link "online".
- `{"t":"expr","name":"neutral|happy|sad|surprised|angry|sleepy|love|thinking|listening|talking|wink"}`
- `{"t":"look","x":-1.0..1.0}` (-1 = robot's screen left)
- `{"t":"text","line1":"Hi Manan","line2":"","icon":"none|pill|check|heart","ms":4000}` (overlay; ms=0 clears)
- `{"t":"spk_start"}` -> SPK frames -> `{"t":"spk_end"}`; `{"t":"spk_stop"}` aborts & flushes immediately.
- `{"t":"cam","fps":0|2|8}`
- `{"t":"led","r":0,"g":0,"b":0}`
- `{"t":"tone","name":"listen|ding|hello|error"}`
- `{"t":"ping"}`

Robot rules: MIC frames are not sent from `spk_start` (or while a tone plays) until 300 ms after playback ends; MIC/JPG frames only sent while online. Online = a `cfg` was received and some laptop frame arrived within the last 10 s (laptop sends `ping` every 2 s). Offline -> sleepy eyes, PIR look, camera stopped, local beeps for buttons. SPK ring in PSRAM = 4 s; laptop sends ~1.0 s lead then paces real-time; robot starts playing after 150 ms prebuffer or on spk_end. TALK pressed while speaking -> robot aborts playback locally, sends spk_done, then the btn event.

### 2. Backend REST (JWT bearer unless noted; JWT may also be given as `?token=` for media/WS)
- `GET /api/robot/status` -> RobotStatus:
  `{connected, port, fw, reset, presence, person, face_score, state:"offline|idle|listening|thinking|speaking", expression, pir:{left,right}, mic_level, warm, pending_reminder:{event_id,medication_name,dosage,attempt}|null, config:{...}, last_seen_at}`
- `POST /api/robot/connect {port?: "auto"|"COM12"}` · `POST /api/robot/disconnect`
- `GET /api/robot/config` · `PUT /api/robot/config` (partial; validates; pushes relevant keys via `cfg`; robot_name change validated against Vosk vocab -> 400 with message if missing)
- `GET /api/robot/stream.mjpg?token=JWT` (multipart/x-mixed-replace; boundary `frame`; rotation/mirror applied; face box drawn; <= 8 fps)
- `GET /api/robot/snapshot.jpg?token=JWT`
- `POST /api/robot/say {text, expression?}` · `POST /api/robot/expression {name}` · `POST /api/robot/look {x}` · `POST /api/robot/tone {name}` · `POST /api/robot/listen`
- `POST /api/robot/faces/enroll-live {name}` -> captures up to 12 s, needs >=5 embeddings -> `{ok, samples, message}`
- `POST /api/robot/faces/enroll-upload` multipart: `name` + `photos` (1..n files) -> `{ok, samples, message}`
- `GET /api/robot/faces` -> `[{name, samples, created_at}]` · `DELETE /api/robot/faces/{name}`
- `POST /api/robot/calibrate/noise` (3 s ambient, stores `noise_floor`, returns `{noise_floor}`) · `POST /api/robot/calibrate/volume-test` (speaks a short line at current volume)
- Existing endpoints unchanged. Robot confirmations use the same DB update as `POST /api/reminders/events/{id}/confirm`.

### 3. WS `/ws/dashboard?token=JWT` (backend -> frontend JSON, field `type`)
- `robot_state` {status: RobotStatus} — on change, throttled <= 5 Hz; also sent immediately on connect
- `transcript` {text, person} · `reply` {text, expression}
- `reminder_due` {event_id, medication_name, dosage, attempt}
- `reminder_result` {event_id, status:"confirmed|snoozed|missed", by:"voice|button|dashboard|timeout"}
- `face` {person|null, score} · `enroll_progress` {name, samples, target}
- `wake` {phrase} · `log` {level:"info|warn|error", msg}

`/ws/companion` stays as is.

### 4. Config (`backend/robot_config.json`, GET/PUT /api/robot/config)
`robot_name:"Sunny"`, `elder_name:""` (falls back to DB elder name), `wake_word_enabled:true`, `serial_port:"auto"`, `baud:2000000`, `volume:0.6`, `mic_gain:8`, `noise_floor:0.0`, `vad_margin_db:8`, `camera_rotation:270` (0/90/180/270, clockwise), `camera_mirror:false`, `pir_swap:false`, `pir_enabled:true`, `presence_timeout_s:8`, `face_threshold:0.36`, `strict_identity:true`, `identity_grace_s:90`, `greet_cooldown_s:120`, `followup_window_s:6`, `reminder_repeat_minutes:2`, `reminder_max_attempts:3`, `led_enabled:true`, `setup_complete:false`.
Saving `elder_name` also renames the DB Elder row.

## File ownership (parallel coders must not edit each other's files)
- Firmware: `firmware/**`, `tools/serial_probe.py`.
- Backend: `backend/**` (new package `backend/app/robot/`, plus edits to main.py, config, gemini_service, scheduler, requirements).
- Frontend: `frontend/**`.
- Root README/.gitignore/docs: lead.
