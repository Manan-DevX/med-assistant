// Eyes: audit style (cyan rounded rects, blink, wink, smooth look) + 11 expressions as
// parameter sets interpolated every frame, plus a text overlay. Runs from loop() on core 1.
#include "state.h"
#include <Arduino_GFX_Library.h>

static Arduino_DataBus *bus = new Arduino_ESP32SPI(TFT_DC, TFT_CS, TFT_SCK, TFT_MOSI, GFX_NOT_DEFINED);
static Arduino_GFX *gfx = new Arduino_GC9A01(bus, TFT_RST, 0 /* rotation */, true /* IPS */);
static Arduino_Canvas *canvas = new Arduino_Canvas(240, 240, gfx);

#define C_BLACK 0x0000
#define C_WHITE 0xFFFF
#define C_GRAY  0x8410

const int EYE_W = 60, EYE_H = 80, EYE_R = 18, EYE_GAP = 34, MAX_LOOK = 25;

// ---------------- Expression parameter sets ----------------
struct EyeP {
  float w, h, round;        // size multipliers; round 1 = audit radius, 2 = as round as possible
  float dy;                 // vertical offset (px)
  float lidOuter, lidInner; // top lid cut at outer / inner corner (fraction of height)
  float smile;              // 0..1 happy cut-out from below
  float squintR;            // 0..1 right eye partly closed
  float heart;              // 0..1 heart-shaped eyes
  float r, g, b;            // color 0..255
  float pulse;              // size pulse amplitude
  float lookY, lookX;       // gaze bias (px)
  float talk;               // how strongly the speaker envelope bounces the eyes
  float slowBlink;          // 0..1
};

static const EyeP EXPR[EX_COUNT] = {
  //  w     h    rnd   dy   lidO  lidI  smile sqR  heart  r    g    b    pulse lookY lookX talk slow
  {1.00, 1.00, 1.0,   0, 0.00, 0.00, 0.0, 0.0, 0.0,   0, 255, 255, 0.00,   0,   0, 0.35, 0},  // neutral
  {1.05, 0.92, 1.0,  -4, 0.00, 0.00, 1.0, 0.0, 0.0,   0, 255, 255, 0.00,   0,   0, 0.35, 0},  // happy
  {0.95, 0.85, 1.0,   8, 0.42, 0.00, 0.0, 0.0, 0.0,  40, 170, 255, 0.00,   6,   0, 0.25, 0},  // sad
  {1.12, 1.18, 2.0,  -4, 0.00, 0.00, 0.0, 0.0, 0.0,   0, 255, 255, 0.00,   0,   0, 0.35, 0},  // surprised
  {1.00, 0.85, 0.8,   2, 0.00, 0.45, 0.0, 0.0, 0.0, 255,  70,  50, 0.00,   0,   0, 0.35, 0},  // angry
  {1.05, 0.38, 1.0,  10, 0.10, 0.10, 0.0, 0.0, 0.0,   0, 200, 220, 0.00,   4,   0, 0.20, 1},  // sleepy
  {1.00, 1.00, 1.0,   0, 0.00, 0.00, 0.0, 0.0, 1.0, 255,  70, 170, 0.07,   0,   0, 0.35, 0},  // love
  {1.00, 0.95, 1.0,  -2, 0.00, 0.00, 0.0, 0.5, 0.0,   0, 255, 255, 0.00, -16,  16, 0.35, 0},  // thinking
  {1.10, 1.10, 1.1,   0, 0.00, 0.00, 0.0, 0.0, 0.0,   0, 255, 255, 0.04,   0,   0, 0.35, 0},  // listening
  {1.00, 1.00, 1.0,   0, 0.00, 0.00, 0.0, 0.0, 0.0,   0, 255, 255, 0.00,   0,   0, 1.00, 0},  // talking
  {1.03, 0.95, 1.0,  -2, 0.00, 0.00, 0.6, 0.0, 0.0,   0, 255, 255, 0.00,   0,   0, 0.35, 0},  // wink
};
static const char *EXPR_NAMES[EX_COUNT] = {"neutral", "happy", "sad", "surprised", "angry", "sleepy",
                                           "love", "thinking", "listening", "talking", "wink"};

int exprFromName(const char *name) {
  for (int i = 0; i < EX_COUNT; i++) if (!strcmp(name, EXPR_NAMES[i])) return i;
  return -1;
}

