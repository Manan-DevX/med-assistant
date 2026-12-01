/*
  ROBOT HARDWARE AUDIT
  --------------------
  Tests every part of the robot, A to Z, then runs it in robot mode.

  Needs:  "GFX Library for Arduino" by Moon On Our Nation (already installed)
          Board package "esp32 by Espressif Systems" version 3.x
  Tools:  ESP32S3 Dev Module, Port: COM12, USB CDC On Boot: Disabled,
          Flash Size: 16MB, PSRAM: OPI PSRAM, Partition Scheme: Huge APP

  How to use:
    1. Upload, open Serial Monitor at 115200, press RST.
    2. Follow the instructions on the round screen (they also appear in Serial Monitor).
       Answer questions with the buttons: DONE = yes, TALK = no
       (or type y / n in the Serial Monitor and press Enter).
    3. At the end you get a PASS/FAIL summary. Press DONE to start robot mode.
       Press RST any time to run the audit again.

  Robot mode:
    - Eyes look toward you (camera + motion sensors), hello chirp when you arrive
    - Talk: eyes grow while it listens, beep reply when you stop
    - Hold TALK: listening eyes; let go: it replies (placeholder for push-to-talk)
    - Press DONE: happy eyes + "ding" (placeholder for "I took my medicine")
*/
#include <Arduino_GFX_Library.h>
#include <WiFi.h>
#include "esp_camera.h"
#include "driver/i2s_std.h"

// ================= PINS =================
#define TFT_SCK    14   // display SCL
#define TFT_MOSI   3    // display SDA
#define TFT_RST    21   // display RES
#define TFT_DC     41   // display DC
#define TFT_CS     42   // display CS
#define TFT_BLK    2    // display BLK
#define PIR_LEFT   1    // motion sensor on the left (as you face the robot)
#define PIR_RIGHT  47   // motion sensor on the right
#define BTN_TALK   45   // TALK button (other leg to GND)
#define BTN_DONE   0    // DONE button, same pin as the board's BOOT button
#define I2S_BCLK   39   // mic SCK + amp BCLK
#define I2S_WS     40   // mic WS  + amp LRC
#define I2S_DOUT   19   // amp DIN
#define I2S_DIN    38   // mic SD
#define SAMPLE_RATE 16000

// ================= TUNING =================
const float VOLUME          = 0.25;   // 0.0 to 1.0. Small speaker: keep it low
const bool  SWAP_PIR_SIDES  = false;  // set true if the eyes look the wrong way for the motion sensors
const bool  USE_IMAGE_ROWS  = true;   // camera is mounted sideways on this board
const bool  FLIP_LOOK       = false;  // set true if the eyes look away from you (camera)
const float MOTION_TRIGGER  = 0.05;   // camera: share of the image that must change
const int   PIXEL_CHANGE    = 25;     // camera: brightness change that counts as movement
const unsigned long HELLO_AFTER_AWAY = 10000;  // say hello again after you've been gone this long (ms)
const unsigned long WINK_COOLDOWN    = 6000;   // ms between winks while you're around
const unsigned long PIR_WARMUP_MS    = 35000;  // motion sensors need ~30 s after power-on
const int   REC_SECONDS     = 5;

// ================= COLORS =================
#define C_BLACK  0x0000
#define C_WHITE  0xFFFF
#define C_RED    0xF800
#define C_GREEN  0x07E0
#define C_BLUE   0x001F
#define C_CYAN   0x07FF
#define C_GRAY   0x8410
#define C_YELLOW 0xFFE0

// ================= TYPES (must come before any function) =================
struct Note { uint16_t f1, f2, ms; };  // sweep f1 -> f2 Hz; f1 = 0 is a pause; ms = 0 ends
struct Slot { double sum = 0, sumSq = 0; int n = 0, ones = 0, zeros = 0; };

enum { T_MEMORY, T_BTN_DONE, T_BTN_TALK, T_DISPLAY, T_SPEAKER, T_MIC, T_PLAYBACK,
       T_PIR_LEFT, T_PIR_RIGHT, T_CAMERA, T_CAM_MOTION, T_WIFI, NUM_TESTS };
enum { R_NOT_RUN = 0, R_PASS, R_FAIL, R_SKIP };

const char *TEST_NAMES[NUM_TESTS] = {
  "Memory (PSRAM)", "DONE button", "TALK button", "Display", "Speaker", "Mic hears sound",
  "Mic playback", "Left motion sensor", "Right motion sensor", "Camera image", "Camera motion", "Wi-Fi radio"
};
uint8_t results[NUM_TESTS];
String notes[NUM_TESTS];

// ================= GLOBALS =================
Arduino_DataBus *bus = new Arduino_ESP32SPI(TFT_DC, TFT_CS, TFT_SCK, TFT_MOSI, GFX_NOT_DEFINED);
Arduino_GFX *gfx = new Arduino_GC9A01(bus, TFT_RST, 0 /* rotation */, true /* IPS */);
Arduino_Canvas *canvas = new Arduino_Canvas(240, 240, gfx);

bool displayOk = false, audioOk = false, cameraOk = false;
bool doneUsable = true, talkUsable = true;
int   micSlot = 0;              // 0 = left slot, 1 = right slot (found by the mic test)
float voiceThreshold = 3.0;     // mic level that counts as talking (set by the mic test)
int16_t *recBuf = nullptr;

i2s_chan_handle_t txChan = nullptr, rxChan = nullptr;
static int32_t txBuf[512];      // 256 stereo frames
static int txCount = 0;

