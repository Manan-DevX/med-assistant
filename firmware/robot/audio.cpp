// Full-duplex I2S audio (exactly as robot_audit.ino): mic -> MIC frames, SPK ring -> amp, local tones.
#include "state.h"
#include "driver/i2s_std.h"

static i2s_chan_handle_t txChan = nullptr, rxChan = nullptr;

volatile float g_micRms = 0;
volatile float g_spkEnv = 0;
volatile bool  g_tonePlaying = false;

const Note SND_HELLO[]  = {{600, 1200, 120}, {0, 0, 40}, {1200, 900, 90}, {900, 1500, 160}, {0, 0, 0}};
const Note SND_REPLY[]  = {{900, 700, 90}, {0, 0, 30}, {700, 1100, 110}, {0, 0, 30},
                           {1100, 800, 90}, {1300, 1600, 130}, {0, 0, 0}};
const Note SND_LISTEN[] = {{700, 1000, 80}, {0, 0, 0}};
const Note SND_DING[]   = {{1319, 1319, 140}, {0, 0, 30}, {1760, 1760, 260}, {0, 0, 0}};
const Note SND_ERROR[]  = {{500, 480, 140}, {0, 0, 60}, {380, 300, 260}, {0, 0, 0}};
static const Note *volatile pendingSound = nullptr;
static volatile bool toneCancel = false;

const Note *toneByName(const char *name) {
  if (!strcmp(name, "listen")) return SND_LISTEN;
  if (!strcmp(name, "ding"))   return SND_DING;
  if (!strcmp(name, "hello"))  return SND_HELLO;
  if (!strcmp(name, "error"))  return SND_ERROR;
  return nullptr;
}

void playTone(const Note *seq) {
  if (!g_audioOk || !seq) return;
  g_tonePlaying = true;   // mutes mic right away
  pendingSound = seq;
}

// ---------------- I2S init (copied from robot_audit.ino) ----------------
static int16_t *ring = nullptr;
static SemaphoreHandle_t ringMutex = nullptr;

