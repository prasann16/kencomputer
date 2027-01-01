// Ken stick: hold the front button, talk, let go. The words go to Ken on the Mac (through the stick bridge on
// the same Wi-Fi) and Ken's reply comes back on the screen and, if sound is on, through the speaker.
// 0.2 (speed): the recording is sent WHILE the button is held, the reply is spoken piece by piece as each sentence is
// ready, a short "heard you" blip plays on release, and Wi-Fi power saving is off while a question is in the air.
// 0.3 (no lost presses): the front button always wins. A press during an answer stops it and starts a new question at
// once; a press right after a release is recorded into a second buffer while the first is still going out; a failed
// send is tried again and then said on the screen; the program can be updated over Wi-Fi from the Mac.
// 0.4 (hear him every time): 0.3 sent each piece of the recording to the Mac before the microphone had written it, so
// the Mac got whatever was left in the buffer from an earlier press. Now: the microphone runs all the time (it is only
// off while the speaker talks), one task owns it and copies each FINISHED piece into the recording, a hold is one
// recording, and on release the whole recording is sent once (tried again if the line breaks). Nothing is sent while held.
// Hardware: M5Stack StickS3. Front button = BtnA (KEY1), side button = BtnB (KEY2).
// Set-up is over USB (see tools/stick.py): Wi-Fi, bridge key and the Mac's name are kept on the stick, not in this code.
#include <Arduino.h>
#include <ArduinoJson.h>
#include <ESPmDNS.h>
#include <HTTPClient.h>
#include <M5Unified.h>
#include <Preferences.h>
#include <Update.h>
#include <WiFi.h>
#include <WiFiMulti.h>
#include <vector>
#include <esp_ota_ops.h>
#include "soc/rtc_cntl_reg.h"
#include "face.h"

static String otaWant, otaTried;
#define FW_VERSION "ken-stick 0.4"
static const int RATE = 16000, CH = 800, PRE = 3200, MAX_SECONDS = 60, PORT_DEFAULT = 7790, MIN_HOLD_MS = 400;
static const size_t MAX_N = (size_t)RATE * (MAX_SECONDS + 1);
static const int LINES_PER_PAGE = 10, LINE_H = 16, TEXT_X = 6, TEXT_W = 123;

// ---------------------------------------------------------------- settings kept on the stick
Preferences prefs;
struct Net { String ssid, pass; };
static std::vector<Net> nets;
static String cfgKey, cfgHost, cfgIp, cfgPrefix;
static int cfgPort = PORT_DEFAULT, cfgVolume = 150;
static bool cfgSpeak = true, cfgDry = false;

static void loadSettings() {
  prefs.begin("ken", false);
  nets.clear();
  for (int i = 0; i < 4; i++) {
    String s = prefs.getString(("s" + String(i)).c_str(), "");
    if (s.length()) nets.push_back({s, prefs.getString(("p" + String(i)).c_str(), "")});
  }
  cfgKey = prefs.getString("key", ""); cfgHost = prefs.getString("host", ""); cfgIp = prefs.getString("ip", "");
  cfgPort = prefs.getInt("port", PORT_DEFAULT); cfgVolume = prefs.getInt("vol", 150); cfgSpeak = prefs.getBool("speak", true);
  otaTried = prefs.getString("otaTried", "");
}
static void saveNets() {
  for (int i = 0; i < 4; i++) {
    prefs.putString(("s" + String(i)).c_str(), i < (int)nets.size() ? nets[i].ssid : "");
    prefs.putString(("p" + String(i)).c_str(), i < (int)nets.size() ? nets[i].pass : "");
  }
}

// ---------------------------------------------------------------- shared between the screen loop and the network task
enum NetState { NET_NOCFG, NET_CONNECTING, NET_NOBRIDGE, NET_OK };
static volatile NetState netState = NET_CONNECTING;
static SemaphoreHandle_t lockH;
struct Job {                                         // the answer to the newest press, nothing older
  volatile bool running = false, done = false, failed = false, fresh = false;
  String heard, reply, error;                        // guarded by lockH
} job;
static volatile bool wifiChanged = false, pingNow = false;
static String bridgeIp;

// Every press has its own number (curSeq). Only the answer to the newest press reaches the screen or the speaker.
// The recording: the sound task writes finished microphone pieces into recBuf while the button is held. On release the
// screen loop hands that buffer to the network task (the two buffers swap places, nothing is copied) and the network
// task sends it whole.
static int16_t *recBuf = nullptr, *sendBuf = nullptr;
struct Pend { volatile bool ready = false; size_t n = 0; uint32_t seq = 0, endMs = 0; };
static Pend pend;                                    // guarded by lockH
static volatile bool netSending = false, wantBuf = false;
static volatile uint32_t curSeq = 0;
static uint32_t bootId = 0, tailMs = 0;
static volatile uint32_t sentOk = 0, sentFail = 0, retried = 0;   // counted since start, shown by `status`

// Sound has one owner, the sound task. The microphone and the speaker share one chip and cannot run together, so the
// microphone is on all the time except while an answer is being spoken. It is already running when the button goes
// down: the first moment of a hold is real sound, plus the 0.2 s before it.
enum AMode { A_OFF, A_MIC, A_SPK };
static volatile AMode aWant = A_MIC, aMode = A_OFF;
static SemaphoreHandle_t recLock;
static int16_t capBuf[3][CH];
static int16_t preRing[PRE]; static size_t prePos = 0, preFill = 0;      // the last 0.2 s heard, guarded by recLock
static volatile size_t recN = 0, recPre = 0; static volatile bool recOn = false, micLive = false;
static volatile uint32_t chunkCount = 0, micBeginMs = 0, warmMs = 0, switchMs = 0, lastPlayMs = 0;
static volatile int micPeak = 0;

