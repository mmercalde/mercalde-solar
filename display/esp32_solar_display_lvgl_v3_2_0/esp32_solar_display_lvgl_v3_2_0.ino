// ESP32 Solar System Display - LVGL V3.2.0
// For Ideaspark ESP32 1.9" ST7789 TFT Display Board
//
// V3.2.0: The solar dashboard's look.
//         - Background is the dashboard's 3D house model, rendered once (house_bg.h).
//           It is a still picture; nothing on these screens animates.
//         - Dashboard palette: amber solar, green battery, cyan load, purple generators.
//         - Battery ring shows the agent's usable % (as the dashboard does), and the
//           Battery Monitor's SOC, labelled "monitor", when the agent has none.
//         - MEP / KUB chips follow the AGS action: running, starting, stopping, auto, off.
//         - /data is parsed through a filter, so the Pi5 adding keys cannot overflow it.
//         - Screens and data handling moved to solar_ui.h and solar_data.h.
//         Unchanged from V3.1.3: pins, rotation, WiFi, watchdogs, auto-reboot, boot
//         sequence, BOOT-button toggle, automatic switch to the generator screen.
//
// V3.1.3: Stability improvements:
//         - Scheduled auto-reboot every 4 hours (prevents memory fragmentation freeze)
//         - Hardware watchdog enabled (8 second timeout)
//         - HTTP timeout reduced to prevent hangs
//         - Heap monitoring with low-memory reboot
// V3.1.2: WiFi watchdog improvements
// V3.1.1: UI fixes - pure black cards, proper LED colors
// V3.1.0: Pulsating LEDs, multi-color arc, animated sun
//
// Hardware: Ideaspark ESP32 + 1.9" ST7789 (170x320)
// Data Source: the solar dashboard's /data (see dataURL below)

#include <WiFi.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <lvgl.h>
#include <TFT_eSPI.h>
#include <esp_task_wdt.h>  // V3.1.3: Hardware watchdog

#include "solar_data.h"
#include "solar_ui.h"

// --- WiFi Configuration ---
const char* ssid = "MyVPN_WiFi_TEST";
const char* password = "";

// --- Data Source: the Pi5 dashboard, on its WiFi-lab address ---
// V3.1.3 still named the retired ESP8266 (192.168.6.72). The generator
// action codes and the usable % this version shows exist only on the Pi5.
const char* dataURL = "http://192.168.6.1:8080/data";
// The agent's usable %, served by the same dashboard. If this does not answer,
// the display falls back to the Battery Monitor's SOC on its own.
const char* usableURL = "http://192.168.6.1:8080/history/api/usable";

// --- Display Configuration ---
#define SCREEN_WIDTH  170
#define SCREEN_HEIGHT 320
#define LCD_BLK       32

// This panel shows red and blue exchanged (V3.1.x worked around it colour by
// colour: "lv_color_make is BGR on this display"). With this set to 1 the
// exchange is undone once, in the flush, so every colour and the house picture
// can be written as true RGB. If amber shows as blue, set it to 0.
#define PANEL_SWAP_RB 1

// --- Button Configuration ---
// KEY21 (GPIO 34) turns off the display - DO NOT USE
// Using BOOT button (GPIO 0) on front of board only
#define BUTTON_PIN 0  // BOOT button on front of board

// --- WiFi Watchdog (V3.1.2 - More aggressive) ---
#define WIFI_CHECK_INTERVAL 10000    // Check every 10 seconds (was 30)
#define WIFI_REBOOT_TIMEOUT 180000   // Reboot after 3 minutes disconnected (was 5)
unsigned long lastWifiCheck = 0;
unsigned long wifiLostTime = 0;

// --- V3.1.3: Scheduled Auto-Reboot ---
#define AUTO_REBOOT_HOURS 4                         // Reboot every 4 hours
#define AUTO_REBOOT_MS (AUTO_REBOOT_HOURS * 60UL * 60UL * 1000UL)
#define HEAP_MIN_THRESHOLD 20000                    // Reboot if heap drops below 20KB
unsigned long bootTime = 0;