bool audioInit() {
  ring = (int16_t *)ps_malloc(SPK_RING_SAMPLES * sizeof(int16_t));
  if (!ring) return false;
  ringMutex = xSemaphoreCreateMutex();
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

// ---------------- Mic slot detection (audit measureMic logic) ----------------
struct SlotStat { double sum = 0, sumSq = 0; int n = 0, ones = 0, zeros = 0; };

static void addSample(SlotStat &s, int32_t v) {
  s.sum += v; s.sumSq += (double)v * v; s.n++;
  if (v == -1) s.ones++;
  if (v == 0) s.zeros++;
}
static float slotLevel(const SlotStat &s) {
  if (s.n == 0) return 0;
  double mean = s.sum / s.n, var = s.sumSq / s.n - mean * mean;
  return var > 0 ? sqrt(var) / 8388608.0 * 1000.0 : 0;
}
static bool slotStuck(const SlotStat &s) { return s.n == 0 || s.ones > s.n * 0.9 || s.zeros > s.n * 0.9; }

int audioDetectMicSlot(float &lvlL, float &lvlR, bool &stuckL, bool &stuckR) {
  static int32_t rx[512];
  SlotStat L, R;
  uint32_t t0 = millis();
  while (millis() - t0 < 600) {
    size_t got = 0;
    i2s_channel_read(rxChan, rx, sizeof(rx), &got, pdMS_TO_TICKS(200));
    if (millis() - t0 < 150) continue;   // let the mic settle
    for (int i = 0; i < (int)(got / 8); i++) {
      addSample(L, rx[2 * i] >> 8);
      addSample(R, rx[2 * i + 1] >> 8);
    }
  }
  lvlL = slotLevel(L); lvlR = slotLevel(R);
  stuckL = slotStuck(L); stuckR = slotStuck(R);
  if (stuckL && !stuckR) return 1;
  if (!stuckL && stuckR) return 0;
  return lvlR > lvlL ? 1 : 0;
}

// ---------------- Speaker ring (PSRAM), guarded by a mutex ----------------
static uint32_t wTotal = 0, rTotal = 0;      // monotonic sample counters
static uint32_t markers[8];                  // wTotal at each spk_end
static int markerCount = 0;
static volatile int openSessions = 0;   // written only under ringMutex
static bool playing = false;
static volatile uint32_t lastSpkRxMs = 0;
static volatile uint32_t micMuteUntil = 0;
static volatile bool overflowFlag = false;

static void ringLock() { xSemaphoreTake(ringMutex, portMAX_DELAY); }
static void ringUnlock() { xSemaphoreGive(ringMutex); }

void spkStart() {
  if (!ringMutex) return;
  micMuteUntil = millis() + 300;
  ringLock();
  openSessions = openSessions + 1;
  lastSpkRxMs = millis();
  ringUnlock();
}

void spkEnd() {
  if (!ringMutex) return;
  ringLock();
  if (openSessions > markerCount && markerCount < 8) markers[markerCount++] = wTotal;
  ringUnlock();
}

void spkPush(const int16_t *s, int n) {
  if (!ringMutex || n <= 0) return;
  const uint8_t *src = (const uint8_t *)s;   // may be unaligned: copy bytewise
  ringLock();
  if (openSessions > markerCount) {           // only accept audio inside an open (not yet ended) session
    uint32_t used = wTotal - rTotal;
    uint32_t room = SPK_RING_SAMPLES - used;
    if ((uint32_t)n > room) { n = room; overflowFlag = true; }
    uint32_t idx = wTotal % SPK_RING_SAMPLES;
    uint32_t first = min((uint32_t)n, SPK_RING_SAMPLES - idx);
    memcpy(ring + idx, src, first * 2);
    if ((uint32_t)n > first) memcpy(ring, src + first * 2, (n - first) * 2);
    wTotal += n;
    lastSpkRxMs = millis();
  }
  ringUnlock();
}

bool spkAbort() {
  if (!ringMutex) return false;
  toneCancel = true;
  ringLock();
  bool was = openSessions > 0;
  rTotal = wTotal;
  markerCount = 0;
  openSessions = 0;
  playing = false;
  ringUnlock();
  if (was) {
    micMuteUntil = millis() + 300;
    sendJson("{\"t\":\"spk_done\"}");
  }
  return was;
}

bool spkActive() { return openSessions > 0; }

int spkBufferedMs() {
  if (!ringMutex) return 0;
  ringLock();
  uint32_t used = wTotal - rTotal;
  ringUnlock();
  return used * 1000 / SAMPLE_RATE;
}

// Pull n samples for playback (zeros where there is no data). Returns number of spk_done to send.
static int ringPull(int16_t *out, int n) {
  int done = 0;
  ringLock();
  uint32_t avail = wTotal - rTotal;
  if (!playing && openSessions > 0 && (avail >= SPK_PREBUFFER || markerCount > 0)) playing = true;
  int k = 0;
  if (playing) {
    k = min((uint32_t)n, avail);
    uint32_t idx = rTotal % SPK_RING_SAMPLES;
    for (int i = 0; i < k; i++) {
      out[i] = ring[idx];
      if (++idx >= SPK_RING_SAMPLES) idx = 0;
    }
    rTotal += k;
    if (k < n && markerCount == 0) playing = false;   // underrun: re-prebuffer
  }
  while (markerCount > 0 && (int32_t)(rTotal - markers[0]) >= 0) {
    for (int i = 1; i < markerCount; i++) markers[i - 1] = markers[i];
    markerCount--;
    if (openSessions > 0) openSessions = openSessions - 1;
    done++;
  }
  if (openSessions == 0) playing = false;
  // safety: session open, no data and no spk_end for 8 s -> give up
  if (openSessions > 0 && markerCount == 0 && wTotal == rTotal && millis() - lastSpkRxMs > 8000) {
    done += openSessions > 0 ? 1 : 0;
    openSessions = 0;
    playing = false;
  }
  ringUnlock();
  for (int i = k; i < n; i++) out[i] = 0;
  return done;
}

// ---------------- Audio task (core 0, high priority) ----------------
void audioTask(void *) {
  static int32_t rx[MIC_FRAME * 2], tx[MIC_FRAME * 2];   // 320 stereo frames = 20 ms
  static int16_t mic[MIC_FRAME];
  static int16_t spk[MIC_FRAME];
  int micIdx = 0;
  float x1 = 0, y1 = 0;
  double sumSq = 0;
  // tone state
  const Note *seq = nullptr;
  int idx = 0;
  uint32_t pos = 0;
  float phase = 0;

  for (;;) {
    size_t got = 0;
    i2s_channel_read(rxChan, rx, sizeof(rx), &got, portMAX_DELAY);
    int frames = got / 8;
    uint32_t now = millis();

    // ---- Mic: >>8 to 24 bit, DC block, gain, saturate ----
    float gain = g_cfg.micGain / 256.0f;
    int slot = g_micSlot;
    for (int i = 0; i < frames; i++) {
      float x = (float)(rx[2 * i + slot] >> 8);
      float y = x - x1 + 0.995f * y1;
      x1 = x; y1 = y;
      float v = y * gain;
      if (v > 32767.0f) v = 32767.0f;
      if (v < -32768.0f) v = -32768.0f;
      int16_t s = (int16_t)v;
      mic[micIdx++] = s;
      sumSq += (double)s * s;
      if (micIdx >= MIC_FRAME) {
        float rms = sqrt(sumSq / MIC_FRAME) / 32768.0f;
        g_micRms = rms > g_micRms ? rms : g_micRms * 0.9f + rms * 0.1f;
        sumSq = 0;
        micIdx = 0;
        bool muted = spkActive() || g_tonePlaying || (int32_t)(now - micMuteUntil) < 0;
        if (!muted && linkOnline()) sendFrameIfRoom(FT_MIC, (const uint8_t *)mic, sizeof(mic), 256);
      }
    }

    // ---- Speaker + tones ----
    int done = ringPull(spk, MIC_FRAME);
    if (toneCancel) { toneCancel = false; seq = nullptr; }
    if (pendingSound) {
      seq = pendingSound; pendingSound = nullptr;
      idx = 0; pos = 0; phase = 0;
    }
    float vol = constrain(g_cfg.volume, 0.0f, VOLUME_MAX);
    double envAcc = 0;
    for (int i = 0; i < MIC_FRAME; i++) {
      float s = spk[i] / 32768.0f;
      envAcc += (double)s * s;
      float t = 0;
      if (seq && seq[idx].ms > 0) {
        const Note &nt = seq[idx];
        uint32_t len = (uint32_t)nt.ms * SAMPLE_RATE / 1000;
        float p = (float)pos / len;
        if (nt.f1 > 0) {
          float f = nt.f1 + (float)(nt.f2 - nt.f1) * p;
          phase += 2.0f * PI * f / SAMPLE_RATE;
          if (phase > 2.0f * PI) phase -= 2.0f * PI;
          float env = min(1.0f, min(p, 1.0f - p) * 10.0f);
          t = sinf(phase) * env;
        }
        if (++pos >= len) { pos = 0; idx++; }
      }
      float o = (s + t) * vol;
      if (o > 1.0f) o = 1.0f;
      if (o < -1.0f) o = -1.0f;
      int32_t v = (int32_t)(o * 2.0e9f);
      tx[2 * i] = v;
      tx[2 * i + 1] = v;
    }
    if (seq && seq[idx].ms == 0) seq = nullptr;
    bool toneNow = seq != nullptr || pendingSound != nullptr;
    if (g_tonePlaying && !toneNow) micMuteUntil = now + 300;
    g_tonePlaying = toneNow;
    if (spkActive()) micMuteUntil = now + 300;

    float env = sqrt(envAcc / MIC_FRAME);
    g_spkEnv = env > g_spkEnv ? env : g_spkEnv * 0.7f;

    size_t wrote = 0;
    i2s_channel_write(txChan, tx, sizeof(tx), &wrote, portMAX_DELAY);

    for (int i = 0; i < done; i++) sendJson("{\"t\":\"spk_done\"}");
    if (overflowFlag) { overflowFlag = false; logf("spk ring overflow (laptop sent too far ahead)"); }
  }
}