// Spoken reply in pieces: the network task fetches each as the Mac finishes it, the screen loop plays them in order.
static const int MAX_SEGS = 16;
struct Seg { int16_t* p; size_t n; };
static Seg segs[MAX_SEGS];
static volatile int segReady = 0, segPlayed = 0;
static void freeSegs() {                             // only when the speaker is stopped, and holding lockH
  for (int i = 0; i < MAX_SEGS; i++) { if (segs[i].p) free(segs[i].p); segs[i].p = nullptr; segs[i].n = 0; }
  segReady = 0; segPlayed = 0;
}

// Updates over Wi-Fi: the Mac's bridge says in every /ping which program it offers (its MD5). When that differs from
// the one running, and nobody is using the stick, it is fetched and started. A program that then can't reach the Mac
// within two minutes is rolled back to the one before (see setup and loop).
static volatile bool otaBusy = false, otaForce = false; static String otaNote;
static volatile bool otaPending = false, otaValid = false;
extern "C" bool verifyRollbackLater() { return true; }

static void notePing(const String& body);
static String baseUrl() { return "http://" + bridgeIp + ":" + String(cfgPort); }

static bool findBridge() {
  // The Mac by its name on the network first (its address changes when it moves), then the last address that worked.
  if (cfgHost.length()) {
    IPAddress ip = MDNS.queryHost(cfgHost.c_str(), 1500);
    if (ip != IPAddress((uint32_t)0)) { bridgeIp = ip.toString(); return true; }
  }
  if (cfgIp.length()) { bridgeIp = cfgIp; return true; }
  return false;
}

static bool ping() {
  if (WiFi.status() != WL_CONNECTED) return false;
  for (int attempt = 0; attempt < 2; attempt++) {
    if (bridgeIp.length() == 0 && !findBridge()) return false;
    HTTPClient http; WiFiClient c;
    http.setConnectTimeout(2500); http.setTimeout(4000);
    http.begin(c, baseUrl() + "/ping"); http.addHeader("X-Stick-Key", cfgKey);
    int code = http.GET(); String body = code == 200 ? http.getString() : String(); http.end();
    if (code == 200) {
      notePing(body);
      if (bridgeIp != cfgIp) { cfgIp = bridgeIp; prefs.putString("ip", cfgIp); }
      return true;
    }
    if (code == 401) return false;
    String was = bridgeIp; bridgeIp = "";            // look the Mac up again once
    if (cfgHost.length()) { IPAddress ip = MDNS.queryHost(cfgHost.c_str(), 2000); if (ip != IPAddress((uint32_t)0)) bridgeIp = ip.toString(); }
    if (bridgeIp.length() == 0 || bridgeIp == was) { bridgeIp = was; return false; }
  }
  return false;
}

static void notePing(const String& body) {
  JsonDocument d; if (deserializeJson(d, body)) return;
  String fw = d["fw"] | "";
  if (fw.length() == 32 && fw != ESP.getSketchMD5()) otaWant = fw; else otaWant = "";
  if (!otaValid) { otaValid = true; esp_ota_mark_app_valid_cancel_rollback(); }   // this program reaches the Mac: keep it
}

static void fail(uint32_t seq, const String& why) {  // only the newest press may put an error on the screen
  xSemaphoreTake(lockH, portMAX_DELAY);
  if (seq == curSeq) { job.error = why; job.failed = true; job.done = true; job.running = false; }
  xSemaphoreGive(lockH);
}

static String talkQuery() {
  String q = "/talk?speak=" + String(cfgSpeak ? 1 : 0);
  if (cfgDry) q += "&dry=1";
  return q;
}

// One try: the whole recording in one request. 1 = the Mac has it (id set), 0 = try again, -1 = the Mac refused it (err set).
static int postOnce(size_t n, const String& takeId, String& id, String& err) {
  WiFiClient c;
  if (!c.connect(bridgeIp.c_str(), cfgPort, 2500)) return 0;
  c.setNoDelay(true); c.setTimeout(5);
  String head = "POST " + talkQuery() + " HTTP/1.1\r\nHost: " + bridgeIp + ":" + String(cfgPort) + "\r\nX-Stick-Key: " + cfgKey +
                "\r\nX-Rate: " + String(RATE) + "\r\nX-Take: " + takeId +
                "\r\nContent-Type: application/octet-stream\r\nContent-Length: " + String((unsigned)(n * 2)) + "\r\nConnection: close\r\n\r\n";
  bool ok = c.print(head) > 0; const uint8_t* p = (const uint8_t*)sendBuf; size_t left = n * 2;
  while (ok && left) {
    if (wantBuf) { c.stop(); return 0; }             // a newer recording has waited too long for this buffer
    size_t k = min(left, (size_t)4096);
    ok = c.write(p, k) == k; p += k; left -= k;
  }
  String resp; uint32_t t0 = millis();
  while (ok && millis() - t0 < 8000) {
    while (c.available()) resp += (char)c.read();
    int b = resp.indexOf("\r\n\r\n");
    if (b > 0 && resp.endsWith("}")) break;
    if (!c.connected() && !c.available()) break;
    vTaskDelay(pdMS_TO_TICKS(5));
  }
  c.stop();
  int b = resp.indexOf("\r\n\r\n"); if (b <= 0) return 0;
  JsonDocument d; if (deserializeJson(d, resp.substring(b + 4))) return 0;
  if (resp.startsWith("HTTP/1.1 200")) { id = d["id"] | ""; return id.length() ? 1 : 0; }
  if (resp.startsWith("HTTP/1.1 4") && !resp.startsWith("HTTP/1.1 400")) { err = d["error"] | "Sending failed. Try again."; return -1; }
  return 0;
}