int iconFromName(const char *name) {
  if (!strcmp(name, "pill")) return ICON_PILL;
  if (!strcmp(name, "check")) return ICON_CHECK;
  if (!strcmp(name, "heart")) return ICON_HEART;
  return ICON_NONE;
}

// ---------------- Shared state (written by other tasks) ----------------
static portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;
static volatile int baseExpr = EX_NEUTRAL;
static volatile float lookTarget = 0;
static volatile int flashExpr = -1;
static volatile uint32_t flashUntil = 0, winkReq = 0;
static volatile bool winkPending = false;
static char txt1[64], txt2[64];
static volatile int txtIcon = 0;
static volatile uint32_t txtUntil = 0;
static volatile bool txtOn = false;

int eyesExpr() {
  int f = flashExpr;
  if (f >= 0 && (int32_t)(millis() - flashUntil) < 0) return f;
  return baseExpr;
}

void eyesSetExpr(int ex) { if (ex >= 0 && ex < EX_COUNT) { baseExpr = ex; flashExpr = -1; } }
void eyesSetLook(float x) { lookTarget = x; }

void eyesFlash(int ex, uint32_t ms, bool wink) {
  flashUntil = millis() + ms;
  flashExpr = ex;
  if (wink) winkPending = true;
}

static void copyAscii(char *dst, const char *src, size_t n) {
  size_t j = 0;
  for (size_t i = 0; src[i] && j < n - 1; i++) {
    unsigned char c = src[i];
    if (c >= 32 && c < 127) dst[j++] = c;
  }
  dst[j] = 0;
}

void eyesSetText(const char *l1, const char *l2, int icon, uint32_t ms) {
  portENTER_CRITICAL(&mux);
  if (ms == 0 || (!l1[0] && !l2[0] && icon == ICON_NONE)) {
    txtOn = false;
  } else {
    copyAscii(txt1, l1, sizeof(txt1));
    copyAscii(txt2, l2, sizeof(txt2));
    txtIcon = icon;
    txtUntil = millis() + ms;
    txtOn = true;
  }
  portEXIT_CRITICAL(&mux);
}

// ---------------- Drawing helpers ----------------
static uint16_t rgb(float r, float g, float b) {
  return canvas->color565((uint8_t)constrain(r, 0.0f, 255.0f), (uint8_t)constrain(g, 0.0f, 255.0f),
                          (uint8_t)constrain(b, 0.0f, 255.0f));
}

static void fillHeart(int cx, int cy, float r, uint16_t col) {
  int ri = max(2, (int)r);
  int ly = cy - (int)(0.3f * r);
  canvas->fillCircle(cx - ri, ly, ri, col);
  canvas->fillCircle(cx + ri, ly, ri, col);
  int sx = (int)(1.707f * r), sy = cy + (int)(0.407f * r);
  canvas->fillTriangle(cx - sx, sy, cx + sx, sy, cx, cy + (int)(1.65f * r), col);
  canvas->fillTriangle(cx - sx, sy, cx + sx, sy, cx, ly, col);
}

static void centerText(const char *s, int y, int size, uint16_t color) {
  if (!s[0]) return;
  canvas->setTextSize(size);
  canvas->setTextColor(color);
  int w = strlen(s) * 6 * size;
  canvas->setCursor(120 - w / 2, y);
  canvas->print(s);
}

// Word-wrap s into at most maxLines lines of maxChars. Returns line count, or -1 if it doesn't fit.
static int wrap(const char *s, int maxChars, char out[][40], int maxLines) {
  int lines = 0;
  const char *p = s;
  while (*p) {
    while (*p == ' ') p++;
    if (!*p) break;
    if (lines >= maxLines) return -1;
    int len = strlen(p);
    int take = len;
    if (len > maxChars) {
      take = maxChars;
      while (take > 0 && p[take] != ' ') take--;
      if (take == 0) take = maxChars;   // one long word: hard cut
    }
    int n = min(take, 39);
    memcpy(out[lines], p, n);
    out[lines][n] = 0;
    while (n > 0 && out[lines][n - 1] == ' ') out[lines][--n] = 0;
    lines++;
    p += take;
  }
  return lines;
}

