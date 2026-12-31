#!/usr/bin/env bash
# robot tank-firmware           saves the code that's on the tank, then loads tank.hex
# robot tank-firmware restore   puts the saved code back
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.."
SAVED=data/tank-original.bin; HEX=app/tank/tank.hex
command -v avrdude >/dev/null || { echo "Installing avrdude"; sudo apt-get update -qq; sudo apt-get install -y -qq avrdude; }
[ "${1:-}" != restore ] || [ -s "$SAVED" ] || { echo "There's no saved code to put back."; exit 1; }
PORT=${PORT:-$(ls /dev/ttyUSB* /dev/ttyACM* 2>/dev/null | head -1 || true)}
[ -n "$PORT" ] || { echo "The tank isn't plugged in."; exit 1; }
if [ -z "${YES:-}" ]; then
  echo "The head will swing. Take the phone off it, and lift the tracks off the ground."
  read -r -p "Press Enter when that's done, or Ctrl+C to cancel. "
fi
RUN=""; [ -w "$PORT" ] || RUN=sudo
T=$(mktemp -d)
if systemctl is-active -q robot 2>/dev/null; then sudo systemctl stop robot; trap 'rm -rf "$T"; sudo systemctl start robot' EXIT; else trap 'rm -rf "$T"' EXIT; fi
dude() { $RUN avrdude -q -q -c arduino -p m328p -P "$PORT" -b "$BAUD" -D "$@"; }
found=""
for BAUD in 115200 57600 115200; do if dude 2>"$T/log"; then found=1; break; fi; done
[ -n "$found" ] || { cat "$T/log"; echo "The tank didn't answer. Set the shield's switch to upload and try again. Nothing changed."; exit 1; }
if [ "${1:-}" = restore ]; then
  echo "Putting the saved code back"; dude -U "flash:w:$SAVED:r"; echo "Done. The tank has its old code again."; exit 0
fi
if dude -U "flash:v:$HEX:i" 2>/dev/null; then echo "The tank already has this code."; exit 0; fi
if [ ! -s "$SAVED" ]; then
  echo "Saving the code that's on the tank now"
  dude -U "flash:r:$T/flash.bin:r"; $RUN chmod a+r "$T/flash.bin"
  # Leave out the bootloader at the end, which can't be written this way.
  python3 - "$T/flash.bin" "$SAVED" "$BAUD" <<'P'
import sys
code = open(sys.argv[1], "rb").read()[:0x7E00 if sys.argv[3] == "115200" else 0x7800].rstrip(b"\xff")
if len(code) < 1000:
    sys.exit("That doesn't look like a program, so I stopped. Nothing changed.")
code += b"\xff" * (len(code) % 2)
open(sys.argv[2], "wb").write(code)
P
  dude -U "flash:v:$SAVED:r" || { rm -f "$SAVED"; echo "The saved copy didn't match, so I stopped. Nothing changed."; exit 1; }
fi
echo "Loading the new code"
dude -U "flash:w:$HEX:i" || dude -U "flash:w:$HEX:i" || { echo "Loading failed partway. The tank can still be loaded: run this again, or: robot tank-firmware restore"; exit 1; }
echo "Done. To go back: robot tank-firmware restore"