// Sends one recording, whole, up to three times. The Mac is told the press's number each time, so a recording that
// did arrive is never answered twice.
static String sendTake(size_t n, uint32_t seq, String& err) {
  err = ""; String id, takeId = String(bootId, HEX) + "-" + String((unsigned)seq);
  for (int attempt = 0; attempt < 3 && !id.length() && !err.length() && !wantBuf; attempt++) {
    if (attempt) retried++;
    for (int i = 0; i < 20 && WiFi.status() != WL_CONNECTED; i++) vTaskDelay(pdMS_TO_TICKS(100));
    if (WiFi.status() != WL_CONNECTED) continue;
    if (attempt == 2 || bridgeIp.length() == 0) { if (!ping()) { netState = NET_NOBRIDGE; continue; } }
    WiFi.setSleep(false);
    postOnce(n, takeId, id, err);
  }
  if (!id.length() && !err.length()) err = WiFi.status() == WL_CONNECTED ? "Couldn't reach Ken on the Mac. Try again." : "No Wi-Fi. I can't reach Ken.";
  return id;
}

static void fetchSeg(const String& id, int k, uint32_t seq) {     // one spoken piece: raw 16 kHz samples
  HTTPClient http; WiFiClient c; int16_t* buf = nullptr; int len = 0;
  http.setConnectTimeout(3000); http.setTimeout(8000);
  http.begin(c, baseUrl() + "/audio?raw=1&id=" + id + "&seg=" + String(k)); http.addHeader("X-Stick-Key", cfgKey);
  if (http.GET() == 200) {
    len = http.getSize();
    if (len > 0 && len < 1500000) {
      buf = (int16_t*)ps_malloc(len);
      if (buf) {
        WiFiClient* s = http.getStreamPtr(); int got = 0; uint32_t t0 = millis();
        while (got < len && millis() - t0 < 8000 && seq == curSeq) { int n = s->readBytes((uint8_t*)buf + got, min(len - got, 8192)); if (n > 0) { got += n; t0 = millis(); } }
        if (got != len) { free(buf); buf = nullptr; }
      }
    }
  }
  http.end();
  xSemaphoreTake(lockH, portMAX_DELAY);
  if (seq == curSeq && k == segReady) { segs[k].p = buf; segs[k].n = buf ? len / 2 : 0; segReady = k + 1; buf = nullptr; }
  xSemaphoreGive(lockH);
  if (buf) free(buf);                                // a newer press came in meanwhile: nobody wants this
}

// Following the answer to one take: one short question to the Mac per step, so a new press is noticed within half a second.
struct Follow { bool active = false; String id; uint32_t seq = 0, start = 0; int have = 0, haveA = 0, misses = 0; bool first = true; };
static Follow fol;

static void followStep() {
  if (fol.seq != curSeq) { fol.active = false; return; }
  if (millis() - fol.start > 600000UL) { fail(fol.seq, "Ken is still working. The reply will be in the chat."); fol.active = false; return; }
  String body; int code;
  {
    HTTPClient http; WiFiClient c;
    http.setConnectTimeout(3000); http.setTimeout(6000);
    String url = baseUrl() + "/poll?w=0.5&id=" + fol.id + "&n=" + String(fol.have);
    if (cfgSpeak) url += "&a=" + String(fol.haveA >= MAX_SEGS ? 9999 : fol.haveA);
    if (fol.first) url += "&tail=" + String(tailMs);
    http.begin(c, url); http.addHeader("X-Stick-Key", cfgKey);
    code = http.GET(); if (code == 200) body = http.getString(); http.end();
  }
  if (code != 200) {
    if (code == 404 || ++fol.misses > 6) { fail(fol.seq, code == 404 ? "Ken lost that one. Ask again." : "Lost the Mac while waiting. The reply is in the chat."); fol.active = false; }
    else vTaskDelay(pdMS_TO_TICKS(400));
    return;
  }
  fol.misses = 0; fol.first = false;
  JsonDocument d; if (deserializeJson(d, body)) return;
  xSemaphoreTake(lockH, portMAX_DELAY);
  if (fol.seq == curSeq) {
    job.heard = d["heard"] | "";
    for (JsonVariant r : d["replies"].as<JsonArray>()) { if (job.reply.length()) job.reply += "\n"; job.reply += r.as<String>(); job.fresh = true; }
  }
  xSemaphoreGive(lockH);
  fol.have = d["n"] | fol.have;
  if (cfgSpeak) {
    int ready = d["segs"] | 0;
    while (fol.haveA < ready && fol.haveA < MAX_SEGS && fol.seq == curSeq) { fetchSeg(fol.id, fol.haveA, fol.seq); fol.haveA++; }
  }
  String st = d["state"] | "";
  if (st == "error") { fail(fol.seq, d["error"] | "Something went wrong."); fol.active = false; }
  else if (st == "done") {
    xSemaphoreTake(lockH, portMAX_DELAY);
    if (fol.seq == curSeq) { job.done = true; job.running = false; }
    xSemaphoreGive(lockH);
    fol.active = false;
  }
}

static void doOta(const String& md5) {
  otaBusy = true; otaNote = "";
  vTaskDelay(pdMS_TO_TICKS(150));                    // the screen loop stops taking presses once it sees otaBusy
  if (recOn || pend.ready || netSending) { otaBusy = false; return; }   // he pressed in that very moment: the question goes first
  otaTried = md5; prefs.putString("otaTried", md5);                  // written first: a program that fails is not fetched in a loop
  bool ok = false;
  {
    HTTPClient http; WiFiClient c;
    http.setConnectTimeout(4000); http.setTimeout(15000);
    http.begin(c, baseUrl() + "/fw"); http.addHeader("X-Stick-Key", cfgKey);
    int code = http.GET(); int len = http.getSize();
    if (code == 200 && len > 200000 && Update.begin(len)) {
      Update.setMD5(md5.c_str());
      size_t w = Update.writeStream(*http.getStreamPtr());
      ok = w == (size_t)len && Update.end();
      if (!ok) { otaNote = String("Update failed: ") + Update.errorString(); Update.abort(); }
    } else otaNote = "Update failed: could not fetch it (" + String(code) + ").";
    http.end();
  }
  if (ok) { Serial.println("OTA ok, restarting"); delay(400); ESP.restart(); }
  Serial.println(otaNote);
  otaBusy = false;
}

