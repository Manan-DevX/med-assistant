# Project History: Building the ESP32-S3 Desk Robot

A summary of how the hardware was identified, wired, tested and debugged. Read it together with `PROJECT_BRIEF.md`.

---

## Goal

An AI desk companion robot: animated eyes on a round display, notices me with a camera and motion sensors, talks with me by voice using Gemini, shows expressions, gives medicine and other reminders, and later recognizes my face.

---

## Hardware

- **Board:** Freenove-style ESP32-S3 WROOM camera board. Module **ESP32-S3-N16R8** (16 MB flash, 8 MB octal PSRAM).
  - Two USB-C ports. One goes through a **CH343** USB-serial chip and shows up as **"USB-Enhanced-SERIAL CH343 (COM12)"**. The other is the chip's native USB (not used).
  - LEDs: ON (green, power), TX/RX (serial activity), IO2 (blue, GPIO 2), RGB LED on GPIO 48.
  - Buttons: BOOT (GPIO 0) and EN/RST. microSD slot on the back (unused, keep empty).
- **Camera:** OV3660 on the board's camera connector. Mounted rotated 90°, so images come out sideways.
- **Display:** 1.28" round GC9A01, 240×240, SPI. Pins: GND, VCC, SCL, SDA, RES, DC, CS, BLK.
- **Motion sensors:** 2× HW-416-B (HC-SR501 type), without their white dome lenses.
- **Mic:** INMP441 (I2S). **Amp:** MAX98357A (I2S) with a screw terminal.
- **Buttons:** 2× red 12 mm momentary push buttons: TALK and DONE.
- **Speaker:** salvaged laptop speaker. Connector cut off, blue wire in ⊕, black in ⊖.
- **Build:** everything on a perfboard. The robot stands upright: display on top as the face, board with camera below it, motion sensors at the bottom left and right.
- **Computer:** Windows 11 laptop, Arduino IDE 2.3.11, USB power from the laptop.

---

## Final pin map

| Part | Signal | Board pin |
|---|---|---|
| Display | SCL / SDA | GPIO 14 / GPIO 3 |
| | RES / DC / CS | GPIO 21 / 41 / 42 |
| | BLK | GPIO 2 |
| | VCC / GND | 3V3 / GND |
| Motion sensor, right (facing the robot) | OUT | GPIO 47 |
| Motion sensor, left | OUT | GPIO 1 |
| Both motion sensors | VCC / GND | 5V / GND |
| Mic | SCK / WS / SD | GPIO 39 / 40 / 38 |
| | L/R / VDD / GND | GND / 3V3 / GND |
| Amp | BCLK / LRC / DIN | GPIO 39 / 40 / 19 |
| | Vin / GND | 5V / GND |
| | GAIN / SD | not connected |
| TALK button | legs | GPIO 45 / GND |
| DONE button | legs | GPIO 0 / GND (same pin as BOOT) |
| Camera (fixed on board) | ESP32S3_EYE map | XCLK 15, SIOD 4, SIOC 5, D0–D7 = 11, 9, 8, 10, 12, 18, 17, 16, VSYNC 6, HREF 7, PCLK 13 |

Pins still free: GPIO 20 (hard to reach on this build), 46, and 48 (RGB LED). GPIO 0 and 45 are now used by the buttons. GPIO 35–37 belong to the PSRAM and must never be used.

---

## Arduino IDE settings

Board **ESP32S3 Dev Module** · Port **COM12** · USB CDC On Boot **Disabled** · Flash Size **16MB** · PSRAM **OPI PSRAM** · Partition Scheme **Huge APP (3MB No OTA/1MB SPIFFS)** · Board package **esp32 by Espressif Systems 3.x** · Library **GFX Library for Arduino** (Moon On Our Nation).

---

## What happened, step by step