// --- V3.1.3: Hardware Watchdog ---
#define WDT_TIMEOUT_SEC 10  // V3.2.0: 10 s, so one slow HTTP read (3 s connect + 5 s) has room

// --- TFT Display ---
TFT_eSPI tft = TFT_eSPI();

// --- LVGL Buffer ---
static lv_disp_draw_buf_t draw_buf;
static lv_color_t buf1[SCREEN_WIDTH * 20];
static lv_color_t buf2[SCREEN_WIDTH * 20];

SolarData solarData;

// --- Screen State ---
UiScreen currentScreen = UI_SCREEN_SOLAR;
bool forceGeneratorScreen = false;

// --- Timing ---
unsigned long lastFetch = 0;
const unsigned long fetchInterval = 5000;
unsigned long lastUsableFetch = 0;
const unsigned long usableInterval = 60000;   // the dashboard asks once a minute too
unsigned long lastButtonPress = 0;

// ============================================
// LVGL DISPLAY DRIVER
// ============================================

void my_disp_flush(lv_disp_drv_t *disp, const lv_area_t *area, lv_color_t *color_p) {
  uint32_t w = (area->x2 - area->x1 + 1);
  uint32_t h = (area->y2 - area->y1 + 1);
#if PANEL_SWAP_RB
  for (uint32_t i = 0; i < w * h; i++) {
    uint16_t r = color_p[i].ch.red;
    color_p[i].ch.red = color_p[i].ch.blue;
    color_p[i].ch.blue = r;
  }
#endif
  tft.startWrite();
  tft.setAddrWindow(area->x1, area->y1, w, h);
  tft.pushColors((uint16_t *)&color_p->full, w * h, true);
  tft.endWrite();
  lv_disp_flush_ready(disp);
}

// ============================================
// BOOT SEQUENCE (TFT - before LVGL init)
// V3.1.2: Dramatic animated sun with corona, flares, rotating rays
// ============================================

// Helper function to draw a filled triangle for flares
void drawFlare(int cx, int cy, float angle, int innerR, int outerR, int width, uint16_t color) {
  float rad = angle * 3.14159 / 180.0;
  float perpRad = (angle + 90) * 3.14159 / 180.0;
  
  int x1 = cx + cos(rad) * innerR;
  int y1 = cy + sin(rad) * innerR;
  int x2 = cx + cos(rad) * outerR;
  int y2 = cy + sin(rad) * outerR;
  int x3 = cx + cos(rad) * innerR + cos(perpRad) * width;
  int y3 = cy + sin(rad) * innerR + sin(perpRad) * width;
  int x4 = cx + cos(rad) * innerR - cos(perpRad) * width;
  int y4 = cy + sin(rad) * innerR - sin(perpRad) * width;
  
  tft.fillTriangle(x3, y3, x4, y4, x2, y2, color);
}

