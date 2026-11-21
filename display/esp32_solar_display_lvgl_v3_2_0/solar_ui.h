// solar_ui.h - the two screens, in the solar dashboard's look. LVGL 8.x.
//
// Colours are the dashboard's own (:root in pi5/app.py), written as true RGB.
// The house behind everything is the dashboard's 3D model, rendered once
// (house_bg.h); it does not move. Nothing here animates.
//
// Only Montserrat 10, 14, 16, 18 and 28 are used: the sizes the V3.1 sketch
// already needed, so no lv_conf.h change is required.
#pragma once
#include <stdio.h>
#include <string.h>
#include <lvgl.h>
#include "solar_data.h"
#include "house_bg.h"

// ---- the dashboard's palette -------------------------------------------------
#define UI_TXT    lv_color_hex(0xE8EEF5)
#define UI_DIM    lv_color_hex(0xA9B6C6)   // --dim, lifted a little for a 1.9" panel
#define UI_SOLAR  lv_color_hex(0xFFB020)
#define UI_BATT   lv_color_hex(0x3DDC97)
#define UI_AC     lv_color_hex(0x4CC9F0)
#define UI_GEN    lv_color_hex(0xC084FC)
#define UI_BAD    lv_color_hex(0xFF5D5D)
#define UI_WARN   lv_color_hex(0xFFB020)
#define UI_GLASS  lv_color_hex(0x090D13)   // the HUD panels' rgba(9,13,19,.62)
#define UI_GLASS_OPA 200

// Nameplate of the array: 52 panels x 225 W, as the dashboard's SITE table has it.
#define UI_PV_MAX_W 11700

enum UiScreen { UI_SCREEN_SOLAR, UI_SCREEN_GENERATOR };
enum UiTone { UI_TONE_OFF, UI_TONE_OK, UI_TONE_RUN, UI_TONE_WARN, UI_TONE_ERR };

struct UiChip { lv_obj_t* box; lv_obj_t* dot; lv_obj_t* label; };

static lv_img_dsc_t ui_house;
static lv_obj_t* ui_scr_solar = NULL;
static lv_obj_t* ui_scr_gen = NULL;

// solar screen
static lv_obj_t* ui_live_dot = NULL;
static UiChip ui_chip_mep, ui_chip_kub;
static lv_obj_t *ui_pv_val, *ui_pv_unit, *ui_pv_sub;
static lv_obj_t *ui_load_val, *ui_load_sub;
static lv_obj_t *ui_arc, *ui_batt_k, *ui_batt_val, *ui_batt_volts, *ui_batt_sub;

// generator screen
static lv_obj_t* ui_g_live_dot = NULL;
static lv_obj_t *ui_g_which, *ui_g_arc, *ui_g_pct, *ui_g_pct_k;
static lv_obj_t *ui_g_volts, *ui_g_charge, *ui_g_mep, *ui_g_kub;

// ---- small builders ------------------------------------------------------------
static lv_color_t ui_tone_color(UiTone t) {
  switch (t) {
    case UI_TONE_OK:   return UI_BATT;
    case UI_TONE_RUN:  return UI_GEN;
    case UI_TONE_WARN: return UI_WARN;
    case UI_TONE_ERR:  return UI_BAD;
    default:           return UI_DIM;
  }
}