static void reportBattery(const char* note) {
  if (netState != NET_OK) return;
  HTTPClient http; WiFiClient c;
  http.setConnectTimeout(2500); http.setTimeout(4000);
  http.begin(c, baseUrl() + "/battery"); http.addHeader("X-Stick-Key", cfgKey); http.addHeader("Content-Type", "application/json");
  JsonDocument d; d["up"] = millis() / 1000; d["pct"] = M5.Power.getBatteryLevel(); d["mv"] = M5.Power.getBatteryVoltage();
  d["chg"] = (int)M5.Power.isCharging(); d["note"] = note;
  String out; serializeJson(d, out); http.POST(out); http.end();
}

static volatile uint32_t lastTouchNet = 0; static volatile int uiNet = 0;   // copies of the screen loop's state for the network task

static void netTask(void*) {
  WiFiMulti multi; bool started = false, sleepOff = false; uint32_t lastPing = 0, lastBattery = 0, lastUse = 0; bool firstBattery = true;
  for (;;) {
    if (wifiChanged || !started) {
      wifiChanged = false; started = true;
      WiFi.disconnect(true); delay(100); WiFi.mode(WIFI_STA); WiFi.setSleep(true);
      multi = WiFiMulti();
      for (auto& n : nets) multi.addAP(n.ssid.c_str(), n.pass.c_str());
      bridgeIp = "";
    }
    if (nets.empty() || cfgKey.length() == 0) { netState = NET_NOCFG; }
    else if (WiFi.status() != WL_CONNECTED) {
      netState = NET_CONNECTING;
      if (multi.run(8000) == WL_CONNECTED) { MDNS.end(); MDNS.begin("ken-stick"); pingNow = true; }
    }
    size_t tn = 0; uint32_t seq = 0, endMs = 0; bool have = false;
    xSemaphoreTake(lockH, portMAX_DELAY);
    if (pend.ready) { pend.ready = false; netSending = true; have = true; tn = pend.n; seq = pend.seq; endMs = pend.endMs; }
    xSemaphoreGive(lockH);
    if (have) {                                      // a recording: it goes first, whatever else was going on
      fol.active = false; sleepOff = true;
      String err, id = sendTake(tn, seq, err);
      netSending = false;
      if (id.length()) {
        sentOk++; netState = NET_OK; tailMs = millis() - endMs;
        if (seq == curSeq) { fol = Follow(); fol.active = true; fol.id = id; fol.seq = seq; fol.start = millis(); }
      } else { sentFail++; fail(seq, err); }
      lastPing = lastUse = millis();
      continue;
    }
    if (fol.active) { followStep(); lastPing = lastUse = millis(); vTaskDelay(pdMS_TO_TICKS(5)); continue; }
    if (WiFi.status() == WL_CONNECTED && (pingNow || millis() - lastPing > 30000)) {
      pingNow = false; lastPing = millis();
      netState = ping() ? NET_OK : NET_NOBRIDGE;
      if (netState == NET_OK && (firstBattery || millis() - lastBattery > 300000UL)) { reportBattery(firstBattery ? "start" : ""); firstBattery = false; lastBattery = millis(); }
    }
    // Wi-Fi power saving stays off for two minutes after a question, so back-to-back questions are all fast
    if (sleepOff && millis() - lastUse > 120000) { WiFi.setSleep(true); sleepOff = false; }
    if (netState == NET_OK && otaWant.length() && uiNet == 0 && millis() - lastTouchNet > 15000 &&
        (otaForce || otaTried != otaWant)) { String m = otaWant; otaForce = false; doOta(m); }
    else if (otaForce && !otaWant.length()) { otaForce = false; Serial.println("OTA: nothing newer on the Mac"); }
    vTaskDelay(pdMS_TO_TICKS(30));
  }
}

// ---------------------------------------------------------------- screen
enum Ui { UI_IDLE, UI_LISTEN, UI_WORK, UI_REPLY, UI_ERROR, UI_STATUS };
static Ui ui = UI_IDLE;
static M5Canvas canvas(&M5.Display);
static face::Pose pose = face::asleep();
static uint32_t stateSince = 0, lastTouch = 0, recStart = 0, fakeHoldUntil = 0, hopAt = 0;
static std::vector<String> lines; static int page = 0; static String shownReply, shownHeard, errorText;
static float level = 0; static int bright = -1;
static const uint16_t C_BG = 0x0020, C_TEXT = 0xEF5C, C_DIM = 0x7BCF, C_WARM = 0xFD2E;

static void go(Ui s) { ui = s; stateSince = millis(); lastTouch = millis(); }
static void setBright(int b) { if (b != bright) { bright = b; M5.Display.setBrightness(b); } }

static void wrap(const String& text) {              // word-wrap for the small screen
  lines.clear(); canvas.setFont(&fonts::DejaVu12);
  int start = 0;
  while (start <= (int)text.length()) {
    int nl = text.indexOf('\n', start); if (nl < 0) nl = text.length();
    String para = text.substring(start, nl), line;
    int i = 0;
    while (i < (int)para.length()) {
      int sp = para.indexOf(' ', i); if (sp < 0) sp = para.length();
      String word = para.substring(i, sp), tryLine = line.length() ? line + " " + word : word;
      if (canvas.textWidth(tryLine) <= TEXT_W) line = tryLine;
      else {
        if (line.length()) lines.push_back(line);
        while (canvas.textWidth(word) > TEXT_W) {          // one very long word: cut it
          int n = word.length(); while (n > 1 && canvas.textWidth(word.substring(0, n)) > TEXT_W) n--;
          lines.push_back(word.substring(0, n)); word = word.substring(n);
        }
        line = word;
      }
      i = sp + 1;
    }
    if (line.length() || para.length() == 0) lines.push_back(line);
    start = nl + 1;
  }
  while (!lines.empty() && lines.back().length() == 0) lines.pop_back();
}
static int pages() { return max(1, (int)((lines.size() + LINES_PER_PAGE - 1) / LINES_PER_PAGE)); }