void drawBootSequence() {
  int centerX = SCREEN_WIDTH / 2;
  int centerY = 110;
  
  // Fade in from black to deep space blue
  for (int i = 0; i < 20; i++) {
    tft.fillScreen(tft.color565(0, 0, i/2));
    delay(30);
  }
  
  // Phase 1: Corona emergence (outer glow expands) - red/orange
  // Note: TFT_eSPI color565 is RGB, but swapping for correct display
  for (int r = 5; r < 55; r += 2) {
    // Outer corona glow - multiple layers with red tones
    uint8_t alpha = 255 - (r * 3);
    if (alpha > 200) alpha = 200;
    tft.drawCircle(centerX, centerY, r + 10, tft.color565(0, 0, alpha/2));  // Deep red outer
    tft.drawCircle(centerX, centerY, r + 8, tft.color565(0, alpha/8, alpha));  // Red
    tft.drawCircle(centerX, centerY, r, tft.color565(0, alpha/3, alpha));  // Red-orange
    delay(20);
  }
  
  // Phase 2: Animated sun with all effects - run for ~7 seconds
  unsigned long startTime = millis();
  float rotation1 = 0;
  float rotation2 = 180;
  int pulsePhase = 0;
  
  while (millis() - startTime < 7000) {
    // Clear sun area
    tft.fillCircle(centerX, centerY, 65, tft.color565(0, 0, 8));
    
    // Calculate pulse values
    float pulse1 = (sin(pulsePhase * 0.1) + 1.0) / 2.0;  // 0 to 1
    float pulse2 = (sin(pulsePhase * 0.15 + 1.5) + 1.0) / 2.0;
    float pulse3 = (sin(pulsePhase * 0.08 + 3.0) + 1.0) / 2.0;
    
    // Outer corona flares (flickering) - deep red/orange
    for (int i = 0; i < 12; i++) {
      float flareAngle = rotation1 + (i * 30);
      int flareLen = 45 + (int)(15 * pulse1 * ((i % 3 == 0) ? 1.2 : 0.8));
      uint8_t flareR = 200 + (int)(55 * pulse2);
      uint8_t flareG = 20 + (int)(40 * pulse1);  // Less green = more red
      drawFlare(centerX, centerY, flareAngle, 30, flareLen, 3 + (i % 2), tft.color565(0, flareG, flareR));
    }
    
    // Layer 1: Outer rays (rotate clockwise) - 8 rays - orange/red
    for (int i = 0; i < 8; i++) {
      float angle = rotation1 + (i * 45);
      float rad = angle * 3.14159 / 180.0;
      int innerR = 28 + (int)(3 * pulse1);
      int outerR = 42 + (int)(8 * pulse2);
      int x1 = centerX + cos(rad) * innerR;
      int y1 = centerY + sin(rad) * innerR;
      int x2 = centerX + cos(rad) * outerR;
      int y2 = centerY + sin(rad) * outerR;
      
      uint8_t r = 255;
      uint8_t g = 80 + (int)(50 * pulse1);  // More red (less green)
      tft.drawLine(x1, y1, x2, y2, tft.color565(0, g, r));
      tft.drawLine(x1+1, y1, x2+1, y2, tft.color565(0, g, r));
    }
    
    // Layer 2: Inner rays (rotate counter-clockwise) - 8 rays offset - orange
    for (int i = 0; i < 8; i++) {
      float angle = rotation2 + (i * 45) + 22.5;  // Offset by 22.5 degrees
      float rad = angle * 3.14159 / 180.0;
      int innerR = 22 + (int)(2 * pulse2);
      int outerR = 32 + (int)(5 * pulse3);
      int x1 = centerX + cos(rad) * innerR;
      int y1 = centerY + sin(rad) * innerR;
      int x2 = centerX + cos(rad) * outerR;
      int y2 = centerY + sin(rad) * outerR;
      
      uint8_t r = 255;
      uint8_t g = 120 + (int)(50 * pulse2);  // Orange
      tft.drawLine(x1, y1, x2, y2, tft.color565(0, g, r));
    }
    
    // Corona glow rings (pulsing) - red/orange
    int glowSize = 26 + (int)(4 * pulse1);
    tft.drawCircle(centerX, centerY, glowSize + 8, tft.color565(0, 0, 150 + (int)(50*pulse2)));  // Deep red
    tft.drawCircle(centerX, centerY, glowSize + 6, tft.color565(0, 30, 200 + (int)(55*pulse1)));  // Red
    tft.drawCircle(centerX, centerY, glowSize + 4, tft.color565(0, 60 + (int)(40*pulse3), 255));  // Red-orange
    
    // Sun core - gradient from outside: RED -> ORANGE -> YELLOW -> WHITE center
    int coreSize = 20 + (int)(3 * pulse1);
    tft.fillCircle(centerX, centerY, coreSize, tft.color565(0, 50, 220 + (int)(35*pulse2)));  // Red outer
    tft.fillCircle(centerX, centerY, coreSize - 4, tft.color565(0, 80 + (int)(40*pulse1), 255));  // Red-orange
    tft.fillCircle(centerX, centerY, coreSize - 8, tft.color565(0, 140 + (int)(40*pulse3), 255));  // Orange
    tft.fillCircle(centerX, centerY, coreSize - 12, tft.color565(50, 200 + (int)(55*pulse1), 255));  // Yellow center
    
    // Flicker effect - random bright spots
    if (random(100) > 70) {
      float flickerAngle = random(360);
      float flickerRad = flickerAngle * 3.14159 / 180.0;
      int flickerDist = 10 + random(10);
      int fx = centerX + cos(flickerRad) * flickerDist;
      int fy = centerY + sin(flickerRad) * flickerDist;
      tft.fillCircle(fx, fy, 2 + random(2), tft.color565(200, 255, 255));  // Bright yellow-white
    }
    
    // Update rotations
    rotation1 += 2.5;  // Clockwise
    rotation2 -= 1.8;  // Counter-clockwise
    pulsePhase++;
    
    if (rotation1 >= 360) rotation1 -= 360;
    if (rotation2 < 0) rotation2 += 360;
    
    delay(30);
  }
  
  // Phase 3: Final static sun with text
  tft.fillScreen(tft.color565(0, 0, 8));
  
  // Draw final sun - red/orange/yellow
  for (int i = 0; i < 8; i++) {
    float angle = i * 45;
    float rad = angle * 3.14159 / 180.0;
    int x1 = centerX + cos(rad) * 28;
    int y1 = centerY + sin(rad) * 28;
    int x2 = centerX + cos(rad) * 48;
    int y2 = centerY + sin(rad) * 48;
    tft.drawLine(x1, y1, x2, y2, tft.color565(0, 100, 255));  // Orange rays
    tft.drawLine(x1+1, y1, x2+1, y2, tft.color565(0, 80, 255));
  }
  
  tft.fillCircle(centerX, centerY, 24, tft.color565(0, 40, 200));   // Red outer
  tft.fillCircle(centerX, centerY, 20, tft.color565(0, 80, 255));   // Red-orange
  tft.fillCircle(centerX, centerY, 15, tft.color565(0, 140, 255));  // Orange
  tft.fillCircle(centerX, centerY, 10, tft.color565(50, 200, 255)); // Yellow center
  
  // Title text
  tft.setTextColor(TFT_WHITE);
  tft.setTextSize(2);
  tft.setCursor(20, 200);
  tft.print("SOLAR SYSTEM");
  
  tft.setTextColor(tft.color565(255, 255, 0));  // Cyan (BGR)
  tft.setTextSize(2);  // V3.1.2: Slightly larger
  tft.setCursor(38, 225);  // V3.1.2: Centered
  tft.print("MONITOR");
  
  tft.setTextColor(tft.color565(64, 64, 64));
  tft.setCursor(45, 280);
  tft.print("LVGL V3.2.0");
  
  delay(1000);
}

