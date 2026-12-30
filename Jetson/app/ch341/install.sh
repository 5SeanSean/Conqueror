#!/usr/bin/env bash
# Adds the driver for the tank's USB chip (CH340). The source is Linux 6.8.12's own, from kernel.org's stable tree:
#   https://github.com/gregkh/linux/tree/v6.8.12/drivers/usb/serial   (GPL-2.0)
# dkms builds it for this kernel, and again whenever the kernel is updated.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
K=${KVER:-$(uname -r)}; V=6.8.12; NAME=robot-ch341; SRC=/usr/src/$NAME-$V
if [ -z "${FORCE_BUILD:-}" ] && modinfo -k "$K" ch341 >/dev/null 2>&1; then
  echo "This kernel already has the driver."
else
  case "$K" in 6.8.*) ;; *) echo "This driver is for kernel 6.8, and this is $K. Nothing changed."; exit 1 ;; esac
  [ -e "/lib/modules/$K/build/Makefile" ] || { echo "The kernel headers for $K are missing. Nothing changed."; exit 1; }
  command -v dkms >/dev/null && command -v make >/dev/null && command -v gcc >/dev/null || {
    echo "Installing the build tools"; sudo apt-get update -qq; sudo apt-get install -y -qq --no-install-recommends dkms gcc make; }
  sudo dkms remove "$NAME/$V" --all >/dev/null 2>&1 || true
  sudo rm -rf "$SRC" "/var/lib/dkms/$NAME"; sudo mkdir -p "$SRC"; sudo cp ./*.c Kbuild "$SRC/"
  sudo tee "$SRC/dkms.conf" >/dev/null <<'C'
PACKAGE_NAME="robot-ch341"
PACKAGE_VERSION="6.8.12"
MAKE[0]="make -C $kernel_source_dir M=$dkms_tree/$PACKAGE_NAME/$PACKAGE_VERSION/build modules"
CLEAN="true"
BUILT_MODULE_NAME[0]="ch341"
DEST_MODULE_LOCATION[0]="/updates/dkms"
if ! grep -q '^CONFIG_USB_SERIAL=[ym]' "$kernel_source_dir/include/config/auto.conf"; then
  BUILT_MODULE_NAME[1]="usbserial"
  DEST_MODULE_LOCATION[1]="/updates/dkms"
fi
AUTOINSTALL="yes"
C
  echo "Building the driver for $K"
  sudo dkms install "$NAME/$V" -k "$K" || { echo "The build failed. Send me the end of this:"; sudo tail -n 30 "/var/lib/dkms/$NAME/$V/build/make.log" 2>/dev/null || true; exit 1; }
fi
[ -z "${KVER:-}" ] || exit 0
sudo modprobe ch341
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if ls /dev/ttyUSB* >/dev/null 2>&1; then
    echo "Done. The tank is on $(ls /dev/ttyUSB* | head -1). The hub should say Tank: ready in about 15 seconds."; exit 0
  fi
  sleep 1
done
echo "The driver is loaded, but no board showed up. Unplug the tank's USB cable and plug it back in."