// Shared with the robot-mode tasks
volatile unsigned long camMotionMs = 0;
volatile float camMotionPos = 0;
volatile float micLevel = 0;
volatile bool  speaking = false;

const Note SND_HELLO[]  = {{600, 1200, 120}, {0, 0, 40}, {1200, 900, 90}, {900, 1500, 160}, {0, 0, 0}};
const Note SND_REPLY[]  = {{900, 700, 90}, {0, 0, 30}, {700, 1100, 110}, {0, 0, 30},
                           {1100, 800, 90}, {1300, 1600, 130}, {0, 0, 0}};
const Note SND_LISTEN[] = {{700, 1000, 80}, {0, 0, 0}};
const Note SND_DING[]   = {{1319, 1319, 140}, {0, 0, 30}, {1760, 1760, 260}, {0, 0, 0}};
const Note *volatile pendingSound = nullptr;

// ================= RESULTS =================
void setResult(int t, uint8_t r, const String &note) {
  results[t] = r;
  notes[t] = note;
  const char *tag = r == R_PASS ? "PASS" : r == R_FAIL ? "FAIL" : "SKIP";
  Serial.printf("  [%s] %s: %s\n", tag, TEST_NAMES[t], note.c_str());
}

// ================= SCREEN =================
void centerText(const char *s, int y, int size, uint16_t color) {
  if (!displayOk || !s[0]) return;
  canvas->setTextSize(size);
  canvas->setTextColor(color);
  int w = strlen(s) * 6 * size;
  canvas->setCursor(120 - w / 2, y);
  canvas->print(s);
}

void drawScreen(const char *step, const char *title, const char *l1, const char *l2,
                const char *foot, uint16_t titleColor) {
  if (!displayOk) return;
  canvas->fillScreen(C_BLACK);
  centerText(step, 44, 1, C_GRAY);
  centerText(title, 74, 2, titleColor);
  centerText(l1, 118, 1, C_WHITE);
  centerText(l2, 136, 1, C_WHITE);
  centerText(foot, 168, 1, C_YELLOW);
  canvas->flush();
}

// Same as drawScreen, and also prints the instructions to the Serial Monitor
void screen(const char *step, const char *title, const char *l1, const char *l2,
            const char *foot, uint16_t titleColor) {
  Serial.printf("\n== %s: %s ==\n", step, title);
  if (l1[0]) Serial.printf("   %s\n", l1);
  if (l2[0]) Serial.printf("   %s\n", l2);
  if (foot[0]) Serial.printf("   %s\n", foot);
  drawScreen(step, title, l1, l2, foot, titleColor);
}

// ================= BUTTONS + ANSWERS =================
bool donePressed() { return doneUsable && digitalRead(BTN_DONE) == LOW; }
bool talkPressed() { return talkUsable && digitalRead(BTN_TALK) == LOW; }

void waitButtonsReleased() {
  unsigned long t0 = millis();
  while ((donePressed() || talkPressed()) && millis() - t0 < 5000) delay(10);
  delay(60);
}

void clearSerialInput() { while (Serial.available()) Serial.read(); }

// DONE or 'y' = yes, TALK or 'n' = no
bool askYesNo(const char *step, const char *title, const char *q1, const char *q2) {
  screen(step, title, q1, q2, "DONE = yes    TALK = no", C_YELLOW);
  Serial.println("   (DONE button or type y = yes,  TALK button or type n = no)");
  clearSerialInput();
  waitButtonsReleased();
  for (;;) {
    if (donePressed()) { waitButtonsReleased(); return true; }
    if (talkPressed()) { waitButtonsReleased(); return false; }
    if (Serial.available()) {
      char c = tolower(Serial.read());
      if (c == 'y') return true;
      if (c == 'n') return false;
    }
    delay(10);
  }
}

// ================= SPEAKER (blocking, used by the audit) =================
bool initAudio() {
  // One I2S port, full duplex: mic and amp share BCLK and WS. Stereo both ways.
  i2s_chan_config_t chanCfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
  chanCfg.auto_clear = true;
  if (i2s_new_channel(&chanCfg, &txChan, &rxChan) != ESP_OK) return false;

  i2s_std_config_t cfg = {
    .clk_cfg  = I2S_STD_CLK_DEFAULT_CONFIG(SAMPLE_RATE),
    .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO),
    .gpio_cfg = {
      .mclk = I2S_GPIO_UNUSED,
      .bclk = (gpio_num_t)I2S_BCLK,
      .ws   = (gpio_num_t)I2S_WS,
      .dout = (gpio_num_t)I2S_DOUT,
      .din  = (gpio_num_t)I2S_DIN,
      .invert_flags = {.mclk_inv = false, .bclk_inv = false, .ws_inv = false},
    },
  };
  if (i2s_channel_init_std_mode(txChan, &cfg) != ESP_OK) return false;
  if (i2s_channel_init_std_mode(rxChan, &cfg) != ESP_OK) return false;
  i2s_channel_enable(txChan);
  i2s_channel_enable(rxChan);
  return true;
}

void flushTx() {
  if (txCount == 0) return;
  size_t w = 0;
  i2s_channel_write(txChan, txBuf, txCount * sizeof(int32_t), &w, portMAX_DELAY);
  txCount = 0;
}

void pushSample(float s) {            // s from -1.0 to 1.0
  s = constrain(s, -1.0f, 1.0f);
  int32_t v = (int32_t)(s * 2.0e9f);
  txBuf[txCount++] = v;
  txBuf[txCount++] = v;
  if (txCount >= 512) flushTx();
}