### 1. "No COM port appears when I plug in the board"
- Checked the cable: it carries data (the laptop could open an iPhone's storage with it).
- The board was actually detected: Device Manager → Ports (COM & LPT) showed **USB-Enhanced-SERIAL CH343 (COM12)**. COM3–COM8 belong to other devices.
- **Lesson:** look for the CH343 entry. Use the USB port wired to the CH343 chip, and set USB CDC On Boot to Disabled so `Serial` output goes to COM12.

### 2. Board health check (`esp32s3_board_test.ino`)
- Printed chip info, scanned Wi-Fi, flashed the RGB LED, ran a pull-up/pull-down self-test on every safe pin, and a jumper-wire loopback test.
- GPIO 4, 5, 38, 39 and 40 "failed" (read HIGH even with pull-down). **Cause:** on-board pull-up resistors (camera control lines on 4/5, SD-card lines on 38–40). Not faults.
- The board's TX/RX LEDs blinking during upload confirms the CH343 port is in use.

### 3. Board identified
- A photo showed the ESP32-S3-N16R8 module with an OV3660 camera, matching the Freenove ESP32-S3 camera board, which uses the **ESP32S3_EYE** camera pin map. The camera takes GPIO 4–13 and 15–18.

### 4. Camera test (Espressif **CameraWebServer** example)
- In `board_config.h`, only `CAMERA_MODEL_ESP32S3_EYE` enabled. Settings: 16MB flash, OPI PSRAM, Huge APP partition.
- **Wi-Fi:** the ESP32-S3 only works on 2.4 GHz. The first attempt used the 5 GHz network and never connected. Switched to the router's 2.4 GHz network ("fam-4"). The laptop can stay on the 5 GHz network of the same router.
- "Hard resetting via RTS pin" means the upload finished. Messages appear in the Serial Monitor (115200 baud) after pressing RST.
- A one-time startup error `sccb-ng: W [460c]=22 fail` / `ov3660: set_sensor_pll FAILED` did not repeat after a reset.
- **Black video:** resolution was set to QXGA (2048×1564), larger than the frame buffer allocated at startup, so no frames came through. Fixed by choosing QVGA/VGA. Chrome's permission settings (greyed out on HTTP pages) were not the cause.
- **Stream behaviour:** a bit choppy over Wi-Fi; only one viewer at a time; refreshing during a stream can make the page unreachable until the old connection times out; the stream can freeze on a Wi-Fi hiccup (close it, refresh, start again).

### 5. Display and eyes (`esp32s3_robot_eyes.ino`)
- Display wired to the free pins listed above. Library: GFX Library for Arduino. The first compile with the new library took several minutes (normal).
- Eyes: blink, glance, follow camera motion, wink and smile. Motion detection: grayscale QQVGA frames reduced to a 32×24 grid and compared frame to frame.
- Video confirmed the eyes running and moving.

### 6. Motion sensors (HW-416-B)
- Only VCC (5V), GND and OUT are needed. OUT is 3.3 V, safe for the ESP32.
- The 3 middle pins are the sensor's own legs. RT/RL pads are optional (temperature and light sensor). The L/H jumper sets trigger mode (H = keeps retriggering while you move). Two knobs: sensitivity and hold time; start both fully counterclockwise.
- No dome lenses, so they only detect close movement. They need about 30–60 seconds to warm up after power-on.

### 7. Mic and amp pin planning
- Only GPIO 38–40 were left. Mic and amp share BCLK and WS on one I2S port in full-duplex mode, so they need 4 pins.
- Instead of moving the display backlight off GPIO 2, the amp's DIN uses **GPIO 19**, normally the native USB data line. It's free because programming uses the CH343 port, and the ESP-IDF driver releases it from USB automatically.
- **Consequence:** mic and speaker always share one sample rate (16 kHz).

### 8. Everything together (`robot_test.ino`)
- Startup tune, hello chirp when it sees you, eyes grow while you talk, beep reply when you stop. The chirps are an intentional placeholder "voice" until the AI backend exists.
- The mic level stayed around 0.1 even when yelling, which led to the audio test.

### 9. Speaker and mic diagnostics (`audio_test.ino`)
- Plays a drum beat and the melody Ode to Joy (speaker confirmed working).
- Shows the live level of both mic slots (L and R) on the screen and in the Serial Monitor, with a hint about what's wrong.
- Hold BOOT, talk, release: records up to 5 s into PSRAM and plays it back.
- First compile failed with **"'Slot' does not name a type"**. Cause: Arduino's auto-generated prototypes appeared before the struct definition. Fixed by defining the struct before any function.
- **The mic problem was a bad solder joint.** After re-soldering, the mic works.

### 10. Motion sensors wired
- Right sensor → GPIO 47, left sensor → GPIO 1 (opposite of the first plan, so `SWAP_PIR_SIDES = true` in `robot_test.ino`). Both VCC → 5V, both GND → GND.
- The orange knobs wouldn't turn further counterclockwise: they were already at their counterclockwise stop (shortest hold time, lowest sensitivity).

### 11. Buttons
- GPIO 20 was hard to reach between the wires, so the buttons went on GPIO 45 (TALK) and GPIO 0 (DONE), each with the other leg to GND.
- Pins 4–13 were ruled out (camera) and 35–36 (PSRAM inside the module).
- GPIO 45 is a strapping pin, but a button to GND is safe. GPIO 0 is the BOOT pin: holding DONE during a reset enters upload mode.

### 12. Final audit sketch (`robot_audit.ino`)
- Guided test of memory, both buttons, display, speaker, mic (finds the mic's slot and sets the talk level automatically, then records and plays back), both motion sensors, camera image and motion, and Wi-Fi.
- Questions are answered with the buttons (DONE = yes, TALK = no) or by typing y/n in the Serial Monitor.
- Ends with a PASS/FAIL summary, then robot mode (eyes, greetings, TALK = listening, DONE = happy "ding").

---

## Sketches and files

| File | What it does |
|---|---|
| `esp32s3_board_test.ino` | Board health check: chip info, Wi-Fi scan, RGB LED, pin self-test, jumper test |
| CameraWebServer (Espressif example) | Camera streaming web page |
| `esp32s3_robot_eyes.ino` | Eyes + camera motion detection |
| `robot_test.ino` | Eyes, camera, motion sensors, mic level, chirps. Settings at the top: `VOLUME`, `VOICE_LEVEL`, `MIC_RIGHT_SLOT`, `SWAP_PIR_SIDES`, `USE_IMAGE_ROWS`, `FLIP_LOOK`, `MOTION_TRIGGER` |
| `audio_test.ino` | Speaker beat/melody, two-slot mic meter, record and playback |
| `robot_audit.ino` | **Final A-to-Z hardware audit** with PASS/FAIL summary, then robot mode |
| `PROJECT_BRIEF.md` | Instructions for building the full AI robot |

---

## Gotchas to remember

- Upload and Serial use **COM12 (CH343 port)**. USB CDC On Boot must stay **Disabled**.
- **2.4 GHz Wi-Fi only.**
- GPIO 4, 5, 38, 39, 40 have on-board pull-ups; they read HIGH when idle.
- Camera images are **rotated 90°**.
- The camera uses **LEDC timer 0 / channel 0**.
- Mic and speaker share one I2S clock: **same sample rate for both (16 kHz)**.
- The mic's data slot (L or R) should be detected, not assumed.
- **No echo cancellation:** ignore the mic while the robot is speaking.
- Motion sensors: short range without domes, 30–60 s warm-up.
- Speaker is a small laptop speaker: keep volume around 25–30%.
- If the board restarts when the speaker, Wi-Fi and camera are busy, it's a power dip: use a 5 V 2 A adapter.
- In `.ino` files, define structs before the first function.
- GPIO 45 (TALK) may only ever connect to GND. Holding DONE (GPIO 0) during a reset enters upload mode.
- The first compile after adding a library can take several minutes.
- The Gemini API key belongs only in the backend's `.env` file, never in the ESP32 code or in a chat.

---

## Still to do

1. Upload `robot_audit.ino`, run the full audit, and fix anything marked FAIL.
2. Build the AI system in phases, following `PROJECT_BRIEF.md`.
