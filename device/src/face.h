// Ken's face for the stick's 135 x 240 screen. Portable C++ (no Arduino), so the same code draws on the
// stick and in the Mac preview (sim/sim.cpp). The character is the Ken mark: lopsided clay body, two feet,
// two tilted oval eyes, no mouth. Poses follow ../../face/face.js.
#pragma once
#include <math.h>
#include <stdint.h>
#include <string.h>

namespace face {

constexpr int SW = 135, SH = 240;
constexpr float K = 0.68f;            // mark units -> screen px

struct Pose {
  float x = 0, hop = 0, lean = 0, size = 1, sx = 1, sy = 1, bright = 1, openL = 1, openR = 1, curveL = 0, curveR = 0,
        eye = 1, lx = 0, ly = 0, hl = 0.7f, dots = 0, pip = 0, feet = 1, baseY = 224;
};
constexpr int NF = sizeof(Pose) / sizeof(float);

inline Pose asleep()    { Pose p; p.sx = 1.13f; p.sy = 0.70f; p.bright = 0.40f; p.openL = p.openR = 0; p.curveL = p.curveR = -1; p.feet = 0; p.hl = 0; return p; }
inline Pose awake()     { Pose p; return p; }
inline Pose listening() { Pose p; p.sx = 0.95f; p.sy = 1.13f; p.eye = 1.32f; p.ly = -1.5f; p.hl = 1; return p; }
inline Pose thinking()  { Pose p; p.lean = -0.05f; p.openL = p.openR = 0.92f; p.eye = 1.05f; p.lx = 3.5f; p.ly = -5; p.hl = 0.6f; p.dots = 1; return p; }
inline Pose done()      { Pose p; p.lean = 0.10f; p.sy = 1.03f; p.openR = 0; p.curveR = 1; p.eye = 1.15f; p.hl = 1; return p; }
inline Pose sorry()     { Pose p; p.sx = 1.06f; p.sy = 0.9f; p.bright = 0.8f; p.ly = 5; p.lx = -1; p.eye = 0.95f; p.hl = 0.3f; return p; }
inline Pose small()     { Pose p; p.size = 0.5f; p.baseY = 236; p.hl = 0.9f; p.eye = 1.15f; return p; }

inline void ease(Pose& cur, const Pose& to, float u) {
  float* a = (float*)&cur; const float* b = (const float*)&to;
  for (int i = 0; i < NF; i++) a[i] += (b[i] - a[i]) * u;
}

// ---- pixels: RGB565 stored byte-swapped, the way an M5GFX 16-bit sprite keeps them
inline uint16_t sw(uint16_t v) { return (uint16_t)((v << 8) | (v >> 8)); }
inline uint16_t rgb(int r, int g, int b) { return (uint16_t)(((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)); }
inline void blend(uint16_t* fb, int x, int y, int r, int g, int b, float a) {
  if (x < 0 || y < 0 || x >= SW || y >= SH || a <= 0.004f) return;
  if (a > 1) a = 1;
  uint16_t o = sw(fb[y * SW + x]);
  int orr = (o >> 8) & 0xF8, og = (o >> 3) & 0xFC, ob = (o << 3) & 0xF8;
  fb[y * SW + x] = sw(rgb((int)(orr + (r - orr) * a), (int)(og + (g - og) * a), (int)(ob + (b - ob) * a)));
}

struct Xf {                           // mark space <-> screen
  float bx, by, c, s, kx, ky;
  void fwd(float mx, float my, float& px, float& py) const {
    float u = (mx - 90) * kx, v = (my - 143) * ky;
    px = bx + u * c - v * s; py = by + u * s + v * c;
  }
  void inv(float px, float py, float& mx, float& my) const {
    float dx = px - bx, dy = py - by;
    mx = (dx * c + dy * s) / kx + 90; my = (-dx * s + dy * c) / ky + 143;
  }
};
inline Xf xform(const Pose& p) {
  Xf t; t.bx = 67.5f + p.x; t.by = p.baseY - p.hop; t.c = cosf(p.lean); t.s = sinf(p.lean);
  t.kx = p.size * p.sx * K; t.ky = p.size * p.sy * K; return t;
}

// An ellipse given in mark space (centre, radii, tilt), drawn through the pose's transform with 3x3 smoothing.
inline void ellipse(uint16_t* fb, const Xf& t, float cx, float cy, float rx, float ry, float rot, int r, int g, int b, float alpha) {
  if (rx <= 0.05f || ry <= 0.05f) return;
  float px, py; t.fwd(cx, cy, px, py);
  float ext = (rx > ry ? rx : ry) * (t.kx > t.ky ? t.kx : t.ky) + 2;
  float cr = cosf(rot), sr = sinf(rot);
  for (int y = (int)floorf(py - ext); y <= (int)ceilf(py + ext); y++)
    for (int x = (int)floorf(px - ext); x <= (int)ceilf(px + ext); x++) {
      int hit = 0;
      for (int j = 0; j < 3; j++) for (int i = 0; i < 3; i++) {
        float mx, my; t.inv(x + (i + 0.5f) / 3, y + (j + 0.5f) / 3, mx, my);
        float dx = mx - cx, dy = my - cy, ex = (dx * cr + dy * sr) / rx, ey = (-dx * sr + dy * cr) / ry;
        if (ex * ex + ey * ey <= 1) hit++;
      }
      if (hit) blend(fb, x, y, r, g, b, alpha * hit / 9.0f);
    }
}
// A dot in screen space.
inline void dot(uint16_t* fb, float px, float py, float rad, int r, int g, int b, float alpha) {
  for (int y = (int)floorf(py - rad - 1); y <= (int)ceilf(py + rad + 1); y++)
    for (int x = (int)floorf(px - rad - 1); x <= (int)ceilf(px + rad + 1); x++) {
      float d = sqrtf((x + 0.5f - px) * (x + 0.5f - px) + (y + 0.5f - py) * (y + 0.5f - py));
      float a = rad + 0.5f - d;
      if (a > 0) blend(fb, x, y, r, g, b, alpha * (a > 1 ? 1 : a));
    }
}

constexpr int NP = 48;
inline const float* bodyPoints() {     // the mark's body outline, sampled once from its four curves
  static float pts[NP * 2]; static bool made = false;
  if (!made) {
    static const float seg[4][8] = {
      {35, 117, 30, 94, 49, 44, 79, 28}, {79, 28, 100, 17, 121, 27, 135, 56},
      {135, 56, 147, 80, 162, 119, 145, 132}, {145, 132, 127, 147, 55, 155, 35, 117}};
    int n = 0;
    for (auto& q : seg) for (int i = 0; i < NP / 4; i++) {
      float u = (float)i / (NP / 4), v = 1 - u;
      pts[n++] = v * v * v * q[0] + 3 * v * v * u * q[2] + 3 * v * u * u * q[4] + u * u * u * q[6];
      pts[n++] = v * v * v * q[1] + 3 * v * v * u * q[3] + 3 * v * u * u * q[5] + u * u * u * q[7];
    }
    made = true;
  }
  return pts;
}

inline void body(uint16_t* fb, const Xf& t, float bright) {
  const float* m = bodyPoints();
  float sx[NP], sy[NP], top = 1e9f, bot = -1e9f;
  for (int i = 0; i < NP; i++) { t.fwd(m[i * 2], m[i * 2 + 1], sx[i], sy[i]); if (sy[i] < top) top = sy[i]; if (sy[i] > bot) bot = sy[i]; }
  static float cov[SW];
  for (int y = (int)floorf(top); y <= (int)ceilf(bot); y++) {
    if (y < 0 || y >= SH) continue;
    memset(cov, 0, sizeof(cov));
    for (int sub = 0; sub < 4; sub++) {            // four sub-rows, exact horizontal edges
      float yy = y + (sub + 0.5f) / 4, xs[16]; int n = 0;
      for (int i = 0; i < NP && n < 16; i++) {
        int j = (i + 1) % NP; float y0 = sy[i], y1 = sy[j];
        if ((y0 <= yy && y1 > yy) || (y1 <= yy && y0 > yy)) xs[n++] = sx[i] + (yy - y0) / (y1 - y0) * (sx[j] - sx[i]);
      }
      for (int a = 1; a < n; a++) { float v = xs[a]; int k = a - 1; while (k >= 0 && xs[k] > v) { xs[k + 1] = xs[k]; k--; } xs[k + 1] = v; }
      for (int a = 0; a + 1 < n; a += 2) {
        float x0 = xs[a] < 0 ? 0 : xs[a], x1 = xs[a + 1] > SW ? SW : xs[a + 1];
        for (int x = (int)floorf(x0); x < (int)ceilf(x1); x++) {
          float l = x0 > x ? x0 : x, r = x1 < x + 1 ? x1 : x + 1;
          if (r > l) cov[x] += (r - l) * 0.25f;
        }
      }
    }
    for (int x = 0; x < SW; x++) {
      if (cov[x] <= 0) continue;
      float mx, my; t.inv(x + 0.5f, y + 0.5f, mx, my);
      float d = sqrtf((mx - 67) * (mx - 67) + (my - 41) * (my - 41)) / 107.0f; if (d > 1) d = 1;
      float r, g, b;                               // the mark's clay gradient: #ffb077 -> #ef803f -> #ce5528
      if (d < 0.48f) { float u = d / 0.48f; r = 255 + (239 - 255) * u; g = 176 + (128 - 176) * u; b = 119 + (63 - 119) * u; }
      else { float u = (d - 0.48f) / 0.52f; r = 239 + (206 - 239) * u; g = 128 + (85 - 128) * u; b = 63 + (40 - 63) * u; }
      blend(fb, x, y, (int)(r * bright), (int)(g * bright), (int)(b * bright), cov[x]);
    }
  }
}

inline void eye(uint16_t* fb, const Xf& t, const Pose& p, float cx, float cy, float open, float curve) {
  const float tilt = 13 * 3.14159265f / 180;
  cx += p.lx; cy += p.ly;
  float rx = 6.6f * p.eye, ry = 10 * p.eye;
  if (open > 0.22f) {
    ellipse(fb, t, cx, cy, rx, ry * open, tilt, 43, 29, 23, 1);
    if (p.hl > 0.05f && open > 0.6f) {
      float hx = rx * 0.3f, hy = -ry * 0.38f;
      ellipse(fb, t, cx + hx * cosf(tilt) - hy * sinf(tilt), cy + hx * sinf(tilt) + hy * cosf(tilt), 1.9f * p.eye, 1.9f * p.eye, 0, 255, 255, 255, 0.85f * p.hl);
    }
  } else {                                         // closed: a short curved line (down for sleep, up for the wink)
    float w = 9 * (p.eye * 0.95f > 1 ? p.eye * 0.95f : 1), h = 9.5f * curve;
    for (int i = 0; i <= 16; i++) {
      float u = i / 16.0f, v = 1 - u;
      float qx = v * v * -w + u * u * w, qy = v * v * h * 0.45f + 2 * v * u * (-h * 1.25f) + u * u * h * 0.45f;
      ellipse(fb, t, cx + qx, cy + qy, 2.6f, 2.6f, 0, 43, 29, 23, 1);
    }
  }
}

// Draws the whole character over whatever is in fb. `t` is seconds, for the stepping dots.
inline void draw(uint16_t* fb, const Pose& p, float t) {
  Xf f = xform(p);
  if (p.feet > 0.02f) {
    ellipse(fb, f, 61, 139, 12, 7, -10 * 3.14159265f / 180, (int)(163 * p.bright), (int)(77 * p.bright), (int)(39 * p.bright), p.feet);
    ellipse(fb, f, 120, 138, 12, 7, 8 * 3.14159265f / 180, (int)(163 * p.bright), (int)(77 * p.bright), (int)(39 * p.bright), p.feet);
  }
  body(fb, f, p.bright);
  eye(fb, f, p, 70, 92, p.openL, p.curveL);
  eye(fb, f, p, 106, 91, p.openR, p.curveR);
  if (p.dots > 0.05f) {                            // three small dots stepping above its head
    float hx, hy; f.fwd(92, 22, hx, hy);
    int lit = ((int)(t * 2.4f)) % 3;
    for (int i = 0; i < 3; i++) dot(fb, hx + (i - 1) * 13, hy - 16, 3.2f, 239, 128, 63, p.dots * (i == lit ? 1.0f : 0.35f));
  }
  if (p.pip > 0.05f) { float hx, hy; f.fwd(140, 30, hx, hy); dot(fb, hx, hy - 8, 4, 255, 176, 119, p.pip); }
}

}  // namespace face