void playSweep(float f1, float f2, int ms) {   // f1 = 0 plays silence
  int n = SAMPLE_RATE * ms / 1000;
  if (n <= 0) return;
  int attack = SAMPLE_RATE / 200, release = SAMPLE_RATE / 40;  // 5 ms in, 25 ms out
  float phase = 0;
  for (int i = 0; i < n; i++) {
    float t = (float)i / n;
    float env = 1.0f;
    if (i < attack) env = (float)i / attack;
    else if (i > n - release) env = (float)(n - i) / release;
    float s = 0;
    if (f1 > 0) {
      float f = f1 + (f2 - f1) * t;
      phase += 2.0f * PI * f / SAMPLE_RATE;
      if (phase > 2.0f * PI) phase -= 2.0f * PI;
      s = (sinf(phase) + 0.3f * sinf(2 * phase)) / 1.3f * env * VOLUME;
    }
    pushSample(s);
  }
}

void beep() {
  if (!audioOk) return;
  playSweep(1400, 1400, 70);
  flushTx();
}

void playMelody() {                   // Ode to Joy
  const float NC = 523.25, ND = 587.33, NE = 659.25, NF = 698.46, NG = 783.99;
  const float notesHz[] = {NE, NE, NF, NG, NG, NF, NE, ND, NC, NC, ND, NE, NE, ND, ND};
  const float beats[]   = {1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1.5, 0.5, 2};
  const int BEAT_MS = 320;
  for (int i = 0; i < 15; i++) {
    int ms = (int)(beats[i] * BEAT_MS);
    playSweep(notesHz[i], notesHz[i], (int)(ms * 0.88f));
    playSweep(0, 0, (int)(ms * 0.12f));
  }
  flushTx();
}

// ================= MIC (blocking, used by the audit) =================
void addSample(Slot &s, int32_t v) {
  s.sum += v;
  s.sumSq += (double)v * v;
  s.n++;
  if (v == -1) s.ones++;
  if (v == 0) s.zeros++;
}

float slotLevel(const Slot &s) {
  if (s.n == 0) return 0;
  double mean = s.sum / s.n;
  double var = s.sumSq / s.n - mean * mean;
  return var > 0 ? sqrt(var) / 8388608.0 * 1000.0 : 0;
}

bool slotStuck(const Slot &s) {
  return s.n == 0 || s.ones > s.n * 0.9 || s.zeros > s.n * 0.9;
}

void measureMic(int ms, float &lvlL, float &lvlR, bool &stuckL, bool &stuckR) {
  static int32_t rx[512];
  Slot L, R;
  unsigned long t0 = millis();
  while (millis() - t0 < (unsigned long)ms) {
    size_t got = 0;
    i2s_channel_read(rxChan, rx, sizeof(rx), &got, portMAX_DELAY);
    for (int i = 0; i < (int)(got / 8); i++) {
      addSample(L, rx[2 * i] >> 8);
      addSample(R, rx[2 * i + 1] >> 8);
    }
  }
  lvlL = slotLevel(L);
  lvlR = slotLevel(R);
  stuckL = slotStuck(L);
  stuckR = slotStuck(R);
}

int recordMic(int maxMs, bool whileTalkHeld) {
  static int32_t rx[512];
  int maxFrames = min(maxMs, REC_SECONDS * 1000) * (SAMPLE_RATE / 1000);
  int frames = 0;
  while (frames < maxFrames) {
    if (whileTalkHeld && !talkPressed()) break;
    size_t got = 0;
    i2s_channel_read(rxChan, rx, sizeof(rx), &got, portMAX_DELAY);
    for (int i = 0; i < (int)(got / 8) && frames < maxFrames; i++) {
      recBuf[frames++] = rx[2 * i + micSlot] >> 16;
    }
  }
  if (whileTalkHeld) waitButtonsReleased();
  return frames;
}

void playRecording(int frames) {
  if (frames <= 0) return;
  double mean = 0;
  for (int i = 0; i < frames; i++) mean += recBuf[i];
  mean /= frames;
  float peak = 0;
  for (int i = 0; i < frames; i++) peak = max(peak, fabsf(recBuf[i] - (float)mean));
  Serial.printf("   Recorded %.1f s, peak %.0f\n", frames / (float)SAMPLE_RATE, peak);
  if (peak < 3) { Serial.println("   The recording was silent."); return; }
  for (int i = 0; i < frames; i++) pushSample((recBuf[i] - (float)mean) / peak * 0.4f);  // auto volume
  flushTx();
}

// ================= CAMERA =================
bool initCamera() {
  camera_config_t c = {};
  c.ledc_channel = LEDC_CHANNEL_0;
  c.ledc_timer   = LEDC_TIMER_0;
  c.pin_d0 = 11; c.pin_d1 = 9;  c.pin_d2 = 8;  c.pin_d3 = 10;
  c.pin_d4 = 12; c.pin_d5 = 18; c.pin_d6 = 17; c.pin_d7 = 16;
  c.pin_xclk = 15; c.pin_pclk = 13; c.pin_vsync = 6; c.pin_href = 7;
  c.pin_sccb_sda = 4; c.pin_sccb_scl = 5;
  c.pin_pwdn = -1; c.pin_reset = -1;
  c.xclk_freq_hz = 20000000;
  c.pixel_format = PIXFORMAT_GRAYSCALE;
  c.frame_size   = FRAMESIZE_QQVGA;     // 160x120
  c.jpeg_quality = 12;
  c.fb_count     = 2;
  c.fb_location  = CAMERA_FB_IN_PSRAM;
  c.grab_mode    = CAMERA_GRAB_LATEST;
  esp_err_t err = esp_camera_init(&c);
  if (err != ESP_OK) {
    Serial.printf("   Camera init error 0x%x\n", err);
    return false;
  }
  return true;
}

