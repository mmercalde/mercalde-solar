// ESP32 Solar System Display - LVGL V3.1.3
// For Ideaspark ESP32 1.9" ST7789 TFT Display Board
// 
// V3.1.3: Stability improvements:
//         - Scheduled auto-reboot every 4 hours (prevents memory fragmentation freeze)
//         - Hardware watchdog enabled (8 second timeout)
//         - HTTP timeout reduced to prevent hangs
//         - Heap monitoring with low-memory reboot
//
// V3.1.2: WiFi watchdog improvements
// V3.1.1: UI fixes - pure black cards, proper LED colors
// V3.1.0: Pulsating LEDs, multi-color arc, animated sun
// 
// Hardware: Ideaspark ESP32 + 1.9" ST7789 (170x320)
// Data Source: ESP8266 at http://192.168.6.72:8081/data

#include <WiFi.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <lvgl.h>
#include <TFT_eSPI.h>
#include <esp_task_wdt.h>  // V3.1.3: Hardware watchdog

// --- WiFi Configuration ---
const char* ssid = "MyVPN_WiFi_TEST";
const char* password = "";

// --- ESP8266 Data Source ---
const char* dataURL = "http://192.168.6.72:8080/data";

// --- Display Configuration ---
#define SCREEN_WIDTH  170
#define SCREEN_HEIGHT 320
#define LCD_BLK       32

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
#define WDT_TIMEOUT_SEC 8  // 8 second watchdog timeout

// --- TFT Display ---
TFT_eSPI tft = TFT_eSPI();

// --- LVGL Buffer ---
static lv_disp_draw_buf_t draw_buf;
static lv_color_t buf1[SCREEN_WIDTH * 20];
static lv_color_t buf2[SCREEN_WIDTH * 20];

// --- Color Definitions (V3.1.1: Pure black cards) ---
#define COLOR_BG_BLACK    lv_color_hex(0x000000)
#define COLOR_BG_CARD     lv_color_hex(0x000000)  // V3.1.1: Changed to pure black
#define COLOR_BG_HEADER   lv_color_hex(0x000000)  // V3.1.1: Changed to pure black
#define COLOR_GRID        lv_color_hex(0x252525)

#define COLOR_WHITE       lv_color_hex(0xFFFFFF)
#define COLOR_LIGHT_GRAY  lv_color_hex(0xC0C0C0)
#define COLOR_MID_GRAY    lv_color_hex(0x808080)
#define COLOR_DIM         lv_color_hex(0x404040)

#define COLOR_CYAN        lv_color_hex(0x00FFFF)
#define COLOR_GREEN       lv_color_hex(0x00FF00)
#define COLOR_GREEN_DIM   lv_color_hex(0x003000)
#define COLOR_YELLOW      lv_color_hex(0xFFFF00)
#define COLOR_ORANGE      lv_color_hex(0xFF8000)
#define COLOR_RED         lv_color_hex(0xFF0000)
#define COLOR_RED_DIM     lv_color_hex(0x300000)
#define COLOR_MAGENTA     lv_color_hex(0xFF00FF)
#define COLOR_SOLAR_GOLD  lv_color_hex(0xFFC800)
#define COLOR_GEN_ORANGE  lv_color_hex(0xFF6000)

// --- Thresholds ---
const float MEP_START_V = 51.5;
const float MEP_STOP_V = 54.0;
const float KUBOTA_START_V = 51.1;
const float KUBOTA_STOP_V = 53.0;

// --- Data Structure ---
struct SolarData {
  int32_t acPower1 = 0;
  int32_t acPower2 = 0;
  int32_t acPower3 = 0;
  uint32_t chargePower1 = 0;
  uint32_t chargePower2 = 0;
  uint32_t chargePower3 = 0;
  float batteryVoltage = 0.0;
  uint32_t batterySOC = 0;
  uint32_t mppt80Power = 0;
  uint32_t southPower = 0;
  uint32_t westPower = 0;
  uint16_t mep803aMode = 0;
  uint16_t kubotaMode = 0;
  bool autoGenEnabled = true;
  bool dataValid = false;
};

SolarData solarData;

// --- Screen State ---
enum ScreenMode { SCREEN_SOLAR, SCREEN_GENERATOR };
ScreenMode currentScreen = SCREEN_SOLAR;
bool forceGeneratorScreen = false;

// --- Timing ---
unsigned long lastFetch = 0;
const unsigned long fetchInterval = 5000;
unsigned long lastButtonPress = 0;

// --- LVGL Objects ---
lv_obj_t* scr_solar = NULL;
lv_obj_t* scr_generator = NULL;

// Solar screen widgets
lv_obj_t* arc_battery = NULL;
lv_obj_t* lbl_soc = NULL;
lv_obj_t* lbl_voltage = NULL;
lv_obj_t* chart_data = NULL;
lv_chart_series_t* ser_voltage = NULL;
lv_chart_series_t* ser_load = NULL;
lv_obj_t* bar_mppt = NULL;
lv_obj_t* bar_south = NULL;
lv_obj_t* bar_west = NULL;
lv_obj_t* lbl_solar_total = NULL;
lv_obj_t* lbl_mppt_power = NULL;
lv_obj_t* lbl_south_power = NULL;
lv_obj_t* lbl_west_power = NULL;
lv_obj_t* lbl_mep_status = NULL;
lv_obj_t* lbl_kubota_status = NULL;
lv_obj_t* led_mep = NULL;
lv_obj_t* led_kubota = NULL;
lv_obj_t* lbl_load = NULL;
lv_obj_t* lbl_auto_status = NULL;
lv_obj_t* auto_badge = NULL;
lv_obj_t* led_connection = NULL;
lv_obj_t* sun_icon = NULL;

