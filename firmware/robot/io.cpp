// Buttons, motion sensors, RGB LED, link state (hello / hb), persisted settings.
#include "state.h"
#include <Preferences.h>
#include "esp_system.h"

// ---------------- Settings (NVS) ----------------
void settingsLoad() {
  Preferences p;
  p.begin("sunny", true);
  g_cfg.volume  = constrain(p.getFloat("vol", 0.6f), 0.0f, VOLUME_MAX);
  g_cfg.micGain = constrain(p.getFloat("gain", 8.0f), 0.1f, 64.0f);
  g_cfg.pirSwap = p.getBool("swap", false);
  g_cfg.camFps  = constrain(p.getInt("fps", 2), 0, 10);
  g_cfg.led     = p.getBool("led", true);
  p.end();
  g_camFps = g_cfg.camFps;
}

void settingsSave() {
  Preferences p;
  p.begin("sunny", false);
  p.putFloat("vol", g_cfg.volume);
  p.putFloat("gain", g_cfg.micGain);
  p.putBool("swap", g_cfg.pirSwap);
  p.putInt("fps", g_cfg.camFps);
  p.putBool("led", g_cfg.led);
  p.end();
}

void ioInitPins() {
  pinMode(TFT_BLK, OUTPUT);
  digitalWrite(TFT_BLK, HIGH);
  pinMode(BTN_TALK, INPUT_PULLUP);
  pinMode(BTN_DONE, INPUT_PULLUP);
  pinMode(PIR_LEFT, INPUT_PULLDOWN);
  pinMode(PIR_RIGHT, INPUT_PULLDOWN);
}

const char *resetReasonStr() {
  switch (esp_reset_reason()) {
    case ESP_RST_POWERON:  return "POWERON";
    case ESP_RST_BROWNOUT: return "BROWNOUT";
    case ESP_RST_SW:       return "SW";
    case ESP_RST_PANIC:    return "PANIC";
    case ESP_RST_INT_WDT:
    case ESP_RST_TASK_WDT:
    case ESP_RST_WDT:      return "WDT";
    default:               return "OTHER";
  }
}

void sendHello() {
  char b[160];
  snprintf(b, sizeof(b), "{\"t\":\"hello\",\"fw\":\"%s\",\"reset\":\"%s\",\"psram\":%lu,\"mic_slot\":%d}",
           FW_VERSION, resetReasonStr(), (unsigned long)ESP.getPsramSize(), (int)g_micSlot);
  sendJson(b);
}

static void sendBtn(const char *name, bool down) {
  char b[64];
  snprintf(b, sizeof(b), "{\"t\":\"btn\",\"name\":\"%s\",\"state\":\"%s\"}", name, down ? "down" : "up");
  sendJson(b);
}

struct Debounce {
  int pin;
  bool stable, cand;
  uint32_t since;
};

// returns +1 pressed, -1 released, 0 no change
static int pollButton(Debounce &d, uint32_t now) {
  bool raw = digitalRead(d.pin) == LOW;
  if (raw != d.cand) { d.cand = raw; d.since = now; }
  if (d.cand != d.stable && now - d.since >= 30) {
    d.stable = d.cand;
    return d.stable ? 1 : -1;
  }
  return 0;
}

static void ledApply(uint8_t r, uint8_t g, uint8_t b) {
  static int lr = -1, lg = -1, lb = -1;
  if (r == lr && g == lg && b == lb) return;
  lr = r; lg = g; lb = b;
  rgbLedWrite(RGB_PIN, r, g, b);
}

void ioTask(void *) {
  Debounce talk = {BTN_TALK, false, false, 0}, done = {BTN_DONE, false, false, 0};
  bool pirPrevL = false, pirPrevR = false, pirL = false, pirR = false;
  int repL = 0, repR = 0;            // last reported (after swap)
  uint32_t lastPir = 0, lastHello = 0, lastHb = 0;
  bool wasOnline = false;
  bool warmLogged = false;

  for (;;) {
    uint32_t now = millis();
    bool online = linkOnline();

    // ---- Link state ----
    if (online != wasOnline) {
      wasOnline = online;
      if (online) { sendHello(); logf("link online"); }   // extra hello so a laptop that sent cfg first still gets it
      else { spkAbort(); logf("link offline"); }
    }
    if (!online && now - lastHello >= 2000) { lastHello = now; sendHello(); }

    // ---- Deferred settings save (flash write stalls the UART RX ISR: never during playback) ----
    if (g_cfgDirty && !spkActive()) { g_cfgDirty = false; settingsSave(); }
    if (now - lastHb >= 1000) {
      lastHb = now;
      char b[128];
      snprintf(b, sizeof(b), "{\"t\":\"hb\",\"mic\":%.4f,\"spk_buf_ms\":%d,\"up\":%lu,\"warm\":%s}",
               (float)g_micRms, spkBufferedMs(), (unsigned long)(now / 1000), g_pirWarm ? "true" : "false");
      sendJson(b);
    }

    // ---- Buttons (10 ms poll, 30 ms debounce) ----
    int ev = pollButton(talk, now);
    if (ev > 0) {
      g_talkHeld = true;
      spkAbort();                       // TALK while speaking: abort locally, spk_done first, then btn
      sendBtn("talk", true);
      if (!online) playTone(SND_LISTEN);
    } else if (ev < 0) {
      g_talkHeld = false;
      sendBtn("talk", false);
      if (!online) { playTone(SND_REPLY); eyesFlash(EX_HAPPY, 1300, false); }
    }
    ev = pollButton(done, now);
    if (ev > 0) {
      sendBtn("done", true);
      if (!online) { playTone(SND_DING); eyesFlash(EX_HAPPY, 1800, true); }
    } else if (ev < 0) {
      sendBtn("done", false);
    }

    // ---- Motion sensors (50 ms poll, HIGH/LOW must hold on two polls) ----
    if (now - lastPir >= 50) {
      lastPir = now;
      bool rl = digitalRead(PIR_LEFT), rr = digitalRead(PIR_RIGHT);
      if (rl == pirPrevL) pirL = rl;
      if (rr == pirPrevR) pirR = rr;
      pirPrevL = rl; pirPrevR = rr;
      g_pirWarm = now >= PIR_WARMUP_MS;
      bool left = g_cfg.pirSwap ? pirR : pirL;
      bool right = g_cfg.pirSwap ? pirL : pirR;
      if (g_pirWarm) {
        if (!warmLogged) { warmLogged = true; logf("pir warm"); }
        g_pirLook = (left && !right) ? -1 : (right && !left) ? 1 : 0;
        if (left != repL || right != repR) {
          repL = left; repR = right;
          char b[48];
          snprintf(b, sizeof(b), "{\"t\":\"pir\",\"left\":%d,\"right\":%d}", repL, repR);
          sendJson(b);
        }
      }
    }

    // ---- RGB LED ----
    if (!g_cfg.led) ledApply(0, 0, 0);
    else if (!online) ledApply(6, 0, 0);
    else if (spkActive()) ledApply(0, 40, 0);
    else if (g_talkHeld || eyesExpr() == EX_LISTENING) ledApply(0, 0, 50);
    else ledApply(g_ledR, g_ledG, g_ledB);

    vTaskDelay(pdMS_TO_TICKS(10));
  }
}