void drawWiFiArc(int cx, int cy, int r1, int r2, int startAngle, int endAngle, uint16_t color) {
  for (int angle = startAngle; angle <= endAngle; angle += 5) {
    float rad = angle * 3.14159 / 180.0;
    int x = cx + cos(rad) * ((r1 + r2) / 2);
    int y = cy + sin(rad) * ((r1 + r2) / 2);
    tft.fillCircle(x, y, (r2 - r1) / 2, color);
  }
}

void connectWiFi() {
  tft.fillScreen(TFT_BLACK);
  
  tft.setTextColor(tft.color565(255, 255, 0));  // Cyan (BGR)
  tft.setTextSize(1);
  tft.setCursor(45, 160);
  tft.print("CONNECTING");
  
  WiFi.begin(ssid, password);
  
  int frame = 0;
  while (WiFi.status() != WL_CONNECTED) {
    int cx = SCREEN_WIDTH / 2;
    int cy = 100;
    
    tft.fillRect(cx - 55, cy - 55, 110, 70, TFT_BLACK);
    
    // V3.1.2: Blue and larger WiFi arcs
    for (int i = 0; i <= frame % 4; i++) {
      int r = 15 + (i * 14);  // Larger radius
      drawWiFiArc(cx, cy, r, r + 4, 225, 315, tft.color565(255, 0, 0));  // Blue (BGR)
    }
    tft.fillCircle(cx, cy + 5, 6, tft.color565(255, 0, 0));  // Blue dot, larger
    
    frame++;
    delay(300);
    
    if (frame > 50) {
      ESP.restart();
    }
  }
  
  Serial.println("\nWiFi Connected!");
  Serial.println(WiFi.localIP());
  
  // V3.1.2: Blue connected circle, larger, with pulsing animation
  tft.fillScreen(TFT_BLACK);
  
  // Pulsing blue circle for ~2 seconds
  for (int pulse = 0; pulse < 20; pulse++) {
    float pulseVal = (sin(pulse * 0.5) + 1.0) / 2.0;
    int circleSize = 35 + (int)(10 * pulseVal);
    uint8_t brightness = 150 + (int)(105 * pulseVal);
    
    tft.fillCircle(SCREEN_WIDTH / 2, 100, 50, TFT_BLACK);  // Clear area
    tft.fillCircle(SCREEN_WIDTH / 2, 100, circleSize, tft.color565(brightness, 0, 0));  // Blue (BGR)
    
    // White checkmark
    int ox = SCREEN_WIDTH / 2 - 15;
    int oy = 100;
    tft.drawLine(ox, oy, ox + 12, oy + 15, TFT_WHITE);
    tft.drawLine(ox + 12, oy + 15, ox + 35, oy - 15, TFT_WHITE);
    tft.drawLine(ox + 1, oy, ox + 13, oy + 15, TFT_WHITE);
    tft.drawLine(ox + 13, oy + 15, ox + 34, oy - 14, TFT_WHITE);
    
    delay(100);
  }
  
  tft.setTextColor(tft.color565(255, 0, 0));  // Blue (BGR)
  tft.setTextSize(2);
  tft.setCursor(25, 160);
  tft.print("CONNECTED!");
  
  delay(500);
}