// Generator screen widgets
lv_obj_t* arc_gen_battery = NULL;
lv_obj_t* lbl_gen_soc = NULL;
lv_obj_t* lbl_gen_voltage = NULL;
lv_obj_t* lbl_charging_power = NULL;
lv_obj_t* lbl_gen_which = NULL;

// Animation state
lv_timer_t* anim_timer = NULL;
int sunPulsePhase = 0;
int connectionPulsePhase = 0;

// ============================================
// LVGL DISPLAY DRIVER
// ============================================

void my_disp_flush(lv_disp_drv_t *disp, const lv_area_t *area, lv_color_t *color_p) {
  uint32_t w = (area->x2 - area->x1 + 1);
  uint32_t h = (area->y2 - area->y1 + 1);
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
  tft.print("LVGL V3.1.2");
  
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
// HELPER FUNCTIONS
// ============================================

lv_color_t getBatteryColor(uint32_t soc) {
  if (soc >= 50) return COLOR_GREEN;
  else if (soc >= 25) return COLOR_YELLOW;
  else return COLOR_RED;
}

// ============================================
// SETUP
// ============================================

void setup() {
  bootTime = millis();  // V3.1.3: Track boot time for scheduled reboot
  
  Serial.begin(115200);
  Serial.println("\n=== ESP32 Solar Display LVGL V3.1.3 ===");
  Serial.printf("Auto-reboot scheduled every %d hours\n", AUTO_REBOOT_HOURS);
  
  // V3.1.3: Initialize hardware watchdog (ESP-IDF v5.x API)
  esp_task_wdt_config_t wdt_config = {
    .timeout_ms = WDT_TIMEOUT_SEC * 1000,
    .idle_core_mask = (1 << 0) | (1 << 1),  // Watch both cores
    .trigger_panic = true
  };
  esp_task_wdt_init(&wdt_config);
  esp_task_wdt_add(NULL);  // Add current task to watchdog
  Serial.printf("Hardware watchdog enabled: %d sec timeout\n", WDT_TIMEOUT_SEC);
  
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
  
  createSolarScreen();
  createGeneratorScreen();
  lv_scr_load(scr_solar);
  
  anim_timer = lv_timer_create(animationTimerCallback, 50, NULL);
  
  fetchData();
  updateSolarScreen();
}

// ============================================
// MAIN LOOP
// ============================================

void loop() {
  unsigned long now = millis();
  
  // V3.1.3: Feed hardware watchdog
  esp_task_wdt_reset();
  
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
  
  bool genRunning = (solarData.mep803aMode == 1 || solarData.kubotaMode == 1);
  if (!forceGeneratorScreen) {
    ScreenMode newScreen = genRunning ? SCREEN_GENERATOR : SCREEN_SOLAR;
    if (newScreen != currentScreen) {
      currentScreen = newScreen;
      switchScreen();
    }
  }
  
  if (now - lastFetch >= fetchInterval) {
    lastFetch = now;
    fetchData();
    if (currentScreen == SCREEN_SOLAR) updateSolarScreen();
    else updateGeneratorScreen();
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
        currentScreen = (currentScreen == SCREEN_SOLAR) ? SCREEN_GENERATOR : SCREEN_SOLAR;
        forceGeneratorScreen = (currentScreen == SCREEN_GENERATOR);
        switchScreen();
      }
    }
  }
}

void switchScreen() {
  if (currentScreen == SCREEN_GENERATOR) {
    lv_scr_load_anim(scr_generator, LV_SCR_LOAD_ANIM_MOVE_LEFT, 300, 0, false);
  } else {
    lv_scr_load_anim(scr_solar, LV_SCR_LOAD_ANIM_MOVE_RIGHT, 300, 0, false);
  }
}

// ============================================
// ANIMATION TIMER (V3.1.2 Enhanced)
// ============================================