static lv_obj_t* ui_plain(lv_obj_t* parent, int x, int y, int w, int h) {
  lv_obj_t* o = lv_obj_create(parent);
  lv_obj_remove_style_all(o);
  lv_obj_set_pos(o, x, y);
  lv_obj_set_size(o, w, h);
  lv_obj_clear_flag(o, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
  return o;
}

// The dashboard's HUD panel: dark glass, hairline border, rounded.
static lv_obj_t* ui_glass(lv_obj_t* parent, int x, int y, int w, int h, int radius) {
  lv_obj_t* o = ui_plain(parent, x, y, w, h);
  lv_obj_set_style_bg_color(o, UI_GLASS, 0);
  lv_obj_set_style_bg_opa(o, UI_GLASS_OPA, 0);
  lv_obj_set_style_radius(o, radius, 0);
  lv_obj_set_style_border_width(o, 1, 0);
  lv_obj_set_style_border_color(o, lv_color_white(), 0);
  lv_obj_set_style_border_opa(o, 36, 0);
  return o;
}

static lv_obj_t* ui_label(lv_obj_t* parent, int x, int y, const lv_font_t* font,
                          lv_color_t color, const char* text) {
  lv_obj_t* l = lv_label_create(parent);
  lv_obj_set_style_text_font(l, font, 0);
  lv_obj_set_style_text_color(l, color, 0);
  lv_label_set_text(l, text);
  lv_obj_set_pos(l, x, y);
  return l;
}

// A label that ends at the parent's right edge, `inset` pixels in.
static lv_obj_t* ui_label_right(lv_obj_t* parent, int inset, int y, int w,
                                const lv_font_t* font, lv_color_t color, const char* text) {
  lv_obj_t* l = ui_label(parent, 0, y, font, color, text);
  lv_obj_set_width(l, w);
  lv_obj_set_style_text_align(l, LV_TEXT_ALIGN_RIGHT, 0);
  lv_obj_align(l, LV_ALIGN_TOP_RIGHT, -inset, y);
  return l;
}

static lv_obj_t* ui_dot(lv_obj_t* parent, int x, int y, int size, lv_color_t color) {
  lv_obj_t* d = ui_plain(parent, x, y, size, size);
  lv_obj_set_style_radius(d, LV_RADIUS_CIRCLE, 0);
  lv_obj_set_style_bg_color(d, color, 0);
  lv_obj_set_style_bg_opa(d, LV_OPA_COVER, 0);
  return d;
}

// The dashboard's status chip: a pill with a dot and a word.
static UiChip ui_chip(lv_obj_t* parent, int x, int y) {
  UiChip c;
  c.box = ui_glass(parent, x, y, LV_SIZE_CONTENT, 18, 9);
  lv_obj_set_style_pad_right(c.box, 8, 0);
  c.dot = ui_dot(c.box, 6, 6, 6, UI_DIM);
  c.label = ui_label(c.box, 16, 3, &lv_font_montserrat_10, UI_DIM, "--");
  return c;
}

static void ui_chip_set(UiChip& c, UiTone tone, const char* text) {
  lv_color_t col = ui_tone_color(tone);
  lv_label_set_text(c.label, text);
  lv_obj_set_style_text_color(c.label, col, 0);
  lv_obj_set_style_bg_color(c.dot, col, 0);
  lv_obj_set_style_border_color(c.box, tone == UI_TONE_OFF ? lv_color_white() : col, 0);
  lv_obj_set_style_border_opa(c.box, tone == UI_TONE_OFF ? 36 : 130, 0);
}

static lv_obj_t* ui_ring(lv_obj_t* parent, int x, int y, int size, int width) {
  lv_obj_t* a = lv_arc_create(parent);
  lv_obj_set_pos(a, x, y);
  lv_obj_set_size(a, size, size);
  lv_arc_set_rotation(a, 270);            // starts at 12 o'clock, like the dashboard's ring
  lv_arc_set_bg_angles(a, 0, 360);
  lv_arc_set_range(a, 0, 100);
  lv_arc_set_value(a, 0);
  lv_obj_remove_style(a, NULL, LV_PART_KNOB);
  lv_obj_clear_flag(a, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_set_style_arc_width(a, width, LV_PART_MAIN);
  lv_obj_set_style_arc_color(a, lv_color_white(), LV_PART_MAIN);
  lv_obj_set_style_arc_opa(a, 40, LV_PART_MAIN);
  lv_obj_set_style_arc_width(a, width, LV_PART_INDICATOR);
  lv_obj_set_style_arc_color(a, UI_BATT, LV_PART_INDICATOR);
  lv_obj_set_style_arc_rounded(a, true, LV_PART_INDICATOR);
  return a;
}

static lv_obj_t* ui_screen_with_house(uint8_t scrim_opa) {
  lv_obj_t* scr = lv_obj_create(NULL);
  lv_obj_remove_style_all(scr);
  lv_obj_set_style_bg_color(scr, lv_color_hex(0x0B0F14), 0);
  lv_obj_set_style_bg_opa(scr, LV_OPA_COVER, 0);
  lv_obj_clear_flag(scr, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_t* img = lv_img_create(scr);
  lv_img_set_src(img, &ui_house);
  lv_obj_set_pos(img, 0, 0);
  if (scrim_opa) {
    lv_obj_t* s = ui_plain(scr, 0, 0, 170, 320);
    lv_obj_set_style_bg_color(s, lv_color_hex(0x0B0F14), 0);
    lv_obj_set_style_bg_opa(s, scrim_opa, 0);
  }
  return scr;
}

// "Mercalde Solar" with the sun mark, and the live dot beside it.
static lv_obj_t* ui_header(lv_obj_t* scr) {
  lv_obj_t* brand = ui_glass(scr, 6, 6, LV_SIZE_CONTENT, 20, 10);
  lv_obj_set_style_pad_right(brand, 9, 0);
  ui_dot(brand, 6, 5, 9, UI_SOLAR);
  ui_label(brand, 19, 4, &lv_font_montserrat_10, UI_TXT, "Mercalde Solar");
  lv_obj_t* live = ui_glass(scr, 144, 6, 20, 20, 10);
  return ui_dot(live, 6, 6, 7, UI_BATT);
}

// ---- number formatting -----------------------------------------------------------
// 7020 -> "7,020". snprintf has no thousands flag on the ESP32's newlib.
static void ui_thousands(long v, char* out, size_t n) {
  char digits[24];
  bool neg = v < 0;
  unsigned long a = neg ? (unsigned long)(-v) : (unsigned long)v;
  snprintf(digits, sizeof(digits), "%lu", a);
  size_t len = strlen(digits), o = 0;
  if (neg && o + 1 < n) out[o++] = '-';
  for (size_t i = 0; i < len && o + 1 < n; i++) {
    if (i && (len - i) % 3 == 0 && o + 2 < n) out[o++] = ',';
    out[o++] = digits[i];
  }
  out[o] = 0;
}

// What the dashboard's HUD chip says for one generator.
static UiTone ui_gen_state(const char* tag, uint16_t mode, uint16_t action, uint16_t rate,
                           bool fault, bool agsOnline, char* out, size_t n) {
  if (!agsOnline) { snprintf(out, n, "%s AGS offline", tag); return UI_TONE_ERR; }
  if (fault)      { snprintf(out, n, "%s AGS FAULT", tag);   return UI_TONE_ERR; }
  if (genIsRunning(mode, action)) { snprintf(out, n, "%s running %u%%", tag, (unsigned)rate); return UI_TONE_RUN; }
  if (genIsStarting(action))      { snprintf(out, n, "%s starting", tag); return UI_TONE_RUN; }
  if (genIsStopping(action))      { snprintf(out, n, "%s stopping", tag); return UI_TONE_WARN; }
  if (mode == 2) { snprintf(out, n, "%s auto", tag); return UI_TONE_OK; }
  if (mode == 0) { snprintf(out, n, "%s off", tag);  return UI_TONE_OFF; }
  snprintf(out, n, "%s idle", tag);
  return UI_TONE_OFF;
}

// ---- building the screens --------------------------------------------------------
static void ui_build_solar() {
  ui_scr_solar = ui_screen_with_house(0);
  ui_live_dot = ui_header(ui_scr_solar);

  ui_chip_mep = ui_chip(ui_scr_solar, 6, 31);
  ui_chip_kub = ui_chip(ui_scr_solar, 6, 53);

  // The HUD: solar and load on top, the battery ring beneath.
  lv_obj_t* hud = ui_glass(ui_scr_solar, 6, 198, 158, 116, 12);

  ui_label(hud, 10, 7, &lv_font_montserrat_10, UI_DIM, "SOLAR");
  ui_pv_val = ui_label(hud, 10, 19, &lv_font_montserrat_18, UI_SOLAR, "0");
  ui_pv_unit = ui_label(hud, 30, 27, &lv_font_montserrat_10, UI_DIM, "W");
  ui_pv_sub = ui_label(hud, 10, 42, &lv_font_montserrat_10, UI_DIM, "0% of 11.7 kW");

  ui_label_right(hud, 10, 7, 40, &lv_font_montserrat_10, UI_DIM, "LOAD");
  ui_label_right(hud, 10, 27, 10, &lv_font_montserrat_10, UI_DIM, "W");
  ui_load_val = ui_label_right(hud, 21, 19, 70, &lv_font_montserrat_18, UI_AC, "0");
  ui_load_sub = ui_label_right(hud, 10, 42, 60, &lv_font_montserrat_10, UI_DIM, "auto --");

  ui_arc = ui_ring(hud, 9, 62, 46, 5);
  ui_batt_k = ui_label(hud, 63, 61, &lv_font_montserrat_10, UI_DIM, "BATTERY");
  ui_batt_val = ui_label(hud, 63, 73, &lv_font_montserrat_18, UI_BATT, "--");
  ui_batt_volts = ui_label_right(hud, 10, 76, 60, &lv_font_montserrat_14, UI_TXT, "-- V");
  ui_batt_sub = ui_label(hud, 63, 96, &lv_font_montserrat_10, UI_DIM, "--");
}

static void ui_build_generator() {
  ui_scr_gen = ui_screen_with_house(150);
  ui_g_live_dot = ui_header(ui_scr_gen);

  lv_obj_t* tag = ui_glass(ui_scr_gen, 6, 31, 158, 20, 10);
  lv_obj_set_style_border_color(tag, UI_GEN, 0);
  lv_obj_set_style_border_opa(tag, 130, 0);
  ui_dot(tag, 7, 7, 6, UI_GEN);
  ui_label(tag, 18, 4, &lv_font_montserrat_10, UI_GEN, "GENERATOR");
  ui_g_which = ui_label_right(tag, 9, 4, 70, &lv_font_montserrat_10, UI_TXT, "---");

  ui_g_arc = ui_ring(ui_scr_gen, 25, 58, 120, 10);
  ui_g_pct = ui_label(ui_scr_gen, 0, 0, &lv_font_montserrat_28, UI_BATT, "--");
  lv_obj_align_to(ui_g_pct, ui_g_arc, LV_ALIGN_CENTER, 0, -5);
  ui_g_pct_k = ui_label(ui_scr_gen, 0, 0, &lv_font_montserrat_10, UI_DIM, "battery");
  lv_obj_align_to(ui_g_pct_k, ui_g_arc, LV_ALIGN_CENTER, 0, 20);

  lv_obj_t* hud = ui_glass(ui_scr_gen, 6, 188, 158, 126, 12);
  ui_label(hud, 10, 13, &lv_font_montserrat_10, UI_AC, "VOLTAGE");
  ui_g_volts = ui_label_right(hud, 10, 8, 90, &lv_font_montserrat_18, UI_TXT, "-- V");
  ui_label(hud, 10, 41, &lv_font_montserrat_10, UI_GEN, "CHARGING");
  ui_g_charge = ui_label_right(hud, 10, 36, 90, &lv_font_montserrat_18, UI_BATT, "0.0 kW");
  lv_obj_t* rule = ui_plain(hud, 10, 66, 138, 1);
  lv_obj_set_style_bg_color(rule, lv_color_white(), 0);
  lv_obj_set_style_bg_opa(rule, 30, 0);
  ui_g_mep = ui_label(hud, 10, 75, &lv_font_montserrat_10, UI_DIM, "MEP --");
  ui_g_kub = ui_label(hud, 10, 91, &lv_font_montserrat_10, UI_DIM, "KUB --");
  ui_label(hud, 10, 107, &lv_font_montserrat_10, lv_color_hex(0x6F7E91), "BOOT button: toggle view");
}

static void ui_init() {
  ui_house.header.cf = LV_IMG_CF_TRUE_COLOR;
  ui_house.header.always_zero = 0;
  ui_house.header.reserved = 0;
  ui_house.header.w = 170;
  ui_house.header.h = 320;
  ui_house.data_size = sizeof(house_bg_map);
  ui_house.data = house_bg_map;
  ui_build_solar();
  ui_build_generator();
  lv_scr_load(ui_scr_solar);
}

static void ui_show(UiScreen s) {
  lv_scr_load(s == UI_SCREEN_GENERATOR ? ui_scr_gen : ui_scr_solar);
}

// ---- putting the numbers on ------------------------------------------------------
// `linkUp` is WiFi plus a good last fetch: the dot is green when both hold.
static void ui_update(const SolarData& d, bool linkUp) {
  char buf[40], num[16];
  lv_color_t link = linkUp ? UI_BATT : UI_BAD;
  lv_obj_set_style_bg_color(ui_live_dot, link, 0);
  lv_obj_set_style_bg_color(ui_g_live_dot, link, 0);

  // generators
  char mepTxt[32], kubTxt[32];
  UiTone mepTone = ui_gen_state("MEP", d.mep803aMode, d.mepAction, d.mepRate,
                                d.mepFault, d.mepAgsOnline, mepTxt, sizeof(mepTxt));
  UiTone kubTone = ui_gen_state("KUB", d.kubotaMode, d.kubotaAction, d.kubotaRate,
                                d.kubotaFault, d.kubotaAgsOnline, kubTxt, sizeof(kubTxt));
  ui_chip_set(ui_chip_mep, mepTone, mepTxt);
  ui_chip_set(ui_chip_kub, kubTone, kubTxt);
  lv_label_set_text(ui_g_mep, mepTxt);
  lv_obj_set_style_text_color(ui_g_mep, ui_tone_color(mepTone), 0);
  lv_label_set_text(ui_g_kub, kubTxt);
  lv_obj_set_style_text_color(ui_g_kub, ui_tone_color(kubTone), 0);

  // solar
  uint32_t pv = d.mppt80Power + d.southPower + d.westPower;
  ui_thousands((long)pv, num, sizeof(num));
  lv_label_set_text(ui_pv_val, num);
  lv_obj_set_style_text_color(ui_pv_val, pv > 0 ? UI_SOLAR : UI_DIM, 0);
  lv_obj_update_layout(ui_pv_val);
  lv_obj_align_to(ui_pv_unit, ui_pv_val, LV_ALIGN_OUT_RIGHT_BOTTOM, 2, -3);
  snprintf(buf, sizeof(buf), "%u%% of %.1f kW", (unsigned)((pv * 100UL + UI_PV_MAX_W / 2) / UI_PV_MAX_W),
           UI_PV_MAX_W / 1000.0);
  lv_label_set_text(ui_pv_sub, buf);

  // load
  ui_thousands((long)d.acPower1 + (long)d.acPower2, num, sizeof(num));
  lv_label_set_text(ui_load_val, num);
  lv_label_set_text(ui_load_sub, d.autoGenEnabled ? "auto on" : "auto OFF");
  lv_obj_set_style_text_color(ui_load_sub, d.autoGenEnabled ? UI_BATT : UI_BAD, 0);

  // battery: the agent's usable % when there is one, the monitor's SOC otherwise
  bool pctOk = d.usableValid || d.socOk;
  int pct = (int)((d.usableValid ? d.usablePct : (float)d.batterySOC) + 0.5f);
  if (pct < 0) pct = 0;
  if (pct > 100) pct = 100;
  // Always the battery green, as on the dashboard: with 0% set at the 52.0 V
  // floor a low figure is an ordinary evening, not an alarm.
  lv_color_t pctCol = pctOk ? UI_BATT : UI_DIM;
  if (pctOk) snprintf(buf, sizeof(buf), "%d%%", pct); else snprintf(buf, sizeof(buf), "--");
  lv_label_set_text(ui_batt_val, buf);
  lv_label_set_text(ui_g_pct, buf);
  lv_obj_set_style_text_color(ui_batt_val, pctCol, 0);
  lv_obj_set_style_text_color(ui_g_pct, pctCol, 0);
  lv_obj_align_to(ui_g_pct, ui_g_arc, LV_ALIGN_CENTER, 0, -5);
  lv_arc_set_value(ui_arc, pctOk ? pct : 0);
  lv_arc_set_value(ui_g_arc, pctOk ? pct : 0);
  lv_obj_set_style_arc_color(ui_arc, pctCol, LV_PART_INDICATOR);
  lv_obj_set_style_arc_color(ui_g_arc, pctCol, LV_PART_INDICATOR);
  lv_label_set_text(ui_batt_k, d.usableValid ? "BATTERY usable" : "BATT monitor");
  lv_label_set_text(ui_g_pct_k, d.usableValid ? "usable" : "monitor");
  lv_obj_align_to(ui_g_pct_k, ui_g_arc, LV_ALIGN_CENTER, 0, 20);

  if (d.voltageOk) snprintf(buf, sizeof(buf), "%.1f V", d.batteryVoltage);
  else snprintf(buf, sizeof(buf), "-- V");
  lv_label_set_text(ui_batt_volts, buf);
  if (d.voltageOk) snprintf(buf, sizeof(buf), "%.2f V", d.batteryVoltage);
  lv_label_set_text(ui_g_volts, buf);

  if (!d.battPowerValid) {
    lv_label_set_text(ui_batt_sub, "--");
    lv_obj_set_style_text_color(ui_batt_sub, UI_DIM, 0);
  } else if (d.battPower > -15 && d.battPower < 15) {
    lv_label_set_text(ui_batt_sub, "idle");
    lv_obj_set_style_text_color(ui_batt_sub, UI_DIM, 0);
  } else {
    bool in = d.battPower > 0;
    ui_thousands(in ? d.battPower : -d.battPower, num, sizeof(num));
    snprintf(buf, sizeof(buf), "%s%s W %s", in ? "+" : "-", num, in ? "in" : "out");
    lv_label_set_text(ui_batt_sub, buf);
    lv_obj_set_style_text_color(ui_batt_sub, in ? UI_BATT : UI_WARN, 0);
  }

  // generator screen: who is running and what the chargers are taking
  bool mepRun = genIsRunning(d.mep803aMode, d.mepAction);
  bool kubRun = genIsRunning(d.kubotaMode, d.kubotaAction);
  lv_label_set_text(ui_g_which, mepRun && kubRun ? "BOTH" : (mepRun ? "MEP-803A" : (kubRun ? "KUBOTA" : "---")));
  uint32_t chargingW = 0;
  if (mepRun) chargingW += d.chargePower1 + d.chargePower2;   // XW Pro master + slave
  if (kubRun) chargingW += d.chargePower3;                     // XW+ 5548
  snprintf(buf, sizeof(buf), "%.1f kW", chargingW / 1000.0);
  lv_label_set_text(ui_g_charge, buf);
}
