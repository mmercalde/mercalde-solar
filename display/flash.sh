#!/usr/bin/env bash
# Compile the newest display sketch in this folder and flash it over USB.
# Run on SER8 with the display plugged in:   display/flash.sh [port]
#
# Uses the Arduino IDE 2's own config, so the ESP32 core and the libraries are
# the ones the IDE installed. Close the IDE's Serial Monitor first: it holds
# the port. To watch the board afterwards:  display/flash.sh --monitor
set -euo pipefail

CLI=${ARDUINO_CLI:-$HOME/.local/bin/arduino-cli}
CFG=${ARDUINO_CONFIG:-$HOME/.arduinoIDE/arduino-cli.yaml}
LIBS=$HOME/Arduino/libraries
FQBN="esp32:esp32:esp32:PartitionScheme=huge_app"   # ESP32 Dev Module, Huge APP
HERE="$(cd "$(dirname "$0")" && pwd)"

MONITOR=0
PORT=/dev/ttyUSB0
for a in "$@"; do
  case "$a" in
    --monitor) MONITOR=1 ;;
    *) PORT="$a" ;;
  esac
done

die() { echo "flash.sh: $*" >&2; exit 1; }

[ -x "$CLI" ] || die "arduino-cli not found. Install it with:
  curl -fsSL https://raw.githubusercontent.com/arduino/arduino-cli/master/install.sh | BINDIR=~/.local/bin sh"
[ -f "$CFG" ] || die "$CFG not found (the Arduino IDE 2 writes it on first start)"
[ -e "$PORT" ] || die "$PORT not found: is the display plugged in?"

if [ "$MONITOR" = 1 ]; then
  exec "$CLI" --config-file "$CFG" monitor -p "$PORT" -c baudrate=115200
fi

# The things that broke the first flash, checked before a 2-minute compile.
grep -q '^version=8\.' "$LIBS/lvgl/library.properties" 2>/dev/null \
  || die "LVGL must be 8.x (Library Manager > lvgl > 8.3.11); found: $(grep '^version' "$LIBS/lvgl/library.properties" 2>/dev/null || echo none)"
grep -qE '^#define LV_USE_IMG +1' "$LIBS/lv_conf.h" \
  || die "$LIBS/lv_conf.h needs '#define LV_USE_IMG 1' (the house picture is an image)"

SKETCH=$(ls -d "$HERE"/esp32_solar_display_lvgl_v*/ | sort -V | tail -1)
SKETCH=${SKETCH%/}
echo "flashing $(basename "$SKETCH") to $PORT"
"$CLI" --config-file "$CFG" compile --fqbn "$FQBN" --upload -p "$PORT" "$SKETCH"
