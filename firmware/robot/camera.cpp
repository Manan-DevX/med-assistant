// Camera: audit initCamera, but JPEG QVGA. Frames are sent only while online, at g_camFps.
#include "state.h"
#include "esp_camera.h"

bool cameraInit() {
  camera_config_t c = {};
  c.ledc_channel = LEDC_CHANNEL_0;
  c.ledc_timer   = LEDC_TIMER_0;
  c.pin_d0 = 11; c.pin_d1 = 9;  c.pin_d2 = 8;  c.pin_d3 = 10;
  c.pin_d4 = 12; c.pin_d5 = 18; c.pin_d6 = 17; c.pin_d7 = 16;
  c.pin_xclk = 15; c.pin_pclk = 13; c.pin_vsync = 6; c.pin_href = 7;
  c.pin_sccb_sda = 4; c.pin_sccb_scl = 5;
  c.pin_pwdn = -1; c.pin_reset = -1;
  c.xclk_freq_hz = 20000000;
  c.pixel_format = PIXFORMAT_JPEG;
  c.frame_size   = FRAMESIZE_QVGA;      // 320x240, sensor-native orientation (laptop rotates)
  c.jpeg_quality = 12;
  c.fb_count     = 2;
  c.fb_location  = CAMERA_FB_IN_PSRAM;
  c.grab_mode    = CAMERA_GRAB_LATEST;
  esp_err_t err = esp_camera_init(&c);
  if (err != ESP_OK) {
    logf("camera init error 0x%x", err);
    return false;
  }
  return true;
}

void cameraTask(void *) {
  uint32_t lastSent = 0, skipped = 0, sent = 0, lastReport = 0;
  for (;;) {
    int fps = g_camFps;
    if (!g_cameraOk || fps <= 0 || !linkOnline()) { vTaskDelay(pdMS_TO_TICKS(50)); continue; }
    uint32_t period = 1000 / fps;
    uint32_t now = millis();
    if (now - lastSent < period) { vTaskDelay(pdMS_TO_TICKS(min<uint32_t>(period - (now - lastSent), 20))); continue; }
    camera_fb_t *fb = esp_camera_fb_get();
    if (!fb) { vTaskDelay(pdMS_TO_TICKS(20)); continue; }
    // Backpressure: keep >= 6 KB of UART TX room for MIC + JSON; skip the frame otherwise.
    if (fb->format == PIXFORMAT_JPEG && fb->len > 0 && fb->len < 60000 &&
        sendFrameIfRoom(FT_JPG, fb->buf, fb->len, 6144)) {
      sent++;
      lastSent = now;
    } else {
      skipped++;
      lastSent = now - period / 2;   // retry a little sooner
    }
    esp_camera_fb_return(fb);
    if (skipped && millis() - lastReport > 10000) {
      logf("camera: %lu sent, %lu skipped (uart busy)", (unsigned long)sent, (unsigned long)skipped);
      lastReport = millis();
      skipped = 0;
    }
  }
}