static void textBlock(const String& text, int y, uint16_t color, int maxLines) {
  wrap(text); canvas.setTextColor(color); canvas.setTextDatum(top_left);
  for (int i = 0; i < (int)lines.size() && i < maxLines; i++) canvas.drawString(lines[i], TEXT_X, y + i * LINE_H);
}

static void statusDot() {                            // one small dot, top right: network; battery number beside it
  uint16_t c = netState == NET_OK ? 0x3E8A : netState == NET_CONNECTING ? 0xFD20 : 0xE186;
  canvas.fillCircle(126, 9, 3, c);
  canvas.setFont(&fonts::Font0); canvas.setTextColor(C_DIM); canvas.setTextDatum(top_right);
  int pct = M5.Power.getBatteryLevel(); if (pct >= 0) canvas.drawString(String(pct) + "%", 118, 6);
}

static void render() {
  float t = millis() / 1000.0f, since = (millis() - stateSince) / 1000.0f, quiet = (millis() - lastTouch) / 1000.0f;
  face::Pose target; String top; uint16_t topColor = C_DIM;
  canvas.fillSprite(C_BG);
  switch (ui) {
    case UI_IDLE:
      target = quiet > 25 ? face::asleep() : face::awake();
      if (netState == NET_NOCFG) { top = "Not set up yet. Plug me into the Mac."; target = face::sorry(); }
      else if (netState == NET_CONNECTING && millis() > 12000) { top = "No Wi-Fi here."; target = face::sorry(); }
      else if (netState == NET_NOBRIDGE) { top = "Can't reach Ken on the Mac."; target = face::sorry(); }
      else if (quiet < 8) top = "Hold the button and talk.";
      break;
    case UI_LISTEN: target = face::listening(); target.sy += level * 0.10f; target.sx -= level * 0.04f; break;
    case UI_WORK: target = face::thinking(); target.lx += 4.2f * sinf(since * 1.75f); break;
    case UI_REPLY: target = face::small(); if (job.running) target.dots = 1; break;
    case UI_ERROR: target = face::sorry(); break;
    case UI_STATUS: target = face::small(); break;
  }
  // breathing, and a blink now and then, so it is alive but calm
  float br = 0.022f * sinf(t * 2.4f); target.sy += br; target.sx -= br * 0.6f;
  float bl = fmodf(t, 4.7f); if (target.openL > 0.5f && bl < 0.16f) { float d = fabsf(bl - 0.08f) / 0.08f; target.openL *= d; target.openR *= d; if (d < 0.25f) target.curveL = target.curveR = -0.5f; }
  if (hopAt) { float u = (millis() - hopAt) / 340.0f; if (u < 1) target.hop = 15 * 4 * u * (1 - u) * target.size; else hopAt = 0; }
  face::ease(pose, target, 0.28f);
  pose.curveL = target.curveL; pose.curveR = target.curveR;      // which way a closed eye bends is not something to fade
  face::draw((uint16_t*)canvas.getBuffer(), pose, t);

  canvas.setFont(&fonts::DejaVu12);
  if (ui == UI_IDLE) { if (top.length()) textBlock(top, 22, C_DIM, 4); statusDot(); }
  else if (ui == UI_LISTEN) {
    int s = (millis() - recStart) / 1000; char buf[12]; snprintf(buf, sizeof(buf), "%d:%02d", s / 60, s % 60);
    canvas.setFont(&fonts::DejaVu18); canvas.setTextColor(C_TEXT); canvas.setTextDatum(top_center); canvas.drawString(buf, 67, 22);
    int w = (int)(level * 90); canvas.fillRoundRect(67 - w / 2 - 2, 52, w + 4, 4, 2, 0xEC07);
    if (s >= MAX_SECONDS - 10) { canvas.setFont(&fonts::DejaVu12); canvas.setTextColor(C_WARM); canvas.drawString(String(MAX_SECONDS - s) + " s left", 67, 66); }
  } else if (ui == UI_WORK) {
    if (shownHeard.length()) textBlock(shownHeard, 10, C_DIM, 5);
  } else if (ui == UI_REPLY) {
    wrap(shownReply); if (page >= pages()) page = pages() - 1;
    canvas.setTextColor(C_TEXT); canvas.setTextDatum(top_left);
    for (int i = 0; i < LINES_PER_PAGE; i++) { int k = page * LINES_PER_PAGE + i; if (k < (int)lines.size()) canvas.drawString(lines[k], TEXT_X, 8 + i * LINE_H); }
    if (pages() > 1) { canvas.setFont(&fonts::Font0); canvas.setTextColor(C_DIM); canvas.setTextDatum(bottom_right); canvas.drawString(String(page + 1) + "/" + String(pages()) + " >", 131, 236); }
  } else if (ui == UI_ERROR) {
    textBlock(errorText, 14, C_WARM, 7);
  } else if (ui == UI_STATUS) {
    String s = String(FW_VERSION) + "\nWi-Fi: " + (WiFi.status() == WL_CONNECTED ? WiFi.SSID() + " " + String(WiFi.RSSI()) + " dBm" : String("not joined")) +
               "\nMac: " + (netState == NET_OK ? "reached" : "not reached") + "\nBattery: " + String(M5.Power.getBatteryLevel()) + "% " + String(M5.Power.getBatteryVoltage()) + " mV" +
               (M5.Power.isCharging() ? " charging" : "") + "\nVoice: " + (cfgSpeak ? "on" : "off") + " (hold side button)";
    textBlock(s, 8, C_TEXT, 11);
  }
  canvas.pushSprite(0, 0);
  // dim when left alone, to save the battery
  if (ui == UI_IDLE) setBright(quiet > 120 ? 0 : quiet > 25 ? 40 : 150); else setBright(170);
}