bool cameraFrameStats(float &mean, float &sd) {
  camera_fb_t *fb = esp_camera_fb_get();
  if (!fb) return false;
  size_t n = min((size_t)(fb->width * fb->height), fb->len);
  double s = 0, s2 = 0;
  for (size_t i = 0; i < n; i++) { s += fb->buf[i]; s2 += (double)fb->buf[i] * fb->buf[i]; }
  esp_camera_fb_return(fb);
  if (n == 0) return false;
  mean = s / n;
  sd = sqrt(max(0.0, s2 / n - (s / n) * (s / n)));
  return true;
}

// Grabs one frame. Returns the share of the image that changed (0..1), or -1 if no frame.
// pos = where the change was, -1 .. +1
float cameraMotion(float &pos) {
  const int GW = 32, GH = 24;
  static uint8_t prev[GH][GW];
  static bool havePrev = false;
  uint8_t cur[GH][GW];

  camera_fb_t *fb = esp_camera_fb_get();
  if (!fb) return -1;
  int bw = fb->width / GW, bh = fb->height / GH;
  for (int gy = 0; gy < GH; gy++) {
    for (int gx = 0; gx < GW; gx++) {
      uint32_t sum = 0;
      for (int y = 0; y < bh; y++) {
        const uint8_t *row = fb->buf + (gy * bh + y) * fb->width + gx * bw;
        for (int x = 0; x < bw; x++) sum += row[x];
      }
      cur[gy][gx] = sum / (bw * bh);
    }
  }
  esp_camera_fb_return(fb);

  int changed = 0;
  float sumPos = 0;
  if (havePrev) {
    for (int gy = 0; gy < GH; gy++) {
      for (int gx = 0; gx < GW; gx++) {
        if (abs(cur[gy][gx] - prev[gy][gx]) > PIXEL_CHANGE) {
          changed++;
          sumPos += USE_IMAGE_ROWS ? (float)gy / (GH - 1) : (float)gx / (GW - 1);
        }
      }
    }
  }
  memcpy(prev, cur, sizeof(cur));
  havePrev = true;
  if (changed == 0) { pos = 0; return 0; }
  pos = sumPos / changed * 2.0f - 1.0f;
  return (float)changed / (GW * GH);
}

// ================= THE TESTS =================
void testMemory() {
  screen("STEP 1 of 8", "MEMORY", "Checking chip and memory...", "", "", C_WHITE);
  uint32_t psram = ESP.getPsramSize(), flash = ESP.getFlashChipSize();
  String note = String(psram / (1024 * 1024)) + " MB PSRAM, " + String(flash / (1024 * 1024)) + " MB flash";
  if (psram >= 4UL * 1024 * 1024) setResult(T_MEMORY, R_PASS, note);
  else setResult(T_MEMORY, R_FAIL, note + " (set Tools > PSRAM > OPI PSRAM)");
  delay(1000);
}

void testButton(int test, int pin, const char *name, bool &usable) {
  if (digitalRead(pin) == LOW) {
    usable = false;
    setResult(test, R_FAIL, "reads PRESSED all the time (check for a short to GND)");
    return;
  }
  char line[40];
  snprintf(line, sizeof(line), "Press the %s button", name);
  screen("STEP 2 of 8", "BUTTONS", line, "(20 s, or type s to skip)", "", C_WHITE);
  clearSerialInput();
  unsigned long t0 = millis();
  while (millis() - t0 < 20000) {
    if (digitalRead(pin) == LOW) {
      delay(30);
      if (digitalRead(pin) == LOW) {
        unsigned long r = millis();
        while (digitalRead(pin) == LOW && millis() - r < 5000) delay(10);
        delay(60);
        usable = true;
        beep();
        setResult(test, R_PASS, "press detected");
        return;
      }
    }
    if (Serial.available() && tolower(Serial.read()) == 's') break;
    delay(10);
  }
  usable = false;
  setResult(test, R_FAIL, String("no press detected: check wires to GPIO ") + pin + " and GND");
}

void testDisplay() {
  if (!displayOk) {
    setResult(T_DISPLAY, R_FAIL, "no memory for the screen buffer (check PSRAM setting)");
    return;
  }
  screen("STEP 3 of 8", "DISPLAY", "Watch the screen:", "red, green, blue, white", "", C_WHITE);
  delay(1800);
  const uint16_t cols[] = {C_RED, C_GREEN, C_BLUE, C_WHITE};
  for (uint16_t c : cols) {
    canvas->fillScreen(c);
    canvas->flush();
    delay(800);
  }
  bool ok = askYesNo("STEP 3 of 8", "DISPLAY", "Did you see red, green, blue", "and white, clearly?");
  setResult(T_DISPLAY, ok ? R_PASS : R_FAIL, ok ? "colors seen" : "colors not seen: check display wiring and BLK");
}

void testSpeaker() {
  if (!audioOk) { setResult(T_SPEAKER, R_FAIL, "audio driver failed to start"); return; }
  screen("STEP 4 of 8", "SPEAKER", "Playing a tune...", "", "", C_WHITE);
  playMelody();
  bool ok = askYesNo("STEP 4 of 8", "SPEAKER", "Did you hear the tune", "clearly?");
  setResult(T_SPEAKER, ok ? R_PASS : R_FAIL,
            ok ? "tune heard" : "not heard: check amp DIN to GPIO 19, Vin to 5V, speaker wires");
}

