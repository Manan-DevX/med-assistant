# Sunny robot firmware (ESP32-S3)

Arduino sketch for the ElderCompanion robot. It talks to the laptop over the CH343 USB port
(COM12) at 2,000,000 baud using the framed protocol in `docs/PLAN.md`. Wi-Fi is never started.

## Flash
Double-click `firmware/flash.bat` (or `flash.bat COM7` for another port). Close the backend first:
only one program can open the COM port. The first compile takes several minutes.

Arduino IDE also works: Board **ESP32S3 Dev Module**, USB CDC On Boot **Disabled**, Flash **16MB**,
PSRAM **OPI PSRAM**, Partition **Huge APP**, Core Debug Level **None**.

## Test without the backend
```
backend\.venv\Scripts\python.exe tools\serial_probe.py C:\temp\probe
```
Prints hello / hb / buttons / PIR / LOG lines, MIC frames per second (~50), CRC errors (0),
saves the first camera JPEG, cycles expressions, plays a 1 s 440 Hz tone and waits for `spk_done`.

## Files
| file | what |
|---|---|
| `robot.ino` | setup, globals, task start; `loop()` draws the eyes (~30 fps, core 1) |
| `state.h` | pins, types, shared globals and function declarations |
| `proto.cpp` | frame writer (one mutex), CRC-16/CCITT-FALSE, RX parser + message handling |
| `audio.cpp` | full-duplex I2S (audit init), mic slot detect, mic DSP, 4 s PSRAM speaker ring, tones |
| `camera.cpp` | OV3660 JPEG QVGA, sends frames at `cam_fps` only while online, skips when UART is busy |
| `io.cpp` | buttons, PIR (35 s warm-up, debounce), RGB LED, hello/hb, settings in NVS |
| `eyes.cpp` | eye renderer, 11 expressions, text overlay with pill/check/heart icons |

## Behaviour notes
- Offline (no `cfg` yet, or no laptop frame for 10 s): sleepy eyes that follow the PIR sensors,
  dim red LED, local beeps on TALK/DONE, camera and mic streaming stopped, `hello` every 2 s.
- An extra `hello` is also sent whenever the link comes online, so a laptop that sends `cfg`
  first still learns fw / reset reason / mic slot.
- Settings (`volume`, `mic_gain`, `pir_swap`, `cam_fps`, `led`) persist in NVS namespace `sunny`.
- `expr wink` is a one-shot (wink + smile for ~1.3 s, then back to the previous expression).
- Holding DONE (GPIO0 = BOOT) while pressing reset puts the board in download mode.
