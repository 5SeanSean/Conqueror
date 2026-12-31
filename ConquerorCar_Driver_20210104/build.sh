#!/usr/bin/env bash
# Builds the tank's code into Jetson/app/tank/tank.hex, which "robot tank-firmware" loads onto the Uno.
#   sudo apt install gcc-avr avr-libc arduino-core-avr
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
A=/usr/share/arduino/hardware/arduino/avr; B=$(mktemp -d); trap 'rm -rf "$B"' EXIT
F="-mmcu=atmega328p -DF_CPU=16000000L -DARDUINO=10819 -DARDUINO_AVR_UNO -DARDUINO_ARCH_AVR -Os -w -ffunction-sections -fdata-sections -flto"
L="addLibrary/Servo/src"; I="-IaddLibrary/Servo/src -I$A/cores/arduino -I$A/variants/standard -I. -IaddLibrary/FastLED-master"
for l in Wire; do for d in "$A/libraries/$l/src" "/usr/share/arduino/libraries/$l/src"; do [ -d "$d" ] && I="$I -I$d" && L="${L:-} $d"; done; done
SRC=$(find "$A/cores/arduino" $L -name '*.cpp' -o -name '*.c' | grep -v -E 'Tone.cpp|/(megaavr|sam|samd|nrf52|stm32f4|mbed|renesas)/'; ls ./*.cpp addLibrary/FastLED-master/*.cpp)
n=0; for f in $SRC; do n=$((n+1)); case $f in *.c) avr-gcc -std=gnu11 -fno-fat-lto-objects $F $I $( [[ $f == */twi.c ]] && echo "-I$(dirname "$f")") -c "$f" -o "$B/$n.o" ;; *) avr-g++ -std=gnu++11 -fpermissive -fno-exceptions -fno-threadsafe-statics $F $I -c "$f" -o "$B/$n.o" ;; esac; done
avr-gcc -x assembler-with-cpp $F -c "$A/cores/arduino/wiring_pulse.S" -o "$B/pulse.o"
avr-g++ -std=gnu++11 -fpermissive -fno-exceptions -fno-threadsafe-statics $F $I -x c++ -include Arduino.h -c ConquerorCar_Driver_20210104.ino -o "$B/main.o"
avr-gcc -w -Os -flto -fuse-linker-plugin -Wl,--gc-sections -mmcu=atmega328p -o "$B/tank.elf" "$B"/*.o -lm
avr-objcopy -O ihex -R .eeprom "$B/tank.elf" ../Jetson/app/tank/tank.hex
[ -z "${ELF:-}" ] || cp "$B/tank.elf" "$ELF"
avr-size "$B/tank.elf"