void testMic() {
  if (!audioOk) {
    setResult(T_MIC, R_FAIL, "audio driver failed to start");
    setResult(T_PLAYBACK, R_SKIP, "audio not working");
    return;
  }
  screen("STEP 5 of 8", "MICROPHONE", "Stay quiet for 2 seconds...", "", "", C_WHITE);
  delay(500);
  float qL, qR;
  bool sL, sR;
  measureMic(1500, qL, qR, sL, sR);
  Serial.printf("   Quiet level  L: %.2f%s   R: %.2f%s\n", qL, sL ? " (no data)" : "", qR, sR ? " (no data)" : "");
  if (sL && sR) {
    setResult(T_MIC, R_FAIL, "no data from mic: check SD to GPIO 38, VDD to 3V3, GND, L/R to GND");
    setResult(T_PLAYBACK, R_SKIP, "mic not working");
    return;
  }

  screen("STEP 5 of 8", "MICROPHONE", "Now clap or say HELLO", "", "loudly (10 seconds)", C_WHITE);
  unsigned long t0 = millis();
  bool heard = false;
  float loud = 0;
  while (millis() - t0 < 10000) {
    float lL, lR;
    bool a, b;
    measureMic(200, lL, lR, a, b);
    char lvl[40];
    snprintf(lvl, sizeof(lvl), "Level  L: %.1f   R: %.1f", lL, lR);
    drawScreen("STEP 5 of 8", "MICROPHONE", "Now clap or say HELLO", lvl, "loudly (10 seconds)", C_WHITE);
    if (!a && lL > max(qL * 5.0f, 1.0f)) { micSlot = 0; loud = lL; heard = true; break; }
    if (!b && lR > max(qR * 5.0f, 1.0f)) { micSlot = 1; loud = lR; heard = true; break; }
  }
  if (!heard) {
    setResult(T_MIC, R_FAIL, "nothing loud heard: check the mic hole isn't covered, re-check solder joints");
    setResult(T_PLAYBACK, R_SKIP, "mic didn't hear anything");
    return;
  }
  float quiet = micSlot == 0 ? qL : qR;
  voiceThreshold = constrain(max(quiet * 4.0f, 0.8f), 0.3f, loud * 0.5f);
  setResult(T_MIC, R_PASS, String("heard you (") + (micSlot == 0 ? "L" : "R") + " slot), quiet " +
            String(quiet, 2) + ", loud " + String(loud, 1) + ", talk level set to " + String(voiceThreshold, 2));

  // Record and play back
  if (!recBuf) { setResult(T_PLAYBACK, R_SKIP, "no PSRAM for recording"); return; }
  int frames = 0;
  if (talkUsable) {
    screen("STEP 5 of 8", "MICROPHONE", "Hold TALK and say something,", "then let go", "", C_WHITE);
    waitButtonsReleased();
    unsigned long w = millis();
    while (!talkPressed() && millis() - w < 20000) delay(10);
    if (talkPressed()) {
      drawScreen("STEP 5 of 8", "RECORDING", "Talk now...", "let go of TALK when done", "", C_RED);
      frames = recordMic(REC_SECONDS * 1000, true);
    }
  }
  if (frames < SAMPLE_RATE / 4) {
    screen("STEP 5 of 8", "RECORDING", "Say something now...", "(recording 3 seconds)", "", C_RED);
    delay(300);
    frames = recordMic(3000, false);
  }
  screen("STEP 5 of 8", "MICROPHONE", "Playing it back...", "", "", C_WHITE);
  playRecording(frames);
  bool ok = askYesNo("STEP 5 of 8", "MICROPHONE", "Did you hear your own voice", "played back?");
  setResult(T_PLAYBACK, ok ? R_PASS : R_FAIL, ok ? "recording played back" : "playback not heard");
}

void waitPirWarmup() {
  if (millis() >= PIR_WARMUP_MS) return;
  Serial.println("\n== STEP 6 of 8: MOTION SENSORS ==\n   Warming up, please stay still...");
  while (millis() < PIR_WARMUP_MS) {
    char l[40];
    snprintf(l, sizeof(l), "Warming up: %lu s", (PIR_WARMUP_MS - millis()) / 1000 + 1);
    drawScreen("STEP 6 of 8", "MOTION SENSORS", "Please stay still", l, "", C_WHITE);
    delay(250);
  }
}

void testPir(int test, int pin, int otherPin, const char *side) {
  unsigned long t0 = millis();
  if (digitalRead(pin) == HIGH) {   // its output stays on ~3 s after any movement
    drawScreen("STEP 6 of 8", "MOTION SENSORS", "Stay still a moment...", "", "", C_WHITE);
    while (digitalRead(pin) == HIGH && millis() - t0 < 15000) delay(50);
  }
  if (digitalRead(pin) == HIGH) {
    setResult(test, R_FAIL, "output stuck ON (check the OUT wire isn't touching 5V/3V3)");
    return;
  }
  char l1[40];
  snprintf(l1, sizeof(l1), "Wave at the %s sensor", side);
  screen("STEP 6 of 8", "MOTION SENSORS", l1, "(20 seconds)", "", C_WHITE);
  bool otherSaw = false;
  t0 = millis();
  while (millis() - t0 < 20000) {
    if (digitalRead(pin) == HIGH) {
      beep();
      setResult(test, R_PASS, "saw you");
      return;
    }
    if (digitalRead(otherPin) == HIGH) otherSaw = true;
    delay(20);
  }
  setResult(test, R_FAIL, otherSaw ? "only the other sensor reacted (left/right swapped?)"
                                   : "no signal: check VCC to 5V, GND, OUT wire");
}

