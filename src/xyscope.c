// xyscope.c — Freestanding pure-C -> WebAssembly 1:1 pixel-accurate 50 Hz CRT XYScope
// Compiled with: clang --target=wasm32 -O3 -nostdlib -Wl,--no-entry -Wl,--export-dynamic
// Zero libc, zero Emscripten glue, zero Canvas2D anti-aliasing blur.
// License: CC BY-SA 4.0 (Kryštof Pešek / kof & Techné)

#include <stdint.h>

#define MAX_SIDE 256
#define MAX_PIX  (MAX_SIDE * MAX_SIDE)
#define MAX_N    1024

static float   g_fb[MAX_PIX];
static uint8_t g_grat[MAX_PIX];
static uint8_t g_rgba[MAX_PIX * 4];
static float   g_bufl[MAX_N];
static float   g_bufr[MAX_N];

static int   g_w = 224;
static int   g_h = 224;
static int   g_cx = 112;
static int   g_cy = 112;
static int   g_r  = 96;
static float g_peakl = 0.0f;
static float g_peakr = 0.0f;

static inline int iabs(int v) { return v < 0 ? -v : v; }
static inline float fabs_f(float v) { return v < 0.0f ? -v : v; }
static inline int iround(float v) { return v >= 0.0f ? (int)(v + 0.5f) : (int)(v - 0.5f); }

// Fast pure-C sin approximation (valid for any radian angle via range reduction)
static float fast_sin(float x) {
  const float TWO_PI = 6.28318530718f;
  const float PI     = 3.14159265359f;
  const float INV_2PI = 0.15915494309f;
  x -= TWO_PI * (float)((int)(x * INV_2PI));
  if (x >  PI) x -= TWO_PI;
  if (x < -PI) x += TWO_PI;
  // Bhaskara / parabolic + cubic refinement
  float y = (1.27323954f * x) - (0.405284735f * x * fabs_f(x));
  return 0.225f * (y * fabs_f(y) - y) + y;
}

static inline void plot_px(int x, int y, float e) {
  if ((unsigned)x >= (unsigned)g_w || (unsigned)y >= (unsigned)g_h) return;
  int idx = y * g_w + x;
  float v = g_fb[idx] + e;
  g_fb[idx] = v > 1.0f ? 1.0f : v;
}

static void bresenham(int x0, int y0, int x1, int y1, float e) {
  int dx = iabs(x1 - x0);
  int dy = -iabs(y1 - y0);
  int sx = x0 < x1 ? 1 : -1;
  int sy = y0 < y1 ? 1 : -1;
  int err = dx + dy;
  int guard = g_w + g_h;
  while (guard-- > 0) {
    plot_px(x0, y0, e);
    if (x0 == x1 && y0 == y1) break;
    int e2 = err << 1;
    if (e2 >= dy) { err += dy; x0 += sx; }
    if (e2 <= dx) { err += dx; y0 += sy; }
  }
}

static void mark_grat(int x, int y, uint8_t v) {
  if ((unsigned)x < (unsigned)g_w && (unsigned)y < (unsigned)g_h) {
    g_grat[y * g_w + x] = v;
  }
}

__attribute__((visibility("default")))
void xy_init(int w, int h) {
  if (w < 64) w = 64;
  if (w > MAX_SIDE) w = MAX_SIDE;
  if (h < 64) h = 64;
  if (h > MAX_SIDE) h = MAX_SIDE;
  g_w = w; g_h = h;
  g_cx = w >> 1;
  g_cy = h >> 1;
  int m = w < h ? w : h;
  g_r = (m * 43) / 100;

  int total = w * h;
  for (int i = 0; i < total; i++) {
    g_fb[i] = 0.0f;
    g_grat[i] = 0;
  }

  // Crisp 1px dotted crosshair axes
  for (int x = 0; x < w; x += 4) mark_grat(x, g_cy, 1);
  for (int y = 0; y < h; y += 4) mark_grat(g_cx, y, 1);

  // Midpoint integer circle (dotted every 3rd step)
  int x = g_r, y = 0, d = 1 - g_r, step = 0;
  while (x >= y) {
    if ((step++ % 3) == 0) {
      mark_grat(g_cx + x, g_cy + y, 1);
      mark_grat(g_cx - x, g_cy + y, 1);
      mark_grat(g_cx + x, g_cy - y, 1);
      mark_grat(g_cx - x, g_cy - y, 1);
      mark_grat(g_cx + y, g_cy + x, 1);
      mark_grat(g_cx - y, g_cy + x, 1);
      mark_grat(g_cx + y, g_cy - x, 1);
      mark_grat(g_cx - y, g_cy - x, 1);
    }
    y++;
    if (d < 0) {
      d += 2 * y + 1;
    } else {
      x--;
      d += 2 * (y - x) + 1;
    }
  }
  mark_grat(g_cx, g_cy, 2);
}

