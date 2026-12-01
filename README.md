# ElderCompanion — "Sunny", the companion robot

A small desk robot for seniors: animated eyes on a round display, recognizes the elder's face and
greets them by name, talks with them in real time (wake word **"Hey Sunny"**), speaks their medicine
reminders and waits for a confirmation, and relays family messages. Family members manage
everything from a web dashboard with a live camera view.

Concept & research background: [`.txt`](./.txt). Hardware build: [`files/PROJECT_HISTORY.md`](files/PROJECT_HISTORY.md).
Architecture contract: [`docs/PLAN.md`](docs/PLAN.md).

```
 Sunny (ESP32-S3)                    Laptop                                   Cloud
 ┌───────────────────┐  USB-C   ┌─────────────────────────────┐          ┌──────────────┐
 │ eyes · camera     │ (COM12,  │ backend (FastAPI, port 8000)│  HTTPS   │ Gemini Live  │
 │ mic · speaker     │◄───────► │  serial link · face recog.  │◄────────►│ + TTS        │
 │ 2 motion sensors  │ 2 Mbaud) │  wake word · reminders · DB │          └──────────────┘
 │ TALK / DONE       │          └──────────────▲──────────────┘
 └───────────────────┘                         │ REST + WebSocket + MJPEG
                                    dashboard (Next.js, port 3000)
```

- **Robot ↔ laptop: one USB-C cable** (the CH343 port). Camera, mic and speaker audio all flow over
  it. The robot's Wi-Fi stays off: no venue Wi-Fi needed, fewer power dips.
- **The laptop needs internet** (any Wi-Fi or a phone hotspot) for Gemini.
- Face recognition (OpenCV YuNet + SFace) and the wake word (Vosk) run **locally** on the laptop.
  Face data stays in `backend/faces/` and is never committed.

## Power: use ONE USB-C cable

Plug only the port labelled for the CH343/UART into the laptop. **Do not plug in the second
(native USB) port**: it shares GPIO 19 with the speaker's audio line, so it would corrupt the
sound and confuse the laptop, and it doesn't add useful power. Use a port directly on the laptop
(not a hub). If the dashboard ever shows "Power dip detected", lower the volume.

## First-time install (already done on this laptop)

```powershell
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env      # then paste your GEMINI_API_KEY into backend\.env
.venv\Scripts\python download_models.py
cd ..\frontend
npm install
```

Flash the robot firmware (only after firmware changes): close the backend, then double-click
`firmware\flash.bat`. The first compile takes several minutes.

## Every time: start the demo

1. Plug Sunny into the laptop. Its screen shows "Sunny — connecting…".
2. Double-click **`start.bat`** in this folder. It opens two windows (backend and dashboard) and
   then the browser at http://localhost:3000/dashboard.
3. Log in: `demo@eldercompanion.ai` / `demo1234`.
4. The header pill turns green, "Sunny connected · COM12", and Sunny's eyes wake up.
5. Wait ~35 s after power-on before testing the motion sensors (they warm up).

## One-time setup (Setup tab)

1. **People & name**: type the elder's name (e.g. *Manan*); keep the robot name *Sunny* (or
   *Mitra*); leave "Only Manan can confirm medicines" on.
2. **Face enrollment**: sit about an arm's length in front of Sunny in good light, press
   **Capture my face**, look at Sunny and turn your head slightly for a few seconds. (Or upload 3–10
   clear photos.)
3. **Calibration**:
   - Rotate the camera preview until your face is upright, and mirror it if needed.
   - Wave at the LEFT sensor (as you face Sunny). If the RIGHT light turns on, flip "Swap".
   - Stay quiet and press **Measure background noise**.
   - Set the volume and press **Test speaker**.
4. **Finish**.

## Using Sunny

| Do this | Sunny does |
|---|---|
| Walk up to it | Looks at you, says "Hi Manan!" (if a medicine is due, it reminds you right away) |
| Say **"Hey Sunny"**, then your question | Listening eyes + blue light → answers out loud (~3 s); you can keep talking for a few seconds without the wake word |
| Hold **TALK**, speak, let go | Same, without the wake word (also interrupts Sunny while it talks) |
| Medicine time | Speaks the reminder, shows the medicine name; repeats every 2 min, up to 3 times, then logs "missed" |
| Say "Yes, I took it" or press **DONE** | Logs it as taken (only if it can see it's you) |
| Family sends a message in the dashboard | Sunny reads it out |

Dashboard **Robot** tab: live camera (only while the elder is in front of Sunny), who is
recognized, eye expression, motion sensors, mic level, the conversation, "Make Sunny say…",
expression buttons, volume.

## Troubleshooting

| Problem | Fix |
|---|---|
| Pill says "offline" | Close the Arduino Serial Monitor (only one program can use COM12), replug USB, press **Reconnect** in Setup |
| Eyes look away from you | Setup → Calibration: toggle mirror |
| Face not recognized | Re-enroll on site in the demo lighting; lower the match threshold in Advanced |
| "Hey Sunny" doesn't trigger | Measure background noise again; speak clearly; TALK always works |
| Too quiet / distorted | Volume slider (max 75% protects the small speaker) |
| Robot restarts by itself | Power dip: lower the volume or use another USB port |
| Sunny says it can't think | Laptop has no internet, or the Gemini key/quota is the problem; check the backend window |

## Repo layout

```
backend/    FastAPI + robot bridge (app/robot/), SQLite, reminders, Gemini
frontend/   Next.js dashboard (Robot · Setup · Medications · Family messages · Logs)
firmware/   ESP32-S3 Arduino sketch (robot/) + flash.bat
tools/      serial_probe.py — low-level link test without the backend
files/      hardware brief, build history, audit sketch
docs/       architecture plan & serial/REST/WS contract
```
