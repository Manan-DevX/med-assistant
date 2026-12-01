# Project Brief: AI Desk Companion Robot (ESP32-S3 + Gemini)

Read this whole file and `PROJECT_HISTORY.md` before doing anything. It describes hardware that is already built and tested. Your job is to write the software.

---

## 1. How to work with me

- I'm a beginner. I use **Windows 11**, **Arduino IDE 2.3**, and an ESP32-S3 board connected over USB (COM12). Explain every step in simple words and give me exact clicks and commands.
- **Do the work yourself.** Write all code, config files and scripts. Only ask me to do things you physically can't: pressing buttons on the board, plugging cables, uploading through Arduino IDE if you can't run `arduino-cli`, and typing secrets.
- **Work in phases** (section 8). At the end of each phase: stop, tell me exactly how to test it and what I should see, and wait for my confirmation before starting the next phase.
- **Secrets:** never ask me to paste my Gemini API key or Wi-Fi password into the chat. Create files with placeholders (`backend/.env`, `firmware/robot/secrets.h`) and tell me where to type them. Add both to `.gitignore`.
- **Don't change the hardware pin map** in section 3. If you think a change is needed, ask me first.
- Prefer simple, reliable solutions over clever ones. Keep the firmware a normal Arduino sketch folder I can open in Arduino IDE.

---

## 2. What the robot should do

1. Show animated eyes on a round display (blink, look around, expressions).
2. Notice me with its camera and two motion sensors, look toward me, and greet me.
3. Talk with me by voice in real time using Gemini. Short, friendly spoken replies. Reply in the language I speak (English or Hindi).
4. Change its eye expression to match what it's saying (happy, sad, surprised, thinking, sleepy, and so on).
5. **Reminders**, especially medicines: speak the reminder at the set time, ask whether I've taken it, repeat if I don't confirm, and keep a history. I can add, change and delete reminders by voice and on a simple local web page.
6. Later phase: recognize my face and greet me by name.

---

## 3. Hardware (built, soldered and tested — do not change)

**Board:** Freenove-style ESP32-S3 WROOM camera board, module **ESP32-S3-N16R8** (16 MB flash, 8 MB octal PSRAM). USB goes through a **CH343** USB-serial chip (COM12). Programming always uses this USB port, never the board's native USB port.

**Physical layout:** the robot stands upright on a perfboard. The round display at the top is the face, the ESP32 board with the camera sits below it, and the two motion sensors are at the bottom, left and right.

**Status:** everything is soldered. `reference/robot_audit.ino` tests every part (memory, buttons, display, speaker, mic, motion sensors, camera, Wi-Fi) and prints a PASS/FAIL summary. Ask me for that summary if you need to know what works.

**Arduino IDE settings:** Board `ESP32S3 Dev Module` · USB CDC On Boot `Disabled` · Flash Size `16MB` · PSRAM `OPI PSRAM` · Partition Scheme `Huge APP (3MB No OTA/1MB SPIFFS)` (or a 16 MB scheme with ≥3 MB app if you need more space) · esp32 board package by Espressif **version 3.x**.

### Pin map

