// Serial framing: 0xA5 0x5A | type | len u16 LE | payload | crc16 LE (CRC-16/CCITT-FALSE over type+len+payload)
#include "state.h"
#include <ArduinoJson.h>
#include <stdarg.h>

static SemaphoreHandle_t txMutex = nullptr;
static uint32_t crcErrors = 0, badFrames = 0;   // rx task only

static uint16_t crc16(const uint8_t *d, size_t n, uint16_t crc = 0xFFFF) {
  while (n--) {
    crc ^= (uint16_t)(*d++) << 8;
    for (int i = 0; i < 8; i++) crc = (crc & 0x8000) ? (uint16_t)((crc << 1) ^ 0x1021) : (uint16_t)(crc << 1);
  }
  return crc;
}

void protoInit() { txMutex = xSemaphoreCreateMutex(); }

static void writeLocked(uint8_t type, const uint8_t *payload, size_t len) {
  uint8_t hdr[5] = {0xA5, 0x5A, type, (uint8_t)(len & 0xFF), (uint8_t)(len >> 8)};
  uint16_t crc = crc16(hdr + 2, 3);
  if (len) crc = crc16(payload, len, crc);
  uint8_t tail[2] = {(uint8_t)(crc & 0xFF), (uint8_t)(crc >> 8)};
  Serial.write(hdr, 5);
  if (len) Serial.write(payload, len);
  Serial.write(tail, 2);
}

bool sendFrame(uint8_t type, const uint8_t *payload, size_t len, uint32_t waitMs) {
  if (!txMutex || len > 65535) return false;
  if (xSemaphoreTake(txMutex, pdMS_TO_TICKS(waitMs)) != pdTRUE) return false;
  writeLocked(type, payload, len);
  xSemaphoreGive(txMutex);
  return true;
}

// Never blocks on a full UART: drops the frame if the TX ring lacks room (+reserve for others).
bool sendFrameIfRoom(uint8_t type, const uint8_t *payload, size_t len, size_t reserve) {
  if (!txMutex || len > 65535) return false;
  if (xSemaphoreTake(txMutex, pdMS_TO_TICKS(5)) != pdTRUE) return false;
  bool ok = (size_t)Serial.availableForWrite() >= len + 7 + reserve;
  if (ok) writeLocked(type, payload, len);
  xSemaphoreGive(txMutex);
  return ok;
}

void sendJson(const char *json) { sendFrame(FT_JSON, (const uint8_t *)json, strlen(json), 200); }

void logf(const char *fmt, ...) {
  char buf[200];
  va_list ap;
  va_start(ap, fmt);
  int n = vsnprintf(buf, sizeof(buf), fmt, ap);
  va_end(ap);
  if (n < 0) return;
  if (n >= (int)sizeof(buf)) n = sizeof(buf) - 1;
  sendFrame(FT_LOG, (const uint8_t *)buf, n, 200);
}