void animationTimerCallback(lv_timer_t* timer) {
  sunPulsePhase = (sunPulsePhase + 8) % 360;
  connectionPulsePhase = (connectionPulsePhase + 10) % 360;
  
  // Connection LED - pulsating GREEN when connected, RED when not (V3.1.2)
  // Note: lv_color_make is BGR on this display
  if (led_connection != NULL) {
    float pulse = (sin(connectionPulsePhase * 3.14159 / 180.0) + 1.0) / 2.0;
    uint8_t brightness = 100 + (uint8_t)(155 * pulse);
    
    if (solarData.dataValid && WiFi.status() == WL_CONNECTED) {
      // Green pulsating (BGR: 0, G, 0)
      lv_obj_set_style_bg_color(led_connection, lv_color_make(0, brightness, 0), 0);
    } else {
      // Red pulsating (BGR: 0, 0, R)
      lv_obj_set_style_bg_color(led_connection, lv_color_make(0, 0, brightness), 0);
    }
  }
  
  // Sun icon - GREY when no solar, pulse ORANGE-RED when producing (V3.1.2)
  // Note: lv_color_make is BGR on this display
  if (sun_icon != NULL && currentScreen == SCREEN_SOLAR) {
    uint32_t totalSolar = solarData.mppt80Power + solarData.southPower + solarData.westPower;
    
    if (totalSolar > 100) {
      // Pulse orange-red when producing (BGR: 0, G, R)
      float pulse = (sin(sunPulsePhase * 3.14159 / 180.0) + 1.0) / 2.0;
      uint8_t r = 255;
      uint8_t g = 50 + (uint8_t)(80 * pulse);  // 50-130 range for orange-red
      lv_obj_set_style_bg_color(sun_icon, lv_color_make(0, g, r), 0);
      lv_obj_set_style_shadow_color(sun_icon, lv_color_make(0, g, r), 0);
      lv_obj_set_style_shadow_width(sun_icon, 8 + (int)(4 * pulse), 0);
      lv_obj_set_style_shadow_opa(sun_icon, LV_OPA_70, 0);
    } else {
      // Grey when no solar production
      lv_obj_set_style_bg_color(sun_icon, lv_color_make(80, 80, 80), 0);
      lv_obj_set_style_shadow_width(sun_icon, 0, 0);
    }
  }
  
  // Generator LEDs (also BGR)
  if (currentScreen == SCREEN_SOLAR) {
    float pulse = (sin(sunPulsePhase * 3.14159 / 180.0) + 1.0) / 2.0;
    
    if (led_mep != NULL) {
      if (solarData.mep803aMode == 1) {
        uint8_t b = 100 + (uint8_t)(155 * pulse);
        lv_obj_set_style_bg_color(led_mep, lv_color_make(0, b, 0), 0);  // Green
      } else {
        lv_obj_set_style_bg_color(led_mep, solarData.mep803aMode == 2 ? COLOR_YELLOW : COLOR_RED_DIM, 0);
      }
    }
    
    if (led_kubota != NULL) {
      if (solarData.kubotaMode == 1) {
        uint8_t b = 100 + (uint8_t)(155 * pulse);
        lv_obj_set_style_bg_color(led_kubota, lv_color_make(0, b, 0), 0);  // Green
      } else {
        lv_obj_set_style_bg_color(led_kubota, solarData.kubotaMode == 2 ? COLOR_YELLOW : COLOR_RED_DIM, 0);
      }
    }
  }
}

// ============================================
// DATA FETCHING (V3.1.2 - Better error handling)
// ============================================