| Part | Signal | GPIO |
|---|---|---|
| Round display GC9A01 240×240 (SPI) | SCL (SCK) | 14 |
| | SDA (MOSI) | 3 |
| | RES | 21 |
| | DC | 41 |
| | CS | 42 |
| | BLK (backlight) | 2 (also drives the board's blue IO2 LED) |
| | VCC / GND | 3V3 / GND |
| Motion sensor RIGHT (as you face the robot), HW-416-B (HC-SR501 type) | OUT | 47 |
| Motion sensor LEFT, HW-416-B | OUT | 1 |
| | VCC / GND | 5V / GND |
| TALK button (12 mm momentary) | one leg / other leg | 45 / GND (use INPUT_PULLUP) |
| DONE button (12 mm momentary) | one leg / other leg | 0 / GND (same pin as the BOOT button) |
| Mic INMP441 (I2S) | SCK | 39 (shared) |
| | WS | 40 (shared) |
| | SD (data out of mic) | 38 |
| | L/R | GND (left slot) |
| | VDD / GND | 3V3 / GND |
| Amp MAX98357A (I2S) | BCLK | 39 (shared with mic SCK) |
| | LRC | 40 (shared with mic WS) |
| | DIN | 19 |
| | GAIN, SD | not connected |
| | Vin / GND | 5V / GND |
| Speaker | small laptop speaker (~1–2 W) on the amp's screw terminal | — |
| Camera OV3660 (on board connector) | ESP32S3_EYE pin map: XCLK 15, SIOD 4, SIOC 5, D0–D7 = 11, 9, 8, 10, 12, 18, 17, 16, VSYNC 6, HREF 7, PCLK 13, PWDN/RESET not used | — |

### Known quirks (important)

- **Mic and amp share BCLK and WS** on one I2S port in **full-duplex** mode (ESP-IDF `i2s_std` driver, `I2S_NUM_0`, Philips format, 32-bit slots). Therefore **mic and speaker always run at the same sample rate: 16 kHz.** Any audio sent to the speaker must be resampled to 16 kHz first.
- **INMP441** gives 24-bit samples left-aligned in 32-bit slots. Its L/R pin is on GND, so it should use the left slot, but the ESP32-S3 may report it in the other one. **Detect the live slot automatically at startup**: read in stereo and pick the slot whose data varies (not stuck at all-0 or all-1 bits). `reference/audio_test.ino` shows this check.
- **Arduino .ino quirk:** Arduino IDE auto-generates function prototypes near the top of the sketch. Any struct or type used in a function signature must be defined before the first function (or in a `.h` file), or compilation fails with "does not name a type".
- **GPIO 19** is normally the native USB D− line. It's used here as I2S data out; the driver releases it from USB automatically. Never use the native USB port.
- **GPIO 45** (TALK button) is a strapping pin: it may only ever be connected to GND. **GPIO 0** (DONE button) is the BOOT pin: holding it while the board resets puts it in upload mode.
- **GPIO 4, 5** (camera SCCB) and **38, 39, 40** (SD-card slot lines) have pull-up resistors on the board. The SD slot must stay empty and unused.
- **Camera is mounted sideways**: images are rotated 90°. Motion direction comes from image rows, not columns.
- The camera uses **LEDC timer 0 / channel 0** for its clock. Don't use `analogWrite`/LEDC in a way that grabs those.
- **Motion sensors** have no dome lenses (short range), need ~30–60 s warm-up after power-on, and keep OUT high for ~3 s after motion. Wi-Fi activity close to them can cause false triggers; debounce them.
- **Speaker** is small: keep volume at or below ~30% of full scale.
- **Power** comes from laptop USB. Wi-Fi + camera + speaker together can cause brownout resets. Handle a reset gracefully; if it keeps happening, tell me to use a 5 V 2 A adapter.
- **Wi-Fi is 2.4 GHz only.** The robot joins my 2.4 GHz network; my laptop may be on the 5 GHz network of the same router. Both are on the same local network.

### Known-good reference code

Tested sketches are in `reference/`:

- `robot_audit.ino`: **the main reference.** Guided A-to-Z hardware test followed by robot mode. Has every pin, both buttons, stereo full-duplex I2S with automatic mic-slot detection, record/playback, camera, motion sensors and the eye animation.
- `robot_test.ino`: display (Arduino_GFX library: `Arduino_ESP32SPI` + `Arduino_GC9A01` + `Arduino_Canvas`), camera motion detection (grayscale QQVGA frame differencing), both motion sensors, mic loudness and speaker chirps over full-duplex I2S in mono, and the eye animation (blink, wink, look, happy eyes).
- `audio_test.ino`: speaker beat and melody, live level of both mic slots, and record-and-playback using the BOOT button (GPIO 0) with PSRAM buffers, over full-duplex I2S in stereo.

**Reuse their init code and eye drawing** rather than rewriting from scratch. `PROJECT_HISTORY.md` explains how the hardware was set up and every problem already solved.

---

## 4. Architecture

```
[ESP32-S3 robot]  <-- WebSocket over local Wi-Fi -->  [Python backend on my laptop]  <-->  Gemini Live API
```

- The backend runs **natively on Windows** (not in WSL or Docker), so the ESP32 can reach it directly. Tell me how to allow it through Windows Firewall on private networks.
- The ESP32 must find the backend **without me editing IP addresses** each time (for example mDNS: backend advertises `robot-brain.local`). If that isn't reliable, tell me how to give my laptop a fixed IP in my router.

---

## 5. Firmware (ESP32) requirements

- Arduino sketch folder `firmware/robot/` (multiple tabs/files are fine). Compiles with Arduino IDE 2 and esp32 core 3.x. If `arduino-cli` is available, compile and upload yourself; otherwise tell me exactly what to click.
- FreeRTOS tasks: eye rendering (~30 fps), audio (I2S read/write), camera motion, network. Keep the eyes smooth no matter what the network does.
- **Microphone → backend:** 16 kHz, 16-bit, mono PCM (convert from the 32-bit I2S samples), sent as binary WebSocket frames of ~20–40 ms.
- **Backend → speaker:** 16 kHz, 16-bit, mono PCM in binary frames. Use a jitter buffer in PSRAM (~300 ms) so playback doesn't stutter.
- **No echo cancellation** is available, so don't send mic audio while the robot is speaking (half-duplex), unless you implement something that works reliably.
- **Control messages** are JSON text frames. Suggested protocol (adjust if needed, but document it in `PROTOCOL.md`):
  - Robot → backend: `{"type":"hello","fw":"x.y"}`, `{"type":"event","name":"person_arrived","source":"camera|pir"}`, `{"type":"event","name":"person_left"}`, `{"type":"mic_start"}`, `{"type":"mic_stop"}`
  - Backend → robot: `{"type":"expression","name":"happy"}`, `{"type":"look","x":-1..1}`, `{"type":"speak_start"}`, `{"type":"speak_end"}`, `{"type":"volume","value":0..1}`, `{"type":"snapshot_request"}`
- **Expressions:** neutral, happy, sad, surprised, angry, sleepy, love, thinking, listening, talking (eyes animate in rhythm with speech since there's no mouth), wink. Look left / right / center.
- **Offline mode:** if Wi-Fi or the backend is unavailable, keep the eyes, sensors and local beeps working, show a "sleepy" expression, and reconnect automatically.
- **Buttons:** TALK = push-to-talk (hold to talk, let go to send). DONE = confirms the current reminder ("I've taken it") or acknowledges whatever the robot just asked. Debounce both.
- `secrets.h` (gitignored) holds Wi-Fi name/password; provide `secrets.example.h`.

---

## 6. Backend (laptop) requirements

- **Python 3.11+**, virtual environment, `requirements.txt`, and a `run.bat` I can double-click.
- WebSocket server for the robot (for example FastAPI/uvicorn), listening on all interfaces.
- **Gemini:** use Google's official `google-genai` Python SDK and the **Gemini Live API** for real-time voice in and voice out. **Check Google's current documentation** for the right Live-capable model name and audio formats; don't hardcode them from memory. Put the model name in config. Gemini's output audio rate may differ from 16 kHz, so **resample to 16 kHz** before sending to the robot.
- If the Live API proves unreliable, fall back to speech-to-text → Gemini text → text-to-speech, and explain the trade-off to me first.
- **Function calling** (tools Gemini can use): `set_expression(name)`, `look(direction)`, `add_reminder(...)`, `list_reminders()`, `update_reminder(...)`, `delete_reminder(id)`, `mark_reminder_done(id)`, `get_current_time()`.
- **Persona / system prompt:** a warm, friendly desk companion. Spoken replies of 1–3 short sentences. Matches my language. Uses expressions that fit the moment.
- **Health safety rules for the persona:** it only reminds me about medicines and doses that I have set myself. It never suggests changing a dose, adding or skipping medicine, or gives medical advice. If I say I feel unwell, it encourages me to contact my doctor or family. In an emergency it tells me to call emergency services (112 in India) right away.
- **Reminders:** stored in SQLite. Use my laptop's local time zone. At the due time: the robot greets me, says the reminder, shows a fitting expression, and asks if I've done it. I can confirm by voice or by pressing the DONE button. If I don't confirm, repeat every 10 minutes, up to 3 times, then log it as missed. Keep a history of done/missed.
- **Local web page** (for example `http://localhost:8000`) to see, add, edit and delete reminders and view history. Simple and clean.
- **Security:** `GEMINI_API_KEY` lives only in `backend/.env` (provide `.env.example`). It is never sent to the ESP32 and never logged. The server only serves my local network.
- Clear console logs (connected, listening, speaking, reminder fired, errors) so I can tell what's happening.

---

## 7. Face recognition (last phase)

- Recommended approach: when a person is detected, the robot sends a JPEG snapshot on request; the **backend** does face detection and recognition locally (rotate the image 90° first). I enroll my face by voice ("remember my face, my name is ...").
- Images stay on my laptop. Store only what's needed for recognition, and let me delete it.
- Explain the alternative (on-device ESP-DL) and why you chose your approach.

---

## 8. Phases (stop after each one and wait for me)

1. **Connection test.** Backend skeleton + firmware Wi-Fi/WebSocket. Robot connects, backend sends a test tone and an expression change, robot streams mic loudness to the backend console. Also confirm both motion sensors and both buttons work, and the eyes look toward the correct side. *I should hear the tone, see the eyes change, and see "connected", mic levels and motion events in the console.*
2. **Voice conversation** with Gemini Live. *I can talk and it answers out loud.*
3. **Expressions and attention.** Function calls drive eyes; person detection triggers a greeting; robot looks toward me. *Eyes match what it says; it greets me when I walk up.*
4. **Reminders.** Voice + web page, repeats, history. *A reminder set for 2 minutes from now fires, asks me, and logs my answer.*
5. **Face recognition.** *It greets me by name.*
6. **Polish.** Backend auto-starts when Windows starts, robustness fixes, and a `README.md` that explains how to run, update and troubleshoot everything.

---

## 9. Folder structure

```
robot/
  PROJECT_BRIEF.md          (this file)
  PROJECT_HISTORY.md        (how the hardware was built and tested)
  README.md
  PROTOCOL.md
  .gitignore
  reference/
    robot_audit.ino         (main reference: full hardware audit + robot mode)
    robot_test.ino          (known-good test: eyes, camera, sensors, mic level, chirps)
    audio_test.ino          (known-good test: speaker, mic slots, record/playback)
  firmware/
    robot/
      robot.ino  (+ more tabs as needed)
      secrets.example.h
  backend/
    requirements.txt
    .env.example
    run.bat
    app/ ...
```

Start with **Phase 1**. First, summarize your plan for it in a few lines and tell me if anything in this brief or in `PROJECT_HISTORY.md` is unclear.