void testCamera() {
  screen("STEP 7 of 8", "CAMERA", "Starting the camera...", "", "", C_WHITE);
  cameraOk = initCamera();
  if (!cameraOk) {
    setResult(T_CAMERA, R_FAIL, "camera didn't start: re-seat the ribbon cable");
    setResult(T_CAM_MOTION, R_SKIP, "camera not working");
    return;
  }
  int frames = 0;
  float mean = 0, sd = 0;
  unsigned long t0 = millis();
  while (millis() - t0 < 2000) {
    float m, s;
    if (cameraFrameStats(m, s)) { frames++; mean = m; sd = s; }
  }
  float fps = frames / 2.0f;
  bool imgOk = frames >= 6 && sd > 2.0f;
  setResult(T_CAMERA, imgOk ? R_PASS : R_FAIL,
            String(fps, 1) + " frames/s, brightness " + String(mean, 0) + ", detail " + String(sd, 1) +
            (imgOk ? "" : " (too few frames or a blank image: is the lens covered?)"));
  if (frames == 0) { setResult(T_CAM_MOTION, R_SKIP, "no frames"); return; }

  float pos;
  for (int i = 0; i < 15; i++) cameraMotion(pos);   // let exposure settle
  screen("STEP 7 of 8", "CAMERA", "Wave your hand in front", "of the camera (15 seconds)", "", C_WHITE);
  t0 = millis();
  while (millis() - t0 < 15000) {
    if (cameraMotion(pos) >= MOTION_TRIGGER) {
      beep();
      setResult(T_CAM_MOTION, R_PASS, "movement detected");
      return;
    }
  }
  setResult(T_CAM_MOTION, R_FAIL, "no movement seen (try better light)");
}

void testWifi() {
  screen("STEP 8 of 8", "WI-FI", "Scanning for networks...", "", "", C_WHITE);
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();
  int n = WiFi.scanNetworks();
  if (n > 0) {
    int best = 0;
    for (int i = 1; i < n; i++) if (WiFi.RSSI(i) > WiFi.RSSI(best)) best = i;
    setResult(T_WIFI, R_PASS, String(n) + " networks found, strongest: " + WiFi.SSID(best) +
              " (" + WiFi.RSSI(best) + " dBm)");
  } else {
    setResult(T_WIFI, R_FAIL, "no networks found (antenna or radio problem)");
  }
  WiFi.scanDelete();
  WiFi.mode(WIFI_OFF);   // not needed in robot mode; also avoids false motion-sensor triggers
}

void showSummary() {
  int pass = 0, total = 0;
  for (int i = 0; i < NUM_TESTS; i++) {
    if (results[i] == R_PASS || results[i] == R_FAIL) total++;
    if (results[i] == R_PASS) pass++;
  }
  Serial.println("\n================ AUDIT SUMMARY ================");
  for (int i = 0; i < NUM_TESTS; i++) {
    const char *tag = results[i] == R_PASS ? "PASS" : results[i] == R_FAIL ? "FAIL" : "SKIP";
    Serial.printf("  %-20s %s  %s\n", TEST_NAMES[i], tag, notes[i].c_str());
  }
  Serial.printf("  %d of %d tests passed\n", pass, total);
  Serial.println("Press DONE (or type y and Enter) to start robot mode. Press RST to run the audit again.");

  if (!displayOk) return;
  canvas->fillScreen(C_BLACK);
  char title[32];
  snprintf(title, sizeof(title), "AUDIT: %d / %d PASSED", pass, total);
  centerText(title, 30, 1, pass == total ? C_GREEN : C_YELLOW);
  for (int i = 0; i < NUM_TESTS; i++) {
    int y = 46 + i * 12;
    canvas->setTextSize(1);
    canvas->setTextColor(C_WHITE);
    canvas->setCursor(40, y);
    canvas->print(TEST_NAMES[i]);
    uint16_t col = results[i] == R_PASS ? C_GREEN : results[i] == R_FAIL ? C_RED : C_GRAY;
    canvas->setTextColor(col);
    canvas->setCursor(170, y);
    canvas->print(results[i] == R_PASS ? "PASS" : results[i] == R_FAIL ? "FAIL" : "SKIP");
  }
  centerText("DONE = start robot", 200, 1, C_YELLOW);
  canvas->flush();
}

void waitForStart() {
  clearSerialInput();
  waitButtonsReleased();
  unsigned long t0 = millis();
  while (millis() - t0 < 120000) {         // starts by itself after 2 minutes
    if (donePressed()) { waitButtonsReleased(); return; }
    if (Serial.available()) { clearSerialInput(); return; }
    delay(10);
  }
}

// ================= ROBOT MODE TASKS =================
void playSound(const Note *s) { if (audioOk) pendingSound = s; }

