// Shared pins, types and globals for the Sunny robot firmware.
// Types live here (not in robot.ino) because of the Arduino auto-prototype quirk.
#pragma once
#include <Arduino.h>

#define FW_VERSION "1.0"

// ---------------- Pins (do not change: see files/PROJECT_BRIEF.md section 3) ----------------
#define TFT_SCK    14
#define TFT_MOSI   3
#define TFT_RST    21
#define TFT_DC     41
#define TFT_CS     42
#define TFT_BLK    2
#define PIR_LEFT   1     // left sensor as you face the robot
#define PIR_RIGHT  47
#define BTN_TALK   45
#define BTN_DONE   0     // also BOOT: holding it during reset enters download mode
#define I2S_BCLK   39
#define I2S_WS     40
#define I2S_DOUT   19
#define I2S_DIN    38
#define RGB_PIN    48

#define SAMPLE_RATE   16000
#define MIC_FRAME     320                 // samples per MIC frame (20 ms)
#define SPK_RING_SAMPLES (SAMPLE_RATE * 4) // 4 s int16 ring in PSRAM
#define SPK_PREBUFFER (SAMPLE_RATE * 150 / 1000)
#define PIR_WARMUP_MS 35000UL
#define LINK_TIMEOUT_MS 10000UL
#define VOLUME_MAX 0.75f

// ---------------- Serial framing ----------------
enum FrameType : uint8_t { FT_JSON = 0x01, FT_MIC = 0x02, FT_JPG = 0x03, FT_SPK = 0x04, FT_LOG = 0x05 };

// ---------------- Types ----------------
struct Note { uint16_t f1, f2, ms; };   // sweep f1 -> f2 Hz; f1 = 0 is a pause; ms = 0 ends

enum Expr : uint8_t {
  EX_NEUTRAL = 0, EX_HAPPY, EX_SAD, EX_SURPRISED, EX_ANGRY, EX_SLEEPY,
  EX_LOVE, EX_THINKING, EX_LISTENING, EX_TALKING, EX_WINK, EX_COUNT
};

enum Icon : uint8_t { ICON_NONE = 0, ICON_PILL, ICON_CHECK, ICON_HEART };

struct Settings {
  float volume;    // 0..0.75
  float micGain;   // linear gain applied after >>8 (24-bit -> 16-bit is /256)
  bool  pirSwap;
  int   camFps;    // 0 / 2 / 8
  bool  led;
};

// ---------------- Globals (defined in robot.ino) ----------------
extern Settings g_cfg;                 // persisted settings
extern volatile int  g_camFps;         // runtime camera fps (cfg or cam message)
extern volatile bool g_cfgSeen;        // a cfg was received at least once
extern volatile bool g_cfgDirty;       // settings changed; io task saves them to NVS when the speaker is idle
extern volatile uint32_t g_lastRxMs;   // millis() of the last valid laptop frame
extern volatile bool g_displayOk, g_audioOk, g_cameraOk;
extern volatile int  g_micSlot;
extern volatile int  g_pirLook;        // -1 / 0 / +1 (screen side) from debounced PIR, after swap
extern volatile bool g_pirWarm;
extern volatile bool g_talkHeld;
extern volatile uint8_t g_ledR, g_ledG, g_ledB;  // laptop-chosen idle color

bool linkOnline();

// proto.cpp
void protoInit();
bool sendFrame(uint8_t type, const uint8_t *payload, size_t len, uint32_t waitMs = 100);
bool sendFrameIfRoom(uint8_t type, const uint8_t *payload, size_t len, size_t reserve);
void sendJson(const char *json);
void logf(const char *fmt, ...);
void rxTask(void *);

// audio.cpp
bool audioInit();
int  audioDetectMicSlot(float &lvlL, float &lvlR, bool &stuckL, bool &stuckR);
void audioTask(void *);
void spkStart();
void spkEnd();
void spkPush(const int16_t *s, int n);
bool spkAbort();                 // flush; returns true (and sends spk_done) if a session was open
bool spkActive();
int  spkBufferedMs();
void playTone(const Note *seq);
const Note *toneByName(const char *name);
extern const Note SND_HELLO[], SND_REPLY[], SND_LISTEN[], SND_DING[], SND_ERROR[];
extern volatile float g_micRms;  // 0..1 of the 16-bit signal after gain
extern volatile float g_spkEnv;  // 0..1 speaker envelope (pre-volume)
extern volatile bool  g_tonePlaying;

// camera.cpp
bool cameraInit();
void cameraTask(void *);

// eyes.cpp
bool eyesBegin();
void eyesBootScreen(const char *line2);
void eyesFrame();
void eyesSetExpr(int ex);
void eyesSetLook(float x);
void eyesSetText(const char *l1, const char *l2, int icon, uint32_t ms);
void eyesFlash(int ex, uint32_t ms, bool wink);
int  exprFromName(const char *name);
int  iconFromName(const char *name);
int  eyesExpr();

// io.cpp
void settingsLoad();
void settingsSave();
void ioInitPins();
void ioTask(void *);
const char *resetReasonStr();
void sendHello();