static void drawIcon(int icon, int cx, int cy) {
  switch (icon) {
    case ICON_PILL: {
      uint16_t a = rgb(255, 140, 40), b = C_WHITE;
      canvas->fillRoundRect(cx - 20, cy - 9, 40, 18, 9, a);
      canvas->fillRoundRect(cx, cy - 9, 20, 18, 9, b);
      canvas->fillRect(cx, cy - 9, 9, 18, b);
      canvas->drawFastVLine(cx, cy - 9, 18, rgb(120, 120, 120));
      break;
    }
    case ICON_CHECK: {
      canvas->fillCircle(cx, cy, 14, rgb(40, 200, 90));
      for (int d = -1; d <= 1; d++) {
        canvas->drawLine(cx - 7, cy + d, cx - 2, cy + 5 + d, C_WHITE);
        canvas->drawLine(cx - 2, cy + 5 + d, cx + 7, cy - 5 + d, C_WHITE);
      }
      break;
    }
    case ICON_HEART:
      fillHeart(cx, cy - 2, 7.5f, rgb(255, 70, 140));
      break;
    default: break;
  }
}

static void drawText(const char *l1, const char *l2, int icon) {
  char a[3][40], b[2][40];
  int y = 124;
  int n = wrap(l1, 16, a, 2);              // line1: size 2, up to 2 lines
  if (n > 0) {
    for (int i = 0; i < n; i++, y += 20) centerText(a[i], y, 2, C_WHITE);
  } else if (n < 0) {
    n = wrap(l1, 30, a, 3);                // too long: fall back to size 1
    for (int i = 0; i < max(n, 0); i++, y += 11) centerText(a[i], y, 1, C_WHITE);
  }
  if (l2[0]) {
    y += 3;
    int m = wrap(l2, 30, b, 2);
    for (int i = 0; i < max(m, 0); i++, y += 11) centerText(b[i], y, 1, rgb(255, 220, 120));
  }
  if (icon != ICON_NONE) drawIcon(icon, 120, constrain(y + 18, 196, 212));
}

static float blinkCurve(uint32_t now, uint32_t start, uint32_t dur) {
  int32_t dt = (int32_t)(now - start);
  if (dt < 0 || dt >= (int32_t)dur) return 1.0f;
  float p = (float)dt / dur;
  return max(0.08f, fabsf(p * 2.0f - 1.0f));
}

static float winkCurve(uint32_t now, uint32_t start, uint32_t dur) {
  int32_t dt = (int32_t)(now - start);
  if (dt < 0 || dt >= (int32_t)dur) return 1.0f;
  float p = (float)dt / dur;
  if (p < 0.25f) return max(0.08f, 1.0f - p * 4.0f);
  if (p < 0.70f) return 0.08f;
  return max(0.08f, (p - 0.70f) / 0.30f);
}

// side = -1 (screen-left eye) or +1
static void drawEye(const EyeP &p, int side, float cxf, float cyf, float open, float scale, float hMul) {
  int cx = (int)cxf, cy = (int)cyf;
  uint16_t col = rgb(p.r, p.g, p.b);
  float w = EYE_W * p.w * scale;
  if (p.heart > 0.5f && open > 0.5f) {
    fillHeart(cx, cy, w * 0.40f * (0.6f + 0.4f * p.heart) * hMul, col);
    return;
  }
  float squint = side > 0 ? p.squintR : 0;
  int wi = (int)w;
  int h = max(6, (int)(EYE_H * p.h * scale * open * hMul * (1.0f - 0.55f * squint)));
  int r = (int)(EYE_R * scale * p.round);
  r = min(r, min(wi, h) / 2);
  int x0 = cx - wi / 2, y0 = cy - h / 2;
  canvas->fillRoundRect(x0, y0, wi, h, r, col);
  if (h <= 8) return;

  // top lid cut (sad: outer corner down, angry: inner corner down)
  if (p.lidOuter > 0.02f || p.lidInner > 0.02f) {
    float yIn = y0 + p.lidInner * h, yOut = y0 + p.lidOuter * h;
    int xl = x0 - 3, xr = x0 + wi + 3;
    // screen-left eye (side -1): outer = left; right eye: outer = right
    int yl = (int)(side < 0 ? yOut : yIn), yr = (int)(side < 0 ? yIn : yOut);
    int top = y0 - 3;
    canvas->fillTriangle(xl, top, xr, top, xr, yr, C_BLACK);
    canvas->fillTriangle(xl, top, xr, yr, xl, yl, C_BLACK);
  }
  // happy smile cut-out from below (audit style)
  if (p.smile > 0.02f && open > 0.5f) {
    canvas->fillCircle(cx, cy + h / 2 + wi / 4 + (int)((1.0f - p.smile) * wi), (int)(wi * 0.7f), C_BLACK);
  }
}

// ---------------- Public ----------------
bool eyesBegin() {
  g_displayOk = canvas->begin();
  return g_displayOk;
}

