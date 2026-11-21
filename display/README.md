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

## Flashing

From the repo, on SER8, display plugged in by USB:

```
cd ~/mercalde-solar && git pull && display/flash.sh
```

It compiles the newest `esp32_solar_display_lvgl_v*` folder and uploads it
(about 2 minutes). `display/flash.sh --monitor` shows the board's serial
output afterwards. Close the Arduino IDE's Serial Monitor first: it holds the
port.

What it relies on, all on SER8 and all checked or used by the script:

- `~/.local/bin/arduino-cli`, run with the IDE's config
  (`~/.arduinoIDE/arduino-cli.yaml`). Without that config the CLI fails with
  "The instance is no longer valid": it does not know the ESP32 core.
- ESP32 core 3.x, board **ESP32 Dev Module** (not S3: the pins are GPIO 23
  and 32), Partition Scheme **Huge APP**: the house picture puts the sketch
  at about 1.36 MB, over the default 1.3 MB.
- LVGL **8.3.11** (9.x renamed the calls the sketch uses), TFT_eSPI with the
  board's User_Setup, ArduinoJson 6 or 7.
- `~/Arduino/libraries/lv_conf.h` (the v8.3 file) with `LV_USE_IMG 1`.

If amber shows as blue, set `PANEL_SWAP_RB` to 0 in the `.ino`.

A new version goes in its own folder (`..._v3_2_1/`, say); the script always
takes the highest.

## The house picture

`house_bg.h` is the dashboard's `Site3D` scene from `pi5/app.py`, rendered
once at 170x320 (yaw -0.7, pitch 0.44, distance 50, sun at 11:30) and stored
as RGB565. If the model in the dashboard changes, the picture has to be
rendered again; it does not follow on its own.
