"""Settings. Defaults live here; anything in data/config.json overrides them."""
import json, os, secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("ROBOT_DATA", ROOT / "data"))

DEFAULTS = {
    "name": "Robot",
    # What it knows about itself. Edit with: robot config
    "about": "Your body is an ELEGOO Conqueror robot tank with two tracks, driven by an Arduino Uno. Your brain is an "
             "NVIDIA Jetson Orin Nano Super. An iPhone 12 is your eyes, ears and voice. Sean built you.",
    "pause_s": 1.1,                   # silence that ends a sentence; the phone app is told when it connects
    "port": 8765,
    "token": "",
    # The tracks don't move at all until you turn this on. Panning the head always works.
    "allow_driving": False,
    "serial_port": "auto",            # or "/dev/ttyACM0"
    "invert_pan": True,               # change if the head turns away from people
    "tilt_deg": 135,                  # sent with every pan command; 135 is where the firmware parks it
    "pan_gain": 0.5, "pan_speed_dps": 60,
    "forward_camera": "back",         # which phone camera faces the way the tank drives
    "spin_power": 150,                # 0-255; the firmware never spins below 140
    "forward_power": 100,             # when it drives itself. The hub has its own speed slider.
    "top_forward": 255,               # fastest from the hub. The original firmware stops at 180: robot tank-firmware
    "max_drive_s": 2.0,               # longest single "go forward"
    "follow_height": 0.60,            # stop when the person fills this much of the frame at 1x zoom
    "sensor_on_head": False,          # true if the distance sensor turns with the head
    "camera_height_cm": 25,           # lens to floor, for drawing the wall in the hub
    "min_clearance_cm": 40,           # never drive forward closer than this
    "stale_s": 0.5,                   # stop if phone data is older than this
    "face_match": 0.45, "face_unsure": 0.33, "face_margin": 0.06,
    "greet_known_people": True,
    "greet_again_hours": 4,
    "describe_every_s": 10,
    "vlm_url": "http://127.0.0.1:11434",
    "vlm_model": "qwen3-vl:2b-instruct",   # plain "qwen3-vl:2b" thinks out loud and runs out of room to answer
    "vlm_timeout_s": 45,
}


def load():
    DATA.mkdir(parents=True, exist_ok=True)
    os.chmod(DATA, 0o700)
    path = DATA / "config.json"
    saved = json.loads(path.read_text()) if path.exists() else {}
    cfg = {**DEFAULTS, **saved}
    if not cfg["token"]:
        cfg["token"] = saved["token"] = secrets.token_hex(8)
        path.write_text(json.dumps(saved, indent=2) + "\n")
        os.chmod(path, 0o600)
    return cfg