// ---------------------------------------------------------------- recording and sound
static void gotChunk(const int16_t* b) {             // one finished 50 ms piece from the microphone
  int peak = 0; for (int i = 0; i < CH; i++) { int v = abs(b[i]); if (v > peak) peak = v; }
  chunkCount++;
  if (!micLive) {                                    // just switched on: the chip gives exact zeros until it is awake
    if (peak == 0) return;
    micLive = true; warmMs = millis() - micBeginMs;
  }
  micPeak = peak;
  xSemaphoreTake(recLock, portMAX_DELAY);
  if (recOn) { if (recN + CH <= MAX_N) { memcpy(recBuf + recN, b, CH * 2); recN += CH; } }
  else { memcpy(preRing + prePos, b, CH * 2); prePos = (prePos + CH) % PRE; if (preFill < PRE) preFill += CH; }
  xSemaphoreGive(recLock);
}

static void audioTask(void*) {
  int k = 0;
  M5.Speaker.end();
  for (;;) {
    AMode want = otaBusy ? A_OFF : aWant;
    if (want != aMode) {
      if (aMode == A_MIC) M5.Mic.end();
      if (aMode == A_SPK) { M5.Speaker.stop(); M5.Speaker.end(); }
      if (want == A_MIC) {
        xSemaphoreTake(recLock, portMAX_DELAY); prePos = preFill = 0; xSemaphoreGive(recLock);
        micLive = false; micPeak = 0; k = 0; micBeginMs = millis(); M5.Mic.begin();
      }
      if (want == A_SPK) { M5.Speaker.begin(); M5.Speaker.setVolume(cfgVolume); lastPlayMs = millis(); }
      aMode = want;
      continue;
    }
    if (aMode != A_MIC) { vTaskDelay(pdMS_TO_TICKS(2)); continue; }
    // Three small buffers in turn, two always waiting at the microphone: when the third is accepted, the oldest is finished.
    if (!M5.Mic.record(capBuf[k % 3], CH, RATE)) { vTaskDelay(pdMS_TO_TICKS(5)); continue; }
    k++;
    if (k >= 3) gotChunk(capBuf[(k - 3) % 3]);
  }
}

static bool audioMode(AMode m, uint32_t waitMs) {    // ask the sound task for the microphone or the speaker, and wait for it
  aWant = m; uint32_t t0 = millis();
  while (aMode != m && millis() - t0 < waitMs) delay(1);
  return aMode == m;
}
static void beep(int hz, int ms) { if (audioMode(A_SPK, 600)) { M5.Speaker.tone(hz, ms, 1); lastPlayMs = millis(); } }

static bool needRelease = false;
static void record() {                               // runs while the front button is held; a press always gets here at once
  uint32_t pressMs = millis();
  bool wasSpeaking = aWant != A_MIC || aMode != A_MIC;
  audioMode(A_MIC, 1500);                            // an answer being spoken stops here; when idle the microphone is already on
  switchMs = wasSpeaking ? millis() - pressMs : 0;
  xSemaphoreTake(lockH, portMAX_DELAY);
  uint32_t seq = ++curSeq;                           // from here the older answer is dead: nothing of it is shown or spoken
  freeSegs();
  job.heard = ""; job.reply = ""; job.error = ""; job.running = job.done = job.failed = job.fresh = false;
  xSemaphoreGive(lockH);
  shownHeard = ""; shownReply = ""; errorText = ""; page = 0;
  xSemaphoreTake(recLock, portMAX_DELAY);            // the recording starts with the 0.2 s heard just before the press
  size_t pre = 0;
  for (; pre < preFill; pre++) recBuf[pre] = preRing[(prePos + PRE - preFill + pre) % PRE];
  prePos = preFill = 0; recN = pre; recPre = pre; recOn = true;
  xSemaphoreGive(recLock);
  go(UI_LISTEN); recStart = pressMs; level = 0;
  bool held = true;
  while (held && recN + CH * 6 < MAX_N) {
    float l = min(1.0f, micPeak / 12000.0f); level += (l - level) * 0.5f;
    render(); M5.update(); delay(4);
    held = fakeHoldUntil ? millis() < fakeHoldUntil : M5.BtnA.isPressed();
  }
  uint32_t relMs = millis();
  // the last pieces are still inside the microphone: wait for them, so the end of the last word is in the recording
  for (uint32_t c0 = chunkCount; chunkCount - c0 < 4 && millis() - relMs < 500;) delay(2);
  xSemaphoreTake(recLock, portMAX_DELAY); recOn = false; size_t n = recN; xSemaphoreGive(recLock);
  if (held) needRelease = true;                      // stopped by the time limit with the button still down: wait for a release
  fakeHoldUntil = 0;
  if (relMs - pressMs < (uint32_t)MIN_HOLD_MS) { go(UI_IDLE); return; }   // a tap, not a hold: it only stops the answer
  if (n < (size_t)RATE / 2) { errorText = "I wasn't listening yet. Say it again."; go(UI_ERROR); return; }
  // hand the recording to the network task. Its buffer is free unless the one before is still going out (the Mac is not
  // answering): then wait, and after 1.5 s the older one gives way.
  job.running = true; go(UI_WORK);
  for (uint32_t t0 = millis();;) {
    xSemaphoreTake(lockH, portMAX_DELAY);
    if (!netSending && !pend.ready) {
      int16_t* x = recBuf; recBuf = sendBuf; sendBuf = x;
      pend.n = n; pend.seq = seq; pend.endMs = relMs; pend.ready = true; wantBuf = false;
      xSemaphoreGive(lockH); break;
    }
    if (millis() - t0 > 1500) { if (netSending) wantBuf = true; else pend.ready = false; }
    xSemaphoreGive(lockH);
    render(); delay(5);
  }
}