// Core 0: mic loudness + sounds
void audioTask(void *) {
  static int32_t rx[512], tx[512];   // 256 stereo frames = 16 ms
  const Note *seq = nullptr;
  int idx = 0;
  uint32_t pos = 0;
  float phase = 0;
  unsigned long quietUntil = 0;

  for (;;) {
    size_t got = 0;
    i2s_channel_read(rxChan, rx, sizeof(rx), &got, portMAX_DELAY);
    int frames = got / 8;

    if (frames > 0 && !speaking && millis() > quietUntil) {
      double mean = 0, acc = 0;
      for (int i = 0; i < frames; i++) mean += (rx[2 * i + micSlot] >> 8);
      mean /= frames;
      for (int i = 0; i < frames; i++) { double v = (rx[2 * i + micSlot] >> 8) - mean; acc += v * v; }
      float level = sqrt(acc / frames) / 8388608.0 * 1000.0;
      micLevel = max(level, micLevel * 0.85f);
    } else {
      micLevel = 0;
    }

    if (pendingSound) {
      seq = pendingSound;
      pendingSound = nullptr;
      idx = 0; pos = 0; phase = 0;
      speaking = true;
    }
    if (seq) {
      for (int i = 0; i < 256; i++) {
        float s = 0;
        if (seq[idx].ms > 0) {
          const Note &nt = seq[idx];
          uint32_t len = (uint32_t)nt.ms * SAMPLE_RATE / 1000;
          float t = (float)pos / len;
          if (nt.f1 > 0) {
            float f = nt.f1 + (float)(nt.f2 - nt.f1) * t;
            phase += 2.0f * PI * f / SAMPLE_RATE;
            if (phase > 2.0f * PI) phase -= 2.0f * PI;
            float env = min(1.0f, min(t, 1.0f - t) * 10.0f);
            s = sinf(phase) * env * VOLUME;
          }
          if (++pos >= len) { pos = 0; idx++; }
        }
        int32_t v = (int32_t)(s * 2.0e9f);
        tx[2 * i] = v;
        tx[2 * i + 1] = v;
      }
      size_t wrote = 0;
      i2s_channel_write(txChan, tx, sizeof(tx), &wrote, portMAX_DELAY);
      if (seq[idx].ms == 0) {
        seq = nullptr;
        speaking = false;
        quietUntil = millis() + 400;   // don't mistake our own echo for you talking
      }
    }
  }
}

// Core 0: camera movement
void cameraTask(void *) {
  for (;;) {
    float pos = 0;
    float amt = cameraMotion(pos);
    if (amt >= MOTION_TRIGGER) {
      camMotionPos = FLIP_LOOK ? -pos : pos;
      camMotionMs = millis();
    }
    vTaskDelay(pdMS_TO_TICKS(10));
  }
}

void startRobotMode() {
  Serial.println("\n=== ROBOT MODE ===");
  Serial.println("Hold TALK = listening, DONE = 'I did it'. Wave or talk to it. Press RST to audit again.");
  if (audioOk) xTaskCreatePinnedToCore(audioTask, "audio", 8192, NULL, 3, NULL, 0);
  if (cameraOk) xTaskCreatePinnedToCore(cameraTask, "camera", 8192, NULL, 1, NULL, 0);
}

// ================= EYES =================
const int EYE_W = 60, EYE_H = 80, EYE_R = 18, EYE_GAP = 34, MAX_LOOK = 25;

float blinkCurve(unsigned long now, unsigned long start, unsigned long dur) {
  long dt = (long)(now - start);
  if (dt < 0 || dt >= (long)dur) return 1.0f;
  float p = (float)dt / dur;
  return max(0.08f, fabsf(p * 2.0f - 1.0f));
}

float winkCurve(unsigned long now, unsigned long start, unsigned long dur) {
  long dt = (long)(now - start);
  if (dt < 0 || dt >= (long)dur) return 1.0f;
  float p = (float)dt / dur;
  if (p < 0.25f) return max(0.08f, 1.0f - p * 4.0f);
  if (p < 0.70f) return 0.08f;
  return max(0.08f, (p - 0.70f) / 0.30f);
}

void drawEye(int cx, int cy, float open, bool happy, float scale) {
  int w = (int)(EYE_W * scale);
  int h = max(6, (int)(EYE_H * scale * open));
  int r = min((int)(EYE_R * scale), h / 2);
  canvas->fillRoundRect(cx - w / 2, cy - h / 2, w, h, r, C_CYAN);
  if (happy && open > 0.5f) {
    canvas->fillCircle(cx, cy + h / 2 + w / 4, (int)(w * 0.7f), C_BLACK);  // smiling eye
  }
}

void drawEyes(float lookX, float openL, float openR, bool happy, float scale) {
  if (!displayOk) { delay(30); return; }
  canvas->fillScreen(C_BLACK);
  int offset = EYE_GAP / 2 + EYE_W / 2;
  drawEye(120 - offset + (int)lookX, 120, openL, happy, scale);
  drawEye(120 + offset + (int)lookX, 120, openR, happy, scale);
  canvas->flush();
}

