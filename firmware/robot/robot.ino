/*
  Sunny - ElderCompanion robot firmware (ESP32-S3-N16R8, Freenove-style camera board)

  Talks to the laptop over USB serial (CH343, COM12) at 2,000,000 baud using the framed
  protocol in docs/PLAN.md. Wi-Fi is never started.

  Board: ESP32S3 Dev Module, USB CDC On Boot: Disabled, Flash 16MB, PSRAM: OPI PSRAM,
         Partition: Huge APP, Core Debug Level: None. Use firmware/flash.bat to build + upload.

  Tasks:  core 0: audio (prio 18), camera (prio 3)
          core 1: rx parser (prio 5), io/buttons/PIR/link (prio 4), eyes in loop() (prio 1)
*/
#include "state.h"
#include "esp_log.h"

Settings g_cfg = {0.6f, 8.0f, false, 2, true};
volatile int  g_camFps = 2;
volatile bool g_cfgSeen = false;
volatile bool g_cfgDirty = false;
volatile uint32_t g_lastRxMs = 0;
volatile bool g_displayOk = false, g_audioOk = false, g_cameraOk = false;
volatile int  g_micSlot = 0;
volatile int  g_pirLook = 0;
volatile bool g_pirWarm = false;
volatile bool g_talkHeld = false;
volatile uint8_t g_ledR = 0, g_ledG = 0, g_ledB = 0;

bool linkOnline() { return g_cfgSeen && (millis() - g_lastRxMs) < LINK_TIMEOUT_MS; }

void setup() {
  Serial.setRxBufferSize(16384);
  Serial.setTxBufferSize(32768);
  Serial.begin(2000000);
  Serial.setRxFIFOFull(32);   // default 120/128 leaves only ~40 us ISR margin at 2 Mbaud -> lost bytes
  esp_log_level_set("*", ESP_LOG_NONE);
  protoInit();

  ioInitPins();
  randomSeed(esp_random());
  settingsLoad();
  rgbLedWrite(RGB_PIN, 6, 0, 0);

  eyesBegin();
  eyesBootScreen("connecting...");
  uint32_t bootShown = millis();

  g_audioOk = audioInit();
  float lvlL = 0, lvlR = 0;
  bool stuckL = true, stuckR = true;
  if (g_audioOk) g_micSlot = audioDetectMicSlot(lvlL, lvlR, stuckL, stuckR);

  g_cameraOk = cameraInit();

  sendHello();
  logf("boot fw %s reset=%s psram=%lu display=%d audio=%d camera=%d", FW_VERSION, resetReasonStr(),
       (unsigned long)ESP.getPsramSize(), (int)g_displayOk, (int)g_audioOk, (int)g_cameraOk);
  logf("mic slot %d (L %.2f%s, R %.2f%s) cfg vol=%.2f gain=%.1f swap=%d fps=%d led=%d", (int)g_micSlot,
       lvlL, stuckL ? " stuck" : "", lvlR, stuckR ? " stuck" : "", g_cfg.volume, g_cfg.micGain,
       (int)g_cfg.pirSwap, g_cfg.camFps, (int)g_cfg.led);

  if (g_audioOk) xTaskCreatePinnedToCore(audioTask, "audio", 6144, NULL, 18, NULL, 0);
  if (g_cameraOk) xTaskCreatePinnedToCore(cameraTask, "camera", 4096, NULL, 3, NULL, 0);
  xTaskCreatePinnedToCore(rxTask, "rx", 8192, NULL, 5, NULL, 1);
  xTaskCreatePinnedToCore(ioTask, "io", 8192, NULL, 4, NULL, 1);   // also runs the NVS save

  while (millis() - bootShown < 1200) delay(20);   // let the boot screen be seen
}

void loop() {
  eyesFrame();
}