// ============================================
// WIFI WATCHDOG (V3.1.2 - More aggressive)
// ============================================

void checkWiFiWatchdog() {
  static unsigned long lastReconnectAttempt = 0;
  static int reconnectCount = 0;
  
  if (WiFi.status() == WL_CONNECTED) {
    wifiLostTime = 0;
    reconnectCount = 0;
    return;
  }
  
  // WiFi is NOT connected
  if (wifiLostTime == 0) {
    wifiLostTime = millis();
    Serial.println("WiFi disconnected!");
  }
  
  unsigned long disconnectedTime = millis() - wifiLostTime;
  Serial.printf("WiFi down for %lu seconds, reconnect attempts: %d\n", 
                disconnectedTime / 1000, reconnectCount);
  
  // Try reconnecting every 10 seconds
  if (millis() - lastReconnectAttempt > 10000) {
    lastReconnectAttempt = millis();
    reconnectCount++;
    
    Serial.println("Attempting WiFi reconnect...");
    WiFi.disconnect();
    delay(100);
    WiFi.begin(ssid, password);
  }
  
  // After 3 minutes disconnected, do a full restart
  if (disconnectedTime > WIFI_REBOOT_TIMEOUT) {
    Serial.println("WiFi timeout (5 min) - rebooting ESP32!");
    delay(100);
    ESP.restart();
  }
  
  // After 10 failed attempts in a row, also restart
  if (reconnectCount > 10) {
    Serial.println("Too many reconnect failures - rebooting ESP32!");
    delay(100);
    ESP.restart();
  }
}

// ============================================
// SETUP
// ============================================

bool linkUp() {
  return solarData.dataValid && WiFi.status() == WL_CONNECTED;
}