void fetchData() {
  // Check WiFi first
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("fetchData: WiFi not connected, skipping");
    solarData.dataValid = false;
    return;
  }
  
  HTTPClient http;
  http.begin(dataURL);
  http.setTimeout(5000);  // V3.1.3: Reduced to 5 seconds
  http.setConnectTimeout(3000);  // V3.1.3: Reduced to 3 seconds
  
  esp_task_wdt_reset();  // V3.1.3: Feed watchdog before HTTP request
  int httpCode = http.GET();
  esp_task_wdt_reset();  // V3.1.3: Feed watchdog after HTTP request
  
  if (httpCode == 200) {
    String payload = http.getString();
    
    StaticJsonDocument<1024> doc;
    DeserializationError error = deserializeJson(doc, payload);
    
    if (!error) {
      solarData.acPower1 = doc["acPower1"] | 0;
      solarData.acPower2 = doc["acPower2"] | 0;
      solarData.acPower3 = doc["acPower3"] | 0;
      solarData.chargePower1 = doc["chargePower1"] | 0;
      solarData.chargePower2 = doc["chargePower2"] | 0;
      solarData.chargePower3 = doc["chargePower3"] | 0;
      solarData.batteryVoltage = doc["batteryVoltage"] | 0.0;
      solarData.batterySOC = doc["batterySOC"] | 0;
      solarData.mppt80Power = doc["mppt80PVPower"] | 0;
      solarData.southPower = doc["southArrayPVPower"] | 0;
      solarData.westPower = doc["westArrayPVPower"] | 0;
      solarData.mep803aMode = doc["mep803aMode"] | 0;
      solarData.kubotaMode = doc["kubotaMode"] | 0;
      solarData.autoGenEnabled = doc["autoGenEnabled"] | true;
      solarData.dataValid = true;
      
      Serial.printf("Data: SOC=%lu%%, V=%.2f, Solar=%luW\n", 
                    solarData.batterySOC, solarData.batteryVoltage,
                    solarData.mppt80Power + solarData.southPower + solarData.westPower);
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
  
  http.end();
  
  // Print free heap for debugging memory issues
  static unsigned long lastHeapPrint = 0;
  if (millis() - lastHeapPrint > 30000) {
    lastHeapPrint = millis();
    Serial.printf("Free heap: %u bytes\n", ESP.getFreeHeap());
  }
}

// ============================================
// SOLAR SCREEN CREATION (V3.1.1 Pure Black Cards)
// ============================================

void createSolarScreen() {
  scr_solar = lv_obj_create(NULL);
  lv_obj_set_style_bg_color(scr_solar, COLOR_BG_BLACK, 0);
  
  // --- Header ---
  lv_obj_t* header = lv_obj_create(scr_solar);
  lv_obj_set_size(header, 170, 32);
  lv_obj_set_pos(header, 0, 0);
  lv_obj_set_style_bg_color(header, COLOR_BG_BLACK, 0);  // V3.1.1: Pure black
  lv_obj_set_style_border_width(header, 0, 0);
  lv_obj_set_style_radius(header, 0, 0);
  lv_obj_set_style_pad_all(header, 0, 0);
  lv_obj_clear_flag(header, LV_OBJ_FLAG_SCROLLABLE);
  
  lv_obj_t* lbl_title = lv_label_create(header);
  lv_label_set_text(lbl_title, "SOLAR");
  lv_obj_set_style_text_color(lbl_title, COLOR_WHITE, 0);
  lv_obj_set_style_text_font(lbl_title, &lv_font_montserrat_14, 0);
  lv_obj_set_pos(lbl_title, 8, 4);
  
  lv_obj_t* lbl_subtitle = lv_label_create(header);
  lv_label_set_text(lbl_subtitle, "SYSTEM");
  lv_obj_set_style_text_color(lbl_subtitle, COLOR_CYAN, 0);
  lv_obj_set_style_text_font(lbl_subtitle, &lv_font_montserrat_10, 0);
  lv_obj_set_pos(lbl_subtitle, 8, 18);
  
  // Connection LED (pulsating circle) - V3.1.1: Larger for visibility
  led_connection = lv_obj_create(header);
  lv_obj_set_size(led_connection, 14, 14);  // V3.1.1: Increased from 12
  lv_obj_set_pos(led_connection, 148, 9);
  lv_obj_set_style_radius(led_connection, LV_RADIUS_CIRCLE, 0);
  lv_obj_set_style_bg_color(led_connection, COLOR_GREEN, 0);
  lv_obj_set_style_border_width(led_connection, 0, 0);
  lv_obj_clear_flag(led_connection, LV_OBJ_FLAG_SCROLLABLE);
  
  // --- Battery Card --- V3.1.1: Pure black, no border
  lv_obj_t* card_battery = lv_obj_create(scr_solar);
  lv_obj_set_size(card_battery, 162, 85);
  lv_obj_set_pos(card_battery, 4, 36);
  lv_obj_set_style_bg_color(card_battery, COLOR_BG_BLACK, 0);  // V3.1.1: Pure black
  lv_obj_set_style_border_width(card_battery, 0, 0);  // V3.1.1: No border
  lv_obj_set_style_radius(card_battery, 8, 0);
  lv_obj_set_style_pad_all(card_battery, 0, 0);
  lv_obj_clear_flag(card_battery, LV_OBJ_FLAG_SCROLLABLE);
  
  // Multi-color arc gauge
  arc_battery = lv_arc_create(card_battery);
  lv_obj_set_size(arc_battery, 60, 60);
  lv_obj_set_pos(arc_battery, 5, 8);
  lv_arc_set_rotation(arc_battery, 135);
  lv_arc_set_bg_angles(arc_battery, 0, 270);
  lv_arc_set_range(arc_battery, 0, 100);
  lv_arc_set_value(arc_battery, 0);
  lv_obj_remove_style(arc_battery, NULL, LV_PART_KNOB);
  lv_obj_set_style_arc_width(arc_battery, 8, LV_PART_MAIN);
  lv_obj_set_style_arc_color(arc_battery, COLOR_DIM, LV_PART_MAIN);
  lv_obj_set_style_arc_width(arc_battery, 8, LV_PART_INDICATOR);
  lv_obj_clear_flag(arc_battery, LV_OBJ_FLAG_CLICKABLE);
  
  lbl_soc = lv_label_create(card_battery);
  lv_label_set_text(lbl_soc, "0%");
  lv_obj_set_style_text_color(lbl_soc, COLOR_GREEN, 0);
  lv_obj_set_style_text_font(lbl_soc, &lv_font_montserrat_16, 0);
  lv_obj_set_pos(lbl_soc, 18, 32);
  
  lbl_voltage = lv_label_create(card_battery);
  lv_label_set_text(lbl_voltage, "0.00V");
  lv_obj_set_style_text_color(lbl_voltage, COLOR_WHITE, 0);
  lv_obj_set_style_text_font(lbl_voltage, &lv_font_montserrat_18, 0);
  lv_obj_set_pos(lbl_voltage, 70, 8);
  
  // Chart with grid lines
  chart_data = lv_chart_create(card_battery);
  lv_obj_set_size(chart_data, 90, 40);
  lv_obj_set_pos(chart_data, 68, 38);
  lv_chart_set_type(chart_data, LV_CHART_TYPE_LINE);
  lv_chart_set_point_count(chart_data, 30);
  lv_chart_set_range(chart_data, LV_CHART_AXIS_PRIMARY_Y, 480, 560);
  lv_chart_set_range(chart_data, LV_CHART_AXIS_SECONDARY_Y, 0, 100);
  lv_obj_set_style_bg_color(chart_data, COLOR_BG_BLACK, 0);
  lv_obj_set_style_border_width(chart_data, 0, 0);
  lv_obj_set_style_line_width(chart_data, 2, LV_PART_ITEMS);
  lv_obj_set_style_size(chart_data, 0, LV_PART_INDICATOR);  // Hide point indicators
  lv_chart_set_div_line_count(chart_data, 3, 4);
  lv_obj_set_style_line_color(chart_data, COLOR_GRID, LV_PART_MAIN);
  lv_obj_set_style_line_opa(chart_data, LV_OPA_50, LV_PART_MAIN);
  
  ser_voltage = lv_chart_add_series(chart_data, COLOR_CYAN, LV_CHART_AXIS_PRIMARY_Y);
  ser_load = lv_chart_add_series(chart_data, COLOR_MAGENTA, LV_CHART_AXIS_SECONDARY_Y);
  
  // --- Solar Card --- V3.1.1: Pure black, no border
  lv_obj_t* card_solar = lv_obj_create(scr_solar);
  lv_obj_set_size(card_solar, 162, 72);
  lv_obj_set_pos(card_solar, 4, 125);
  lv_obj_set_style_bg_color(card_solar, COLOR_BG_BLACK, 0);  // V3.1.1: Pure black
  lv_obj_set_style_border_width(card_solar, 0, 0);  // V3.1.1: No border
  lv_obj_set_style_radius(card_solar, 8, 0);
  lv_obj_set_style_pad_all(card_solar, 0, 0);
  lv_obj_clear_flag(card_solar, LV_OBJ_FLAG_SCROLLABLE);
  
  // Animated sun icon
  sun_icon = lv_obj_create(card_solar);
  lv_obj_set_size(sun_icon, 14, 14);
  lv_obj_set_pos(sun_icon, 8, 4);
  lv_obj_set_style_radius(sun_icon, LV_RADIUS_CIRCLE, 0);
  lv_obj_set_style_bg_color(sun_icon, COLOR_SOLAR_GOLD, 0);
  lv_obj_set_style_border_width(sun_icon, 0, 0);
  lv_obj_clear_flag(sun_icon, LV_OBJ_FLAG_SCROLLABLE);
  
  lv_obj_t* lbl_solar_title = lv_label_create(card_solar);
  lv_label_set_text(lbl_solar_title, "SOLAR");
  lv_obj_set_style_text_color(lbl_solar_title, COLOR_LIGHT_GRAY, 0);
  lv_obj_set_style_text_font(lbl_solar_title, &lv_font_montserrat_10, 0);
  lv_obj_set_pos(lbl_solar_title, 26, 4);
  
  lbl_solar_total = lv_label_create(card_solar);
  lv_label_set_text(lbl_solar_total, "0W");
  lv_obj_set_style_text_color(lbl_solar_total, COLOR_SOLAR_GOLD, 0);
  lv_obj_set_style_text_font(lbl_solar_total, &lv_font_montserrat_14, 0);
  lv_obj_set_pos(lbl_solar_total, 100, 2);
  
  // MPPT bars
  createPowerBar(card_solar, "MPPT80", 20, &lbl_mppt_power, &bar_mppt, COLOR_CYAN);
  createPowerBar(card_solar, "South", 35, &lbl_south_power, &bar_south, COLOR_GREEN);
  createPowerBar(card_solar, "West", 50, &lbl_west_power, &bar_west, COLOR_MAGENTA);
  
  // --- Generator Card --- V3.1.1: Pure black, no border
  lv_obj_t* card_gen = lv_obj_create(scr_solar);
  lv_obj_set_size(card_gen, 162, 50);
  lv_obj_set_pos(card_gen, 4, 201);
  lv_obj_set_style_bg_color(card_gen, COLOR_BG_BLACK, 0);  // V3.1.1: Pure black
  lv_obj_set_style_border_width(card_gen, 0, 0);  // V3.1.1: No border
  lv_obj_set_style_radius(card_gen, 8, 0);
  lv_obj_set_style_pad_all(card_gen, 0, 0);
  lv_obj_clear_flag(card_gen, LV_OBJ_FLAG_SCROLLABLE);
  
  lv_obj_t* lbl_gen_title = lv_label_create(card_gen);
  lv_label_set_text(lbl_gen_title, "GENERATORS");
  lv_obj_set_style_text_color(lbl_gen_title, COLOR_LIGHT_GRAY, 0);
  lv_obj_set_style_text_font(lbl_gen_title, &lv_font_montserrat_10, 0);
  lv_obj_set_pos(lbl_gen_title, 8, 4);
  
  // MEP row
  lv_obj_t* lbl_mep = lv_label_create(card_gen);
  lv_label_set_text(lbl_mep, "MEP-803A");
  lv_obj_set_style_text_color(lbl_mep, COLOR_WHITE, 0);
  lv_obj_set_style_text_font(lbl_mep, &lv_font_montserrat_10, 0);
  lv_obj_set_pos(lbl_mep, 8, 18);
  
  lbl_mep_status = lv_label_create(card_gen);
  lv_label_set_text(lbl_mep_status, "OFF");
  lv_obj_set_style_text_font(lbl_mep_status, &lv_font_montserrat_10, 0);
  lv_obj_set_pos(lbl_mep_status, 70, 18);
  
  led_mep = lv_obj_create(card_gen);
  lv_obj_set_size(led_mep, 10, 10);
  lv_obj_set_pos(led_mep, 105, 18);
  lv_obj_set_style_radius(led_mep, LV_RADIUS_CIRCLE, 0);
  lv_obj_set_style_border_width(led_mep, 0, 0);
  lv_obj_clear_flag(led_mep, LV_OBJ_FLAG_SCROLLABLE);
  
  // Kubota row
  lv_obj_t* lbl_kub = lv_label_create(card_gen);
  lv_label_set_text(lbl_kub, "KUBOTA");
  lv_obj_set_style_text_color(lbl_kub, COLOR_WHITE, 0);
  lv_obj_set_style_text_font(lbl_kub, &lv_font_montserrat_10, 0);
  lv_obj_set_pos(lbl_kub, 8, 33);
  
  lbl_kubota_status = lv_label_create(card_gen);
  lv_label_set_text(lbl_kubota_status, "OFF");
  lv_obj_set_style_text_font(lbl_kubota_status, &lv_font_montserrat_10, 0);
  lv_obj_set_pos(lbl_kubota_status, 70, 33);
  
  led_kubota = lv_obj_create(card_gen);
  lv_obj_set_size(led_kubota, 10, 10);
  lv_obj_set_pos(led_kubota, 105, 33);
  lv_obj_set_style_radius(led_kubota, LV_RADIUS_CIRCLE, 0);
  lv_obj_set_style_border_width(led_kubota, 0, 0);
  lv_obj_clear_flag(led_kubota, LV_OBJ_FLAG_SCROLLABLE);
  
  // --- Auto Control Badge --- V3.1.1: Pure black background
  auto_badge = lv_obj_create(scr_solar);
  lv_obj_set_size(auto_badge, 162, 22);
  lv_obj_set_pos(auto_badge, 4, 255);
  lv_obj_set_style_radius(auto_badge, 6, 0);
  lv_obj_set_style_pad_all(auto_badge, 0, 0);
  lv_obj_clear_flag(auto_badge, LV_OBJ_FLAG_SCROLLABLE);
  
  lbl_auto_status = lv_label_create(auto_badge);
  lv_obj_set_style_text_font(lbl_auto_status, &lv_font_montserrat_10, 0);
  lv_obj_center(lbl_auto_status);
  
  // --- Footer --- V3.1.1: Pure black
  lv_obj_t* footer = lv_obj_create(scr_solar);
  lv_obj_set_size(footer, 170, 36);
  lv_obj_set_pos(footer, 0, 284);
  lv_obj_set_style_bg_color(footer, COLOR_BG_BLACK, 0);
  lv_obj_set_style_border_width(footer, 0, 0);
  lv_obj_set_style_pad_all(footer, 0, 0);
  lv_obj_clear_flag(footer, LV_OBJ_FLAG_SCROLLABLE);
  
  lv_obj_t* lbl_load_title = lv_label_create(footer);
  lv_label_set_text(lbl_load_title, "LOAD");
  lv_obj_set_style_text_color(lbl_load_title, COLOR_LIGHT_GRAY, 0);
  lv_obj_set_style_text_font(lbl_load_title, &lv_font_montserrat_10, 0);
  lv_obj_set_pos(lbl_load_title, 8, 8);
  
  lbl_load = lv_label_create(footer);
  lv_label_set_text(lbl_load, "0W");
  lv_obj_set_style_text_color(lbl_load, COLOR_WHITE, 0);
  lv_obj_set_style_text_font(lbl_load, &lv_font_montserrat_16, 0);
  lv_obj_set_pos(lbl_load, 50, 5);
}

void createPowerBar(lv_obj_t* parent, const char* name, int y, lv_obj_t** lbl, lv_obj_t** bar, lv_color_t color) {
  lv_obj_t* label = lv_label_create(parent);
  lv_label_set_text(label, name);
  lv_obj_set_style_text_color(label, COLOR_LIGHT_GRAY, 0);
  lv_obj_set_style_text_font(label, &lv_font_montserrat_10, 0);
  lv_obj_set_pos(label, 8, y);
  
  *lbl = lv_label_create(parent);
  lv_label_set_text(*lbl, "0");
  lv_obj_set_style_text_color(*lbl, COLOR_WHITE, 0);
  lv_obj_set_style_text_font(*lbl, &lv_font_montserrat_10, 0);
  lv_obj_set_pos(*lbl, 55, y);
  
  *bar = lv_bar_create(parent);
  lv_obj_set_size(*bar, 60, 8);
  lv_obj_set_pos(*bar, 95, y + 2);
  lv_bar_set_range(*bar, 0, 2500);
  lv_obj_set_style_bg_color(*bar, COLOR_DIM, LV_PART_MAIN);  // V3.1.1: Dark background for bars
  lv_obj_set_style_bg_color(*bar, color, LV_PART_INDICATOR);
  lv_obj_set_style_radius(*bar, 2, 0);
}

// ============================================
// GENERATOR SCREEN (V3.1.1: Fixed alignment)
// ============================================

void createGeneratorScreen() {
  scr_generator = lv_obj_create(NULL);
  lv_obj_set_style_bg_color(scr_generator, COLOR_BG_BLACK, 0);
  
  // Black header (V3.1.2)
  lv_obj_t* header = lv_obj_create(scr_generator);
  lv_obj_set_size(header, 170, 40);
  lv_obj_set_pos(header, 0, 0);
  lv_obj_set_style_bg_color(header, COLOR_BG_BLACK, 0);
  lv_obj_set_style_border_width(header, 0, 0);
  lv_obj_set_style_radius(header, 0, 0);
  lv_obj_clear_flag(header, LV_OBJ_FLAG_SCROLLABLE);
  
  lv_obj_t* lbl_title = lv_label_create(header);
  lv_label_set_text(lbl_title, "GENERATOR");
  lv_obj_set_style_text_color(lbl_title, COLOR_GEN_ORANGE, 0);  // Orange text on black
  lv_obj_set_style_text_font(lbl_title, &lv_font_montserrat_16, 0);
  lv_obj_set_pos(lbl_title, 10, 10);
  
  lbl_gen_which = lv_label_create(header);
  lv_obj_set_style_text_color(lbl_gen_which, COLOR_WHITE, 0);
  lv_obj_set_style_text_font(lbl_gen_which, &lv_font_montserrat_10, 0);
  lv_obj_set_pos(lbl_gen_which, 130, 15);
  
  // Large arc gauge - centered
  arc_gen_battery = lv_arc_create(scr_generator);
  lv_obj_set_size(arc_gen_battery, 130, 130);  // V3.1.1: Slightly larger
  lv_obj_set_pos(arc_gen_battery, 20, 50);     // V3.1.1: Centered better
  lv_arc_set_rotation(arc_gen_battery, 135);
  lv_arc_set_bg_angles(arc_gen_battery, 0, 270);
  lv_arc_set_range(arc_gen_battery, 0, 100);
  lv_obj_remove_style(arc_gen_battery, NULL, LV_PART_KNOB);
  lv_obj_set_style_arc_width(arc_gen_battery, 12, LV_PART_MAIN);
  lv_obj_set_style_arc_color(arc_gen_battery, COLOR_DIM, LV_PART_MAIN);
  lv_obj_set_style_arc_width(arc_gen_battery, 12, LV_PART_INDICATOR);
  lv_obj_clear_flag(arc_gen_battery, LV_OBJ_FLAG_CLICKABLE);
  
  lbl_gen_soc = lv_label_create(scr_generator);
  lv_obj_set_style_text_font(lbl_gen_soc, &lv_font_montserrat_28, 0);
  lv_obj_set_pos(lbl_gen_soc, 55, 100);  // V3.1.1: Adjusted for larger arc
  
  // Voltage card - V3.1.1: Full width, better layout
  lv_obj_t* card_v = lv_obj_create(scr_generator);
  lv_obj_set_size(card_v, 160, 45);      // V3.1.1: Wider
  lv_obj_set_pos(card_v, 5, 190);        // V3.1.1: Adjusted position
  lv_obj_set_style_bg_color(card_v, COLOR_BG_BLACK, 0);  // V3.1.1: Pure black
  lv_obj_set_style_border_color(card_v, COLOR_DIM, 0);
  lv_obj_set_style_border_width(card_v, 1, 0);
  lv_obj_set_style_radius(card_v, 8, 0);
  lv_obj_clear_flag(card_v, LV_OBJ_FLAG_SCROLLABLE);
  
  lv_obj_t* lbl_v = lv_label_create(card_v);
  lv_label_set_text(lbl_v, "VOLTAGE");
  lv_obj_set_style_text_color(lbl_v, COLOR_CYAN, 0);  // V3.1.1: Cyan label
  lv_obj_set_style_text_font(lbl_v, &lv_font_montserrat_10, 0);
  lv_obj_set_pos(lbl_v, 10, 15);  // V3.1.2: Centered vertically in card
  
  lbl_gen_voltage = lv_label_create(card_v);
  lv_obj_set_style_text_color(lbl_gen_voltage, COLOR_WHITE, 0);
  lv_obj_set_style_text_font(lbl_gen_voltage, &lv_font_montserrat_18, 0);
  lv_obj_set_pos(lbl_gen_voltage, 75, 6);  // V3.1.2: Moved up for vertical center
  
  // Charging card - V3.1.1: Full width, better layout
  lv_obj_t* card_p = lv_obj_create(scr_generator);
  lv_obj_set_size(card_p, 160, 45);      // V3.1.1: Wider
  lv_obj_set_pos(card_p, 5, 240);        // V3.1.1: Adjusted position
  lv_obj_set_style_bg_color(card_p, COLOR_BG_BLACK, 0);  // V3.1.1: Pure black
  lv_obj_set_style_border_color(card_p, COLOR_DIM, 0);
  lv_obj_set_style_border_width(card_p, 1, 0);
  lv_obj_set_style_radius(card_p, 8, 0);
  lv_obj_clear_flag(card_p, LV_OBJ_FLAG_SCROLLABLE);
  
  lv_obj_t* lbl_p = lv_label_create(card_p);
  lv_label_set_text(lbl_p, "CHARGING");
  lv_obj_set_style_text_color(lbl_p, COLOR_GEN_ORANGE, 0);  // V3.1.1: Orange label
  lv_obj_set_style_text_font(lbl_p, &lv_font_montserrat_10, 0);
  lv_obj_set_pos(lbl_p, 10, 15);  // V3.1.2: Centered vertically in card
  
  lbl_charging_power = lv_label_create(card_p);
  lv_obj_set_style_text_color(lbl_charging_power, COLOR_GREEN, 0);
  lv_obj_set_style_text_font(lbl_charging_power, &lv_font_montserrat_18, 0);
  lv_obj_set_pos(lbl_charging_power, 75, 6);  // V3.1.2: Moved up for vertical center
  
  // Footer hint
  lv_obj_t* lbl_hint = lv_label_create(scr_generator);
  lv_label_set_text(lbl_hint, "BOOT btn: toggle view");
  lv_obj_set_style_text_color(lbl_hint, COLOR_DIM, 0);
  lv_obj_set_style_text_font(lbl_hint, &lv_font_montserrat_10, 0);
  lv_obj_set_pos(lbl_hint, 25, 295);  // V3.1.1: Adjusted position
}

// ============================================
// UPDATE FUNCTIONS
// ============================================

void updateSolarScreen() {
  // Arc gauge - multi-color based on SOC
  lv_arc_set_value(arc_battery, solarData.batterySOC);
  lv_color_t arcColor = getBatteryColor(solarData.batterySOC);
  lv_obj_set_style_arc_color(arc_battery, arcColor, LV_PART_INDICATOR);
  
  static char buf[16];
  snprintf(buf, sizeof(buf), "%lu%%", solarData.batterySOC);
  lv_label_set_text(lbl_soc, buf);
  lv_obj_set_style_text_color(lbl_soc, arcColor, 0);
  
  snprintf(buf, sizeof(buf), "%.2fV", solarData.batteryVoltage);
  lv_label_set_text(lbl_voltage, buf);
  
  // Update chart
  lv_chart_set_next_value(chart_data, ser_voltage, (int16_t)(solarData.batteryVoltage * 10));
  int32_t load = solarData.acPower1 + solarData.acPower2;
  lv_chart_set_next_value(chart_data, ser_load, (int16_t)(load / 100));
  
  // Solar
  uint32_t totalSolar = solarData.mppt80Power + solarData.southPower + solarData.westPower;
  snprintf(buf, sizeof(buf), "%luW", totalSolar);
  lv_label_set_text(lbl_solar_total, buf);
  lv_obj_set_style_text_color(lbl_solar_total, totalSolar > 0 ? COLOR_SOLAR_GOLD : COLOR_DIM, 0);
  
  snprintf(buf, sizeof(buf), "%lu", solarData.mppt80Power);
  lv_label_set_text(lbl_mppt_power, buf);
  lv_bar_set_value(bar_mppt, solarData.mppt80Power, LV_ANIM_ON);
  
  snprintf(buf, sizeof(buf), "%lu", solarData.southPower);
  lv_label_set_text(lbl_south_power, buf);
  lv_bar_set_value(bar_south, solarData.southPower, LV_ANIM_ON);
  
  snprintf(buf, sizeof(buf), "%lu", solarData.westPower);
  lv_label_set_text(lbl_west_power, buf);
  lv_bar_set_value(bar_west, solarData.westPower, LV_ANIM_ON);
  
  // Generators
  lv_label_set_text(lbl_mep_status, solarData.mep803aMode == 1 ? "RUN" : (solarData.mep803aMode == 2 ? "AUTO" : "OFF"));
  lv_obj_set_style_text_color(lbl_mep_status, solarData.mep803aMode == 1 ? COLOR_GREEN : (solarData.mep803aMode == 2 ? COLOR_YELLOW : COLOR_RED_DIM), 0);
  
  lv_label_set_text(lbl_kubota_status, solarData.kubotaMode == 1 ? "RUN" : (solarData.kubotaMode == 2 ? "AUTO" : "OFF"));
  lv_obj_set_style_text_color(lbl_kubota_status, solarData.kubotaMode == 1 ? COLOR_GREEN : (solarData.kubotaMode == 2 ? COLOR_YELLOW : COLOR_RED_DIM), 0);
  
  // Auto badge - green/red
  if (solarData.autoGenEnabled) {
    lv_obj_set_style_bg_color(auto_badge, COLOR_GREEN_DIM, 0);
    lv_obj_set_style_border_color(auto_badge, COLOR_GREEN, 0);
    lv_obj_set_style_border_width(auto_badge, 1, 0);
    lv_label_set_text(lbl_auto_status, LV_SYMBOL_OK " AUTO CONTROL ON");
    lv_obj_set_style_text_color(lbl_auto_status, COLOR_GREEN, 0);
  } else {
    lv_obj_set_style_bg_color(auto_badge, COLOR_RED_DIM, 0);
    lv_obj_set_style_border_color(auto_badge, COLOR_RED, 0);
    lv_obj_set_style_border_width(auto_badge, 1, 0);
    lv_label_set_text(lbl_auto_status, LV_SYMBOL_CLOSE " AUTO CONTROL OFF");
    lv_obj_set_style_text_color(lbl_auto_status, COLOR_RED, 0);
  }
  
  // Load
  snprintf(buf, sizeof(buf), "%ldW", load);
  lv_label_set_text(lbl_load, buf);
}

void updateGeneratorScreen() {
  lv_arc_set_value(arc_gen_battery, solarData.batterySOC);
  lv_color_t arcColor = getBatteryColor(solarData.batterySOC);
  lv_obj_set_style_arc_color(arc_gen_battery, arcColor, LV_PART_INDICATOR);
  
  static char buf[16];
  snprintf(buf, sizeof(buf), "%lu%%", solarData.batterySOC);
  lv_label_set_text(lbl_gen_soc, buf);
  lv_obj_set_style_text_color(lbl_gen_soc, arcColor, 0);
  
  snprintf(buf, sizeof(buf), "%.2fV", solarData.batteryVoltage);
  lv_label_set_text(lbl_gen_voltage, buf);
  
  if (solarData.mep803aMode == 1 && solarData.kubotaMode == 1) {
    lv_label_set_text(lbl_gen_which, "BOTH");
  } else if (solarData.mep803aMode == 1) {
    lv_label_set_text(lbl_gen_which, "MEP");
  } else if (solarData.kubotaMode == 1) {
    lv_label_set_text(lbl_gen_which, "KUB");
  } else {
    lv_label_set_text(lbl_gen_which, "---");
  }
  
  uint32_t chargingW = 0;
  if (solarData.mep803aMode == 1) chargingW += solarData.chargePower1 + solarData.chargePower2;
  if (solarData.kubotaMode == 1) chargingW += solarData.chargePower3;
  
  snprintf(buf, sizeof(buf), "%.1f kW", chargingW / 1000.0);
  lv_label_set_text(lbl_charging_power, buf);
}