// ---------------------------------------------------------------- set-up and tests over USB
static void shot() {                                 // the screen as text, so the Mac can look at it
  uint16_t* fb = (uint16_t*)canvas.getBuffer();
  Serial.printf("SHOT %d %d\n", face::SW, face::SH);
  for (int y = 0; y < face::SH; y++) { for (int x = 0; x < face::SW; x++) Serial.printf("%04x", face::sw(fb[y * face::SW + x])); Serial.println(); if (y % 16 == 0) Serial.flush(); }
  Serial.println("END");
}
static void command(String line) {
  line.trim(); int sp = line.indexOf(' ');
  String cmd = sp < 0 ? line : line.substring(0, sp), arg = sp < 0 ? "" : line.substring(sp + 1);
  if (cmd == "wifi") {                               // wifi <name><TAB><password>
    int tab = arg.indexOf('\t'); String ssid = tab < 0 ? arg : arg.substring(0, tab), pass = tab < 0 ? "" : arg.substring(tab + 1);
    bool found = false; for (auto& n : nets) if (n.ssid == ssid) { n.pass = pass; found = true; }
    if (!found) { if (nets.size() >= 4) nets.erase(nets.begin()); nets.push_back({ssid, pass}); }
    saveNets(); wifiChanged = true; Serial.println("OK wifi saved");
  } else if (cmd == "wificlear") { nets.clear(); saveNets(); wifiChanged = true; Serial.println("OK");
  } else if (cmd == "key") { cfgKey = arg; prefs.putString("key", arg); pingNow = true; Serial.println("OK key saved");
  } else if (cmd == "host") { cfgHost = arg; prefs.putString("host", arg); bridgeIp = ""; pingNow = true; Serial.println("OK");
  } else if (cmd == "ip") { cfgIp = arg; prefs.putString("ip", arg); bridgeIp = ""; pingNow = true; Serial.println("OK");
  } else if (cmd == "port") { cfgPort = arg.toInt(); prefs.putInt("port", cfgPort); Serial.println("OK");
  } else if (cmd == "vol") { cfgVolume = constrain(arg.toInt(), 0, 255); prefs.putInt("vol", cfgVolume); M5.Speaker.setVolume(cfgVolume); Serial.println("OK");
  } else if (cmd == "speak") { cfgSpeak = arg != "0"; prefs.putBool("speak", cfgSpeak); Serial.println("OK");
  } else if (cmd == "dry") { cfgDry = arg != "0"; Serial.println("OK");
  } else if (cmd == "rec") { fakeHoldUntil = millis() + max(700L, arg.toInt()); Serial.println("OK recording");
  } else if (cmd == "next") { fakeHoldUntil = 1; Serial.println("OK");
  } else if (cmd == "tone") { beep(880, 300); Serial.println("OK");
  } else if (cmd == "shot") { shot();
  } else if (cmd == "ota") { otaForce = true; pingNow = true; Serial.println("OK asking the Mac for a newer program");
  } else if (cmd == "dl" && arg == "yes") {            // download mode without the button (for loading over USB)
    Serial.println("OK download mode"); delay(200); REG_WRITE(RTC_CNTL_OPTION1_REG, RTC_CNTL_FORCE_DOWNLOAD_BOOT); esp_restart();
  } else if (cmd == "reboot") { Serial.println("OK"); delay(100); ESP.restart();
  } else if (cmd == "status") {
    JsonDocument d; d["fw"] = FW_VERSION; d["board"] = (int)M5.getBoard(); d["ui"] = (int)ui; d["net"] = (int)netState;
    d["wifi"] = WiFi.status() == WL_CONNECTED ? WiFi.SSID() : ""; d["rssi"] = WiFi.RSSI(); d["ip"] = WiFi.localIP().toString();
    d["bridge"] = bridgeIp; d["host"] = cfgHost; d["key"] = cfgKey.length() > 0; d["networks"] = nets.size();
    d["battery"] = M5.Power.getBatteryLevel(); d["mv"] = M5.Power.getBatteryVoltage(); d["charging"] = (int)M5.Power.isCharging();
    d["psram"] = ESP.getPsramSize(); d["heap"] = ESP.getFreeHeap(); d["speak"] = cfgSpeak; d["vol"] = cfgVolume; d["up"] = millis() / 1000;
    xSemaphoreTake(lockH, portMAX_DELAY); d["heard"] = job.heard; d["reply"] = job.reply; d["error"] = job.error; xSemaphoreGive(lockH);
    d["seq"] = (int)curSeq; d["follow"] = (int)fol.active; d["running"] = (int)job.running; d["sent"] = (int)sentOk; d["failed"] = (int)sentFail; d["retried"] = (int)retried;
    d["pend"] = (int)pend.ready * 10 + (int)netSending; d["amode"] = (int)aMode; d["live"] = (int)micLive; d["warm_ms"] = (int)warmMs; d["switch_ms"] = (int)switchMs; d["rec_n"] = (int)recN; d["pre_n"] = (int)recPre; d["playing"] = (int)(aMode == A_SPK && M5.Speaker.isPlaying()); d["ota"] = otaWant.length() ? 1 : 0; d["md5"] = ESP.getSketchMD5(); d["segs"] = (int)segReady; d["tail_ms"] = (int)tailMs; d["mic_peak"] = (int)micPeak;
    Serial.print("STATUS "); serializeJson(d, Serial); Serial.println();
  } else if (cmd.length()) Serial.println("ERR unknown");
}