void setup() {
  bootTime = millis();  // V3.1.3: Track boot time for scheduled reboot

  Serial.begin(115200);
  Serial.println("\n=== ESP32 Solar Display LVGL V3.2.0 ===");
  Serial.printf("Auto-reboot scheduled every %d hours\n", AUTO_REBOOT_HOURS);

  // Hardware watchdog (ESP-IDF v5.x API). The ESP32 core 3.x starts the
  // watchdog itself with a 5 s timeout, so init() fails ("TWDT already
  // initialized") and the 5 s stood: the 9 s boot animation then tripped it
  // and the board rebooted for ever. Reconfigure it instead, and only put this
  // task under it once the boot animation and the WiFi connect are done.
  esp_task_wdt_config_t wdt_config = {
    .timeout_ms = WDT_TIMEOUT_SEC * 1000,
    .idle_core_mask = (1 << 0) | (1 << 1),  // Watch both cores
    .trigger_panic = true
  };
  if (esp_task_wdt_init(&wdt_config) != ESP_OK) esp_task_wdt_reconfigure(&wdt_config);

  pinMode(BUTTON_PIN, INPUT_PULLUP);  // BOOT button on GPIO 0
  Serial.printf("BOOT button configured on GPIO %d\n", BUTTON_PIN);
  pinMode(LCD_BLK, OUTPUT);
  digitalWrite(LCD_BLK, HIGH);

  tft.init();
  tft.setRotation(2);  // V3.1.3: 180 degree rotation
  tft.fillScreen(TFT_BLACK);

  drawBootSequence();
  connectWiFi();

  lv_init();
  lv_disp_draw_buf_init(&draw_buf, buf1, buf2, SCREEN_WIDTH * 20);

  static lv_disp_drv_t disp_drv;
  lv_disp_drv_init(&disp_drv);
  disp_drv.hor_res = SCREEN_WIDTH;
  disp_drv.ver_res = SCREEN_HEIGHT;
  disp_drv.flush_cb = my_disp_flush;
  disp_drv.draw_buf = &draw_buf;
  lv_disp_drv_register(&disp_drv);

  ui_init();

  esp_task_wdt_add(NULL);  // from here on the loop must feed it
  Serial.printf("Hardware watchdog enabled: %d sec timeout\n", WDT_TIMEOUT_SEC);

  fetchData();
  fetchUsable();
  lastFetch = lastUsableFetch = millis();
  ui_update(solarData, linkUp());
}

// ============================================
// MAIN LOOP
// ============================================

void loop() {
  unsigned long now = millis();

  // V3.1.3: Feed hardware watchdog
  esp_task_wdt_reset();

#if !LV_TICK_CUSTOM
  // An lv_conf.h without LVGL's own millis() tick (any file written for
  // LVGL 9 has none) would leave every LVGL timer standing still. Feed it here.
  static unsigned long lastTick = now;
  lv_tick_inc(now - lastTick);
  lastTick = now;
#endif

  lv_timer_handler();
  checkButton();

  if (now - lastWifiCheck >= WIFI_CHECK_INTERVAL) {
    lastWifiCheck = now;
    checkWiFiWatchdog();

    // V3.1.3: Periodic heap and uptime logging
    uint32_t freeHeap = ESP.getFreeHeap();
    Serial.printf("Heap: %u bytes | Uptime: %lu min\n", freeHeap, (now - bootTime) / 60000);

    // V3.1.3: Reboot if heap is critically low
    if (freeHeap < HEAP_MIN_THRESHOLD) {
      Serial.println("CRITICAL: Heap too low - rebooting!");
      delay(100);
      ESP.restart();
    }
  }

  // V3.1.3: Scheduled auto-reboot
  if ((now - bootTime) >= AUTO_REBOOT_MS) {
    Serial.printf("Scheduled %d-hour reboot...\n", AUTO_REBOOT_HOURS);
    delay(100);
    ESP.restart();
  }

  // The generator screen comes up by itself while a generator is running.
  bool genRunning = genIsRunning(solarData.mep803aMode, solarData.mepAction)
                 || genIsRunning(solarData.kubotaMode, solarData.kubotaAction);
  if (!forceGeneratorScreen) {
    UiScreen newScreen = genRunning ? UI_SCREEN_GENERATOR : UI_SCREEN_SOLAR;
    if (newScreen != currentScreen) {
      currentScreen = newScreen;
      ui_show(currentScreen);
    }
  }

  if (now - lastFetch >= fetchInterval) {
    lastFetch = now;
    fetchData();
    ui_update(solarData, linkUp());
  } else if (now - lastUsableFetch >= usableInterval) {
    // Its own turn of the loop, so two requests never share one watchdog window.
    lastUsableFetch = now;
    fetchUsable();
  }

  delay(5);
}