// ================= SETUP: THE AUDIT =================
void setup() {
  Serial.begin(115200);
  delay(800);
  Serial.println("\n\n########## ROBOT HARDWARE AUDIT ##########");

  pinMode(TFT_BLK, OUTPUT);
  digitalWrite(TFT_BLK, HIGH);
  pinMode(BTN_TALK, INPUT_PULLUP);
  pinMode(BTN_DONE, INPUT_PULLUP);
  pinMode(PIR_LEFT, INPUT_PULLDOWN);
  pinMode(PIR_RIGHT, INPUT_PULLDOWN);
  randomSeed(esp_random());

  displayOk = canvas->begin();
  if (!displayOk) Serial.println("Screen buffer could not be created. Follow along in this Serial Monitor.");
  recBuf = (int16_t *)ps_malloc(REC_SECONDS * SAMPLE_RATE * sizeof(int16_t));
  audioOk = initAudio();
  if (!audioOk) Serial.println("Audio driver failed to start.");

  testMemory();                                          // 1
  testButton(T_BTN_DONE, BTN_DONE, "DONE", doneUsable);  // 2
  testButton(T_BTN_TALK, BTN_TALK, "TALK", talkUsable);
  testDisplay();                                         // 3
  testSpeaker();                                         // 4
  testMic();                                             // 5
  waitPirWarmup();                                       // 6
  testPir(T_PIR_LEFT, PIR_LEFT, PIR_RIGHT, "LEFT");
  testPir(T_PIR_RIGHT, PIR_RIGHT, PIR_LEFT, "RIGHT");
  testCamera();                                          // 7
  testWifi();                                            // 8

  showSummary();
  waitForStart();
  startRobotMode();
}

// ================= LOOP: ROBOT MODE =================
void loop() {
  static float lookX = 0, targetLook = 0, eyeScale = 1;
  static unsigned long nextBlink = 0, blinkStart = 0, nextGlance = 0;
  static unsigned long lastSeenMs = 0, lastReactMs = 0;
  static unsigned long winkStart = 0, happyFrom = 0, happyUntil = 0;
  static unsigned long talkStart = 0, lastVoiceMs = 0;
  static bool talking = false, talkHeld = false, doneHeld = false;
  static bool prevL = false, prevR = false;

  unsigned long now = millis();

  // ---- Buttons ----
  bool talkNow = talkPressed(), doneNow = donePressed();
  if (talkNow && !talkHeld) {
    Serial.println("TALK pressed: listening...");
    playSound(SND_LISTEN);
  }
  if (!talkNow && talkHeld) {
    Serial.println("TALK released: replying (real answers come with the AI backend)");
    playSound(SND_REPLY);
    happyFrom = now + 150;
    happyUntil = now + 1400;
  }
  talkHeld = talkNow;
  if (doneNow && !doneHeld) {
    Serial.println("DONE pressed: marked as done!");
    playSound(SND_DING);
    happyFrom = now;
    happyUntil = now + 1800;
    winkStart = now + 200;
  }
  doneHeld = doneNow;

  // ---- Motion sensors ----
  bool rawL = digitalRead(PIR_LEFT), rawR = digitalRead(PIR_RIGHT);
  if (rawL != prevL || rawR != prevR) {
    Serial.printf("Motion sensors: LEFT=%s  RIGHT=%s\n", rawL ? "ON" : "off", rawR ? "ON" : "off");
    prevL = rawL;
    prevR = rawR;
  }
  bool sideNeg = SWAP_PIR_SIDES ? rawR : rawL;   // left side of the screen
  bool sidePos = SWAP_PIR_SIDES ? rawL : rawR;
  bool pirOn = now > PIR_WARMUP_MS && (rawL || rawR);

  // ---- Camera ----
  bool camOn = camMotionMs != 0 && now - camMotionMs < 400;

  // ---- React to you ----
  if (camOn || pirOn) {
    if (camOn) targetLook = camMotionPos * MAX_LOOK;
    else targetLook = (sideNeg && !sidePos) ? -MAX_LOOK : (sidePos && !sideNeg) ? MAX_LOOK : 0;

    bool arrived = (lastSeenMs == 0) || (now - lastSeenMs > HELLO_AFTER_AWAY);
    if (arrived && !speaking) {
      lastReactMs = now;
      winkStart  = now + 250;
      happyFrom  = now + 800;
      happyUntil = now + 2200;
      playSound(SND_HELLO);
      Serial.printf("Hello! I see you (%s)\n", camOn ? "camera" : "motion sensor");
    } else if (now - lastReactMs > WINK_COOLDOWN) {
      lastReactMs = now;
      winkStart = now + 150;
    }
    lastSeenMs = now;
  } else if (now - lastSeenMs > 2000 && (long)(now - nextGlance) >= 0) {
    targetLook = random(-1, 2) * 15;
    nextGlance = now + random(3000, 7000);
  }

  // ---- Listen to you (voice) ----
  float lvl = micLevel;
  if (!talkHeld) {
    if (lvl > voiceThreshold) {
      if (!talking) { talking = true; talkStart = now; Serial.println("Listening..."); }
      lastVoiceMs = now;
    } else if (talking && now - lastVoiceMs > 700) {
      talking = false;
      if (lastVoiceMs - talkStart > 300 && !speaking) {
        playSound(SND_REPLY);
        happyFrom = now;
        happyUntil = now + 1200;
        Serial.println("Beep boop! (real answers come with the AI backend)");
      }
    }
  }
  float targetScale = 1.0f;
  if (talkHeld) targetScale = 1.15f;
  else if (talking) targetScale = 1.0f + constrain((lvl / voiceThreshold - 1.0f) * 0.05f, 0.05f, 0.2f);
  eyeScale += (targetScale - eyeScale) * 0.3f;

  // ---- Blink and draw ----
  if ((long)(now - nextBlink) >= 0) {
    blinkStart = now;
    nextBlink = now + random(2500, 6000);
  }
  lookX += (targetLook - lookX) * 0.2f;

  float openL = blinkCurve(now, blinkStart, 160);
  float openR = min(openL, winkCurve(now, winkStart, 500));
  bool happy = (long)(now - happyFrom) >= 0 && (long)(now - happyUntil) < 0;

  drawEyes(lookX, openL, openR, happy, eyeScale);
}