// ---------------------------------------------------------------- main
void setup() {
  auto cfg = M5.config(); cfg.serial_baudrate = 115200; cfg.internal_mic = true; cfg.internal_spk = true;
  M5.begin(cfg);
  Serial.setTxTimeoutMs(20);
  M5.Display.setRotation(0); M5.Display.setBrightness(150);
  canvas.setColorDepth(16); canvas.createSprite(face::SW, face::SH);
  recBuf = (int16_t*)ps_malloc(MAX_N * 2); sendBuf = (int16_t*)ps_malloc(MAX_N * 2);
  lockH = xSemaphoreCreateMutex(); recLock = xSemaphoreCreateMutex();
  bootId = esp_random();
  loadSettings();
  esp_ota_img_states_t st;
  otaPending = esp_ota_get_state_partition(esp_ota_get_running_partition(), &st) == ESP_OK && st == ESP_OTA_IMG_PENDING_VERIFY;
  if (!otaPending) otaValid = true;
  M5.Speaker.setVolume(cfgVolume);
  xTaskCreatePinnedToCore(netTask, "net", 16384, nullptr, 1, nullptr, 0);
  xTaskCreatePinnedToCore(audioTask, "sound", 8192, nullptr, 2, nullptr, 1);
  go(UI_IDLE);
}

void loop() {
  static String line;
  while (Serial.available()) { char ch = Serial.read(); if (ch == '\n') { command(line); line = ""; } else if (ch != '\r' && line.length() < 300) line += ch; }
  M5.update();
  lastTouchNet = lastTouch; uiNet = (int)ui;
  // a program that came over Wi-Fi and can't reach the Mac within two minutes: go back to the one before
  if (otaPending && !otaValid && millis() > 120000) { Serial.println("OTA: new program never reached the Mac, rolling back"); delay(200); esp_ota_mark_app_invalid_rollback_and_reboot(); }
  if (otaBusy) {
    canvas.fillSprite(C_BG); canvas.setFont(&fonts::DejaVu12); textBlock("Updating myself over Wi-Fi. Leave me on for a minute.", 60, C_TEXT, 6); canvas.pushSprite(0, 0);
    setBright(150); fakeHoldUntil = 0; delay(100); return;
  }
  bool sideClick = M5.BtnB.wasClicked() || fakeHoldUntil == 1; if (fakeHoldUntil == 1) fakeHoldUntil = 0;
  if (M5.BtnA.wasPressed() || M5.BtnB.wasPressed()) lastTouch = millis();
  if (!M5.BtnA.isPressed()) needRelease = false;

  // The front button always wins: whatever is on the screen or being said, a press starts a new question at once.
  if ((M5.BtnA.isPressed() && !needRelease) || fakeHoldUntil > 1) {
    if (netState == NET_NOCFG || !recBuf || !sendBuf) { lastTouch = millis(); fakeHoldUntil = 0; }
    else record();
  }
  // what the network task has brought back
  if (ui == UI_WORK || ui == UI_REPLY) {
    xSemaphoreTake(lockH, portMAX_DELAY);
    shownHeard = job.heard;
    bool fresh = job.fresh; job.fresh = false; if (fresh) shownReply = job.reply;
    bool failed = job.failed; if (failed) { errorText = job.error; job.failed = false; }
    bool done = job.done;
    xSemaphoreGive(lockH);
    if (fresh && ui == UI_WORK) { go(UI_REPLY); page = 0; hopAt = millis(); pose = face::done(); pose.size = 0.5f; pose.baseY = 236; }
    if (failed && shownReply.length() == 0) { go(UI_ERROR); if (cfgSpeak) beep(330, 180); }
    else if (ui == UI_WORK && done && !fresh && shownReply.length() == 0) go(UI_IDLE);       // finished with nothing to show
    if (segPlayed < segReady && cfgSpeak) audioMode(A_SPK, 600);     // something to say: the microphone hands over to the speaker
    while (segPlayed < segReady && (aMode != A_SPK || M5.Speaker.isPlaying(0) < 2)) {   // next spoken piece: plays now, or right after the one playing
      Seg& g = segs[segPlayed];
      if (g.p && g.n && cfgSpeak && aMode == A_SPK) { M5.Speaker.playRaw(g.p, g.n, RATE, false, 1, 0, false); lastPlayMs = millis(); }
      segPlayed++;
    }
  }
  // Nothing left to say: back to the microphone, so it is already running at the next press.
  if (aWant == A_SPK && aMode == A_SPK) {
    if (M5.Speaker.isPlaying()) lastPlayMs = millis();
    else if (segPlayed >= segReady && millis() - lastPlayMs > (job.running ? 2500u : 300u)) aWant = A_MIC;
  }
  if (sideClick) {
    if (ui == UI_REPLY) { M5.Speaker.stop(); segPlayed = segReady; if (page + 1 < pages()) page++; else go(UI_IDLE); }
    else if (ui == UI_ERROR || ui == UI_STATUS) go(UI_IDLE);
    else if (ui == UI_IDLE) go(UI_STATUS);
  }
  if (M5.BtnB.wasHold()) { cfgSpeak = !cfgSpeak; prefs.putBool("speak", cfgSpeak); if (!cfgSpeak) { M5.Speaker.stop(); segPlayed = segReady; } else beep(880, 80); go(UI_STATUS); }
  uint32_t age = millis() - stateSince;
  if ((ui == UI_ERROR && age > 12000) || (ui == UI_STATUS && age > 8000) || (ui == UI_REPLY && !job.running && millis() - lastTouch > 90000 && !M5.Speaker.isPlaying())) go(UI_IDLE);
  if (ui != UI_LISTEN) render();
  delay(ui == UI_IDLE && millis() - lastTouch > 120000 ? 120 : 25);
}
