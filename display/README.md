# Small display (ESP32, 1.9" ST7789, 170x320)

Ideaspark ESP32 board on the WiFi lab network at 192.168.6.73. It polls the
Pi5 dashboard's `/data` every 5 s and `/history/api/usable` once a minute.

| Folder | What it is |
|---|---|
| `esp32_solar_display_lvgl_v3_2_0/` | Current. The dashboard's look over a still render of its 3D house. |
| `esp32_solar_display_lvgl_v3_1_3/` | Previous, kept for reference. |

`preview_v3_2_0.png` shows the solar screen by day, by night with auto
control off, and the generator screen, rendered from this code with LVGL on
a PC.

## Building

Arduino IDE, ESP32 core 3.x, LVGL 8.3.11 (not 9), TFT_eSPI (with the board's
User_Setup), ArduinoJson 6 or 7. Fonts: Montserrat 10, 14, 16, 18 and 28.

Board **ESP32 Dev Module**, Partition Scheme **Huge APP (3MB No OTA/1MB
SPIFFS)**: the house picture puts the sketch over the default 1.3 MB.
`lv_conf.h` must have `LV_USE_IMG 1`.

If amber shows as blue, set `PANEL_SWAP_RB` to 0 in the `.ino`.

## The house picture

`house_bg.h` is the dashboard's `Site3D` scene from `pi5/app.py`, rendered
once at 170x320 (yaw -0.7, pitch 0.44, distance 50, sun at 11:30) and stored
as RGB565. If the model in the dashboard changes, the picture has to be
rendered again; it does not follow on its own.