void eyesBootScreen(const char *line2) {
  if (!g_displayOk) return;
  canvas->fillScreen(C_BLACK);
  centerText("Sunny", 92, 4, rgb(0, 255, 255));
  centerText(line2, 140, 1, C_GRAY);
  canvas->flush();
}

void eyesFrame() {
  static EyeP cur = EXPR[EX_SLEEPY];
  static float lookX = 0, lookXT = 0, textAmt = 0;
  static uint32_t nextBlink = 0, blinkStart = 0, blinkDur = 160, winkStart = 0, nextGlance = 0;
  static uint32_t lastFrame = 0;
  static float glance = 0;

  if (!g_displayOk) { vTaskDelay(pdMS_TO_TICKS(100)); return; }
  uint32_t now = millis();
  bool online = linkOnline();

  // ---- choose target expression ----
  int ex;
  int f = flashExpr;
  bool flashing = f >= 0 && (int32_t)(now - flashUntil) < 0;
  if (flashing) ex = f;
  else if (!online) ex = g_talkHeld ? EX_LISTENING : EX_SLEEPY;
  else ex = baseExpr;
  if (winkPending) { winkPending = false; winkStart = now + 150; }

  const EyeP &t = EXPR[ex];
  const float k = 0.2f;
  float *c = (float *)&cur;
  const float *tp = (const float *)&t;
  for (size_t i = 0; i < sizeof(EyeP) / sizeof(float); i++) c[i] += (tp[i] - c[i]) * k;

  // ---- gaze ----
  if (online) {
    lookXT = lookTarget * MAX_LOOK;
  } else {
    int pl = g_pirLook;
    if (pl != 0) { lookXT = pl * MAX_LOOK; nextGlance = now + 2500; }
    else if ((int32_t)(now - nextGlance) >= 0) {
      glance = random(-1, 2) * 12;
      lookXT = glance;
      nextGlance = now + random(3000, 7000);
    }
  }
  lookX += (lookXT - lookX) * 0.2f;

  // ---- text overlay ----
  char l1[64], l2[64];
  int icon;
  bool showText;
  portENTER_CRITICAL(&mux);
  if (txtOn && (int32_t)(now - txtUntil) >= 0) txtOn = false;
  showText = txtOn;
  memcpy(l1, txt1, sizeof(l1));
  memcpy(l2, txt2, sizeof(l2));
  icon = txtIcon;
  portEXIT_CRITICAL(&mux);
  textAmt += ((showText ? 1.0f : 0.0f) - textAmt) * 0.25f;

  // ---- blink ----
  if ((int32_t)(now - nextBlink) >= 0) {
    blinkStart = now;
    bool slow = cur.slowBlink > 0.5f;
    blinkDur = slow ? 450 : 160;
    nextBlink = now + (slow ? random(3000, 6000) : random(2500, 6000));
  }
  float openL = blinkCurve(now, blinkStart, blinkDur);
  float openR = min(openL, winkCurve(now, winkStart, 600));

  // ---- size modulation: pulse + speech envelope ----
  float tsec = now / 1000.0f;
  float scale = 1.0f + cur.pulse * sinf(2.0f * PI * 1.4f * tsec);
  float hMul = 1.0f;
  if (spkActive() || g_spkEnv > 0.01f) {
    float env = constrain(g_spkEnv * 4.0f, 0.0f, 1.0f);
    float wob = 0.55f + 0.45f * sinf(2.0f * PI * 6.0f * tsec);
    hMul = 1.0f - 0.32f * cur.talk * env * wob;
  }
  scale *= 1.0f - 0.28f * textAmt;
  float cy = 120 + cur.dy * (1.0f - 0.5f * textAmt) - 44.0f * textAmt + cur.lookY;
  int offset = (int)((EYE_GAP / 2 + EYE_W / 2) * (1.0f - 0.2f * textAmt));
  float cx = 120 + lookX + cur.lookX;

  canvas->fillScreen(C_BLACK);
  drawEye(cur, -1, cx - offset, cy, openL, scale, hMul);
  drawEye(cur, +1, cx + offset, cy, openR, scale, hMul);
  if (showText && textAmt > 0.3f) drawText(l1, l2, icon);
  canvas->flush();

  // ~30 fps, always yield at least 2 ms
  uint32_t el = millis() - lastFrame;
  vTaskDelay(pdMS_TO_TICKS(el < 31 ? 33 - el : 2));
  lastFrame = millis();
}