__attribute__((visibility("default"))) float*   xy_get_bufl(void) { return g_bufl; }
__attribute__((visibility("default"))) float*   xy_get_bufr(void) { return g_bufr; }
__attribute__((visibility("default"))) uint8_t* xy_get_rgba(void) { return g_rgba; }
__attribute__((visibility("default"))) float    xy_peak_l(void)   { return g_peakl; }
__attribute__((visibility("default"))) float    xy_peak_r(void)   { return g_peakr; }

__attribute__((visibility("default")))
void xy_render(int n, int playing, int mode, int cr, int cg, int cb, float decay, float idle_phase) {
  int total = g_w * g_h;
  float keep = 1.0f - decay;
  if (keep < 0.04f) keep = 0.04f;
  if (keep > 0.96f) keep = 0.96f;

  for (int i = 0; i < total; i++) {
    float v = g_fb[i] * keep;
    g_fb[i] = v < 0.015f ? 0.0f : v;
  }

  g_peakl = 0.0f;
  g_peakr = 0.0f;

  if (playing && n > 1) {
    if (n > MAX_N) n = MAX_N;
    float rf = (float)g_r;
    int px = g_cx + iround(g_bufl[0] * rf);
    int py = g_cy - iround(g_bufr[0] * rf);
    for (int i = 1; i < n; i++) {
      float l = g_bufl[i], r = g_bufr[i];
      float al = fabs_f(l), ar = fabs_f(r);
      if (al > g_peakl) g_peakl = al;
      if (ar > g_peakr) g_peakr = ar;
      int x = g_cx + iround(l * rf);
      int y = g_cy - iround(r * rf);
      int dx = iabs(x - px), dy = iabs(y - py);
      int steps = dx > dy ? dx : dy;
      float energy = 0.20f + 1.65f / (1.0f + (float)steps * 0.45f);
      if (energy > 0.95f) energy = 0.95f;
      bresenham(px, py, x, y, energy);
      px = x; py = y;
    }

    if (mode == 1) { // XY + L/R crisp 1px oscillograms
      float ampY = (float)g_h * 0.085f;
      int topY = (g_h * 11) / 100;
      int botY = (g_h * 89) / 100;
      int step = n / g_w;
      if (step < 1) step = 1;
      int lx0 = 0, ly0 = topY - iround(g_bufl[0] * ampY);
      int rx0 = 0, ry0 = botY - iround(g_bufr[0] * ampY);
      for (int i = step; i < n; i += step) {
        int x = (i * (g_w - 1)) / (n - 1);
        int ly = topY - iround(g_bufl[i] * ampY);
        int ry = botY - iround(g_bufr[i] * ampY);
        bresenham(lx0, ly0, x, ly, 0.52f);
        bresenham(rx0, ry0, x, ry, 0.36f);
        lx0 = x; ly0 = ly;
        rx0 = x; ry0 = ry;
      }
    }
  } else {
    const int steps = 96;
    const float rad = (float)g_r * 0.30f;
    const float TWO_PI = 6.28318530718f;
    int px = g_cx + iround(fast_sin(idle_phase) * rad);
    int py = g_cy;
    for (int i = 1; i <= steps; i++) {
      float a = ((float)i / (float)steps) * TWO_PI;
      int x = g_cx + iround(fast_sin(a * 3.0f + idle_phase) * rad);
      int y = g_cy + iround(fast_sin(a * 2.0f) * rad);
      bresenham(px, py, x, y, 0.36f);
      px = x; py = y;
    }
  }

  // Blit to RGBA linear buffer (pure #050605 black background, crisp graticule, phosphor color)
  const int bgR = 5, bgG = 6, bgB = 5;
  int dR = cr - bgR, dG = cg - bgG, dB = cb - bgB;
  for (int i = 0, o = 0; i < total; i++, o += 4) {
    float v = g_fb[i];
    uint8_t g = g_grat[i];
    if (v > 0.0f) {
      g_rgba[o]     = (uint8_t)(bgR + (int)((float)dR * v));
      g_rgba[o + 1] = (uint8_t)(bgG + (int)((float)dG * v));
      g_rgba[o + 2] = (uint8_t)(bgB + (int)((float)dB * v));
    } else if (g) {
      uint8_t gv = g == 2 ? 48 : 30;
      g_rgba[o] = gv; g_rgba[o + 1] = (uint8_t)(gv + 3); g_rgba[o + 2] = gv;
    } else {
      g_rgba[o] = bgR; g_rgba[o + 1] = bgG; g_rgba[o + 2] = bgB;
    }
    g_rgba[o + 3] = 255;
  }
}