void checkButton() {
  static bool lastState = HIGH;
  bool currentState = digitalRead(BUTTON_PIN);

  if (currentState != lastState) {
    lastState = currentState;

    if (currentState == LOW) {
      if (millis() - lastButtonPress > 300) {
        lastButtonPress = millis();
        Serial.println("BOOT button pressed - switching screens");
        currentScreen = (currentScreen == UI_SCREEN_SOLAR) ? UI_SCREEN_GENERATOR : UI_SCREEN_SOLAR;
        forceGeneratorScreen = (currentScreen == UI_SCREEN_GENERATOR);
        ui_show(currentScreen);
      }
    }
  }
}

// ============================================
// DATA FETCHING
// ============================================

// One GET, with the watchdog fed either side. Returns the HTTP code and leaves
// the body in `payload` on a 200.
int httpGet(const char* url, String& payload) {
  HTTPClient http;
  http.begin(url);
  http.setTimeout(5000);         // V3.1.3: Reduced to 5 seconds
  http.setConnectTimeout(3000);  // V3.1.3: Reduced to 3 seconds

  esp_task_wdt_reset();  // V3.1.3: Feed watchdog before HTTP request
  int httpCode = http.GET();
  esp_task_wdt_reset();  // V3.1.3: Feed watchdog after HTTP request

  if (httpCode == 200) payload = http.getString();
  http.end();
  return httpCode;
}

void fetchData() {
  // Check WiFi first
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("fetchData: WiFi not connected, skipping");
    solarData.dataValid = false;
    return;
  }

  String payload;
  int httpCode = httpGet(dataURL, payload);

  if (httpCode == 200) {
    if (parseSolarJson(payload.c_str(), solarData)) {
      Serial.printf("Data: SOC=%lu%%, V=%.2f, Solar=%luW\n",
                    (unsigned long)solarData.batterySOC, solarData.batteryVoltage,
                    (unsigned long)(solarData.mppt80Power + solarData.southPower + solarData.westPower));
    } else {
      Serial.println("JSON parse error");
      solarData.dataValid = false;
    }
  } else {
    // More detailed error messages
    Serial.printf("HTTP error: %d ", httpCode);
    switch(httpCode) {
      case -1: Serial.println("(Connection refused)"); break;
      case -2: Serial.println("(Send header failed)"); break;
      case -3: Serial.println("(Send payload failed)"); break;
      case -4: Serial.println("(Not connected)"); break;
      case -5: Serial.println("(Connection lost)"); break;
      case -11: Serial.println("(Read timeout)"); break;
      default: Serial.println(""); break;
    }
    solarData.dataValid = false;
  }

  // Print free heap for debugging memory issues
  static unsigned long lastHeapPrint = 0;
  if (millis() - lastHeapPrint > 30000) {
    lastHeapPrint = millis();
    Serial.printf("Free heap: %u bytes\n", ESP.getFreeHeap());
  }
}

// The agent's usable %. Any failure simply leaves the ring on the monitor's SOC.
void fetchUsable() {
  if (WiFi.status() != WL_CONNECTED) {
    solarData.usableValid = false;
    return;
  }
  String payload;
  int httpCode = httpGet(usableURL, payload);
  if (httpCode == 200 && parseUsableJson(payload.c_str(), solarData)) {
    Serial.printf("Usable: %.0f%%\n", solarData.usablePct);
  } else {
    solarData.usableValid = false;
    Serial.printf("Usable: not available (HTTP %d)\n", httpCode);
  }
}