// ---------------- Incoming messages ----------------
static void handleJson(const uint8_t *p, size_t len) {
  JsonDocument doc;
  if (deserializeJson(doc, (const char *)p, len)) { badFrames++; return; }
  const char *t = doc["t"] | "";

  if (!strcmp(t, "ping")) {
    sendJson("{\"t\":\"pong\"}");
  } else if (!strcmp(t, "cfg")) {
    bool changed = false;
    if (doc["volume"].is<float>()) {
      float v = constrain(doc["volume"].as<float>(), 0.0f, VOLUME_MAX);
      if (v != g_cfg.volume) { g_cfg.volume = v; changed = true; }
    }
    if (doc["mic_gain"].is<float>()) {
      float g = constrain(doc["mic_gain"].as<float>(), 0.1f, 64.0f);
      if (g != g_cfg.micGain) { g_cfg.micGain = g; changed = true; }
    }
    if (doc["pir_swap"].is<bool>()) {
      bool s = doc["pir_swap"].as<bool>();
      if (s != g_cfg.pirSwap) { g_cfg.pirSwap = s; changed = true; }
    }
    if (doc["cam_fps"].is<int>()) {
      int f = constrain(doc["cam_fps"].as<int>(), 0, 10);
      g_camFps = f;
      if (f != g_cfg.camFps) { g_cfg.camFps = f; changed = true; }
    }
    if (doc["led"].is<bool>()) {
      bool l = doc["led"].as<bool>();
      if (l != g_cfg.led) { g_cfg.led = l; changed = true; }
    }
    // NVS write = flash write: the UART ISR is not in IRAM, so RX bytes are lost while it runs.
    // Defer it to the io task, which saves only while no SPK stream is in flight.
    if (changed) g_cfgDirty = true;
    if (!g_cfgSeen) logf("cfg received: vol=%.2f gain=%.1f swap=%d fps=%d led=%d", g_cfg.volume,
                         g_cfg.micGain, g_cfg.pirSwap, g_camFps, g_cfg.led);
    g_cfgSeen = true;
  } else if (!strcmp(t, "expr")) {
    int ex = exprFromName(doc["name"] | "neutral");
    if (ex >= 0) {
      if (ex == EX_WINK) eyesFlash(EX_WINK, 1300, true);
      else eyesSetExpr(ex);
    }
  } else if (!strcmp(t, "look")) {
    eyesSetLook(constrain(doc["x"] | 0.0f, -1.0f, 1.0f));
  } else if (!strcmp(t, "text")) {
    eyesSetText(doc["line1"] | "", doc["line2"] | "", iconFromName(doc["icon"] | "none"),
                doc["ms"] | 4000);
  } else if (!strcmp(t, "spk_start")) {
    spkStart();
  } else if (!strcmp(t, "spk_end")) {
    spkEnd();
  } else if (!strcmp(t, "spk_stop")) {
    spkAbort();
  } else if (!strcmp(t, "cam")) {
    g_camFps = constrain(doc["fps"] | 0, 0, 10);
  } else if (!strcmp(t, "led")) {
    g_ledR = constrain(doc["r"] | 0, 0, 255);
    g_ledG = constrain(doc["g"] | 0, 0, 255);
    g_ledB = constrain(doc["b"] | 0, 0, 255);
  } else if (!strcmp(t, "tone")) {
    const Note *n = toneByName(doc["name"] | "");
    if (n) playTone(n);
  }
}

static void handleFrame(uint8_t type, const uint8_t *p, size_t len) {
  g_lastRxMs = millis();
  switch (type) {
    case FT_JSON: handleJson(p, len); break;
    case FT_SPK:  spkPush((const int16_t *)p, len / 2); break;
    default: break;
  }
}

// Parser state machine with resync on magic and CRC check.
#define RX_MAX_PAYLOAD 8192
alignas(4) static uint8_t rxPayload[RX_MAX_PAYLOAD];

void rxTask(void *) {
  static uint8_t buf[1024];
  enum { S_M1, S_M2, S_TYPE, S_L1, S_L2, S_PAY, S_C1, S_C2 } st = S_M1;
  uint8_t type = 0;
  uint16_t len = 0, pos = 0, crcRx = 0;
  uint32_t lastErrLog = 0, lastErrCount = 0;

  for (;;) {
    int avail = Serial.available();
    if (avail <= 0) { vTaskDelay(1); continue; }
    size_t n = Serial.read(buf, min((int)sizeof(buf), avail));
    for (size_t i = 0; i < n; i++) {
      uint8_t b = buf[i];
      switch (st) {
        case S_M1: if (b == 0xA5) st = S_M2; break;
        case S_M2: st = (b == 0x5A) ? S_TYPE : (b == 0xA5 ? S_M2 : S_M1); break;
        case S_TYPE:
          type = b;
          st = (type >= FT_JSON && type <= FT_LOG) ? S_L1 : S_M1;
          if (st == S_M1) badFrames++;
          break;
        case S_L1: len = b; st = S_L2; break;
        case S_L2:
          len |= (uint16_t)b << 8;
          pos = 0;
          if (len > RX_MAX_PAYLOAD) { badFrames++; st = S_M1; }
          else st = len ? S_PAY : S_C1;
          break;
        case S_PAY: {
          size_t take = min((size_t)(len - pos), n - i);
          memcpy(rxPayload + pos, buf + i, take);
          pos += take;
          i += take - 1;
          if (pos >= len) st = S_C1;
          break;
        }
        case S_C1: crcRx = b; st = S_C2; break;
        case S_C2: {
          crcRx |= (uint16_t)b << 8;
          uint8_t h[3] = {type, (uint8_t)(len & 0xFF), (uint8_t)(len >> 8)};
          uint16_t c = crc16(rxPayload, len, crc16(h, 3));
          if (c == crcRx) handleFrame(type, rxPayload, len);
          else crcErrors++;
          st = S_M1;
          break;
        }
      }
    }
    uint32_t errs = crcErrors + badFrames;
    if (errs != lastErrCount && millis() - lastErrLog > 2000) {
      logf("rx errors: crc=%lu bad=%lu", (unsigned long)crcErrors, (unsigned long)badFrames);
      lastErrCount = errs;
      lastErrLog = millis();
    }
  }
}
