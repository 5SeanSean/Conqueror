#!/usr/bin/env bash
# Run from this folder on the Jetson: ./install.sh            (add --with-vlm to also set up the vision model)
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
[ "$(id -u)" -ne 0 ] || { echo "Run this as your normal user, without sudo."; exit 1; }
echo "== Packages"
sudo apt-get update -qq
sudo apt-get install -y -qq python3-venv curl usbmuxd
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt
echo "== Face models"
mkdir -p models
get() {
  echo "$3  models/$2" | sha256sum -c --quiet 2>/dev/null && return
  curl -fL --progress-bar -o "models/$2.part" "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/$1/$2"
  echo "$3  models/$2.part" | sha256sum -c --quiet
  mv "models/$2.part" "models/$2"
}
get face_detection_yunet face_detection_yunet_2023mar.onnx 8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4
get face_recognition_sface face_recognition_sface_2021dec.onnx 0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79
if [ "${1:-}" = "--with-vlm" ]; then
  echo "== Vision model"
  command -v ollama >/dev/null || curl -fsSL https://ollama.com/install.sh | sh
  ollama pull "$(.venv/bin/python -c 'from app.config import load; print(load()["vlm_model"])')"
fi
echo "== Start at boot"
sudo usermod -aG dialout "$USER"
sudo tee /etc/systemd/system/robot.service >/dev/null <<UNIT
[Unit]
Description=Robot
After=network.target
StartLimitIntervalSec=0

[Service]
User=$USER
SupplementaryGroups=dialout
WorkingDirectory="$PWD"
ExecStart="$PWD/.venv/bin/python" -m app
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT
sudo sed -i 's/^WorkingDirectory="\(.*\)"$/WorkingDirectory=\1/' /etc/systemd/system/robot.service
sudo ln -sf "$PWD/robot" /usr/local/bin/robot
sudo systemctl daemon-reload
sudo systemctl enable -q robot
sudo systemctl restart robot
sleep 3
robot status
