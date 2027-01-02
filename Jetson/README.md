# Robot

Runs on the Jetson and starts at boot. Everything it learns is in `data/` and stays on the Jetson.

    ./install.sh              # basics: people memory, simple commands, motors, dashboard
    ./install.sh --with-vlm   # also installs Ollama and the vision model
    robot status              # dashboard address and token

Other commands: `robot start | stop | restart | logs | config | backup`, and `robot token NEWTOKEN` to change the token.

## Updating
`robot update` gets the newest `Jetson/` folder from the Conqueror repo, restarts, and goes back to the old version if
the new one doesn't start. `data/` (token, faces, memory) and `models/` are never touched. First time, or on a new Jetson:

    curl -fsSL https://raw.githubusercontent.com/5SeanSean/Conqueror/robot-link/Jetson/update.sh | bash

## Say or type
track me · follow me · go forward · turn left · stop · this is Sam · who is this · track Sam · no, that's Alex ·
track the chair · find the fridge ·
remember that the fridge is in the kitchen · forget Sam · who do you know.
Anything else goes to the model, which picks one tool (`app/tools.py`): remember a person or fact, forget, track, follow,
drive, stop, who is this, describe, or chat. Code checks the choice against the words, then does it. Saving faces and
deleting always ask first. `robot test-ai` scores the picks on 55 messages; `robot test-ai qwen3-vl:4b-instruct` tries a bigger model.

## The tank
Plug the Uno into the Jetson by USB, with the shield's switch on the upload side so the camera board isn't on the
same serial line. It uses the firmware in `ConquerorCar_Driver_20210104` as it is: nothing to flash.
Only the head moves at first. If it turns away from people, set `"invert_pan": true` with `robot config`.
When the tracks are ready to move, set `"allow_driving": true`. Try it with the tracks off the ground first.

## Phone protocol (WebSocket, ws://JETSON:8765/phone)
Phone sends JSON text:

    {"token": "..."}                                                      first message
    {"type":"people","fov":40,"people":[{"id":3,"cx":0.5,"cy":0.5,"w":0.2,"h":0.6,"held":false}]}
    {"type":"speech","text":"look at me"}
    {"type":"stop"}
    {"type":"frame","id":7,"jpeg":"<base64>","people":[...]}              reply to request_frame

and live video as binary: 4-byte big-endian length, that many bytes of JSON `{"people":[...]}`, then a JPEG.
`front` in the people message says the front camera is in use. `fov` is the horizontal field of view in degrees. `held` means the phone is guessing after losing sight.
An optional `label` ("chair") lists other objects.

Jetson sends `{"type":"say","text":"..."}`, `{"type":"request_frame","id":7}` `{"type":"video","on":true}` and `{"type":"flip"}` (use the other camera).
**By cable:** plug the iPhone into the Jetson, tap Trust, and open the app. The Jetson finds it through `usbmuxd` and
connects to port 8766 inside the phone. It's the same protocol, with no token, and it takes over from Wi-Fi.

Coordinates are 0-1 of the upright image, origin **top left** (Apple Vision uses bottom left, so flip y).
cx, cy is the box centre. An integer `"id"` per person is optional; without it the Jetson tracks people itself.
The token and pictures travel unencrypted, so use this on a network you trust.

Tests: `.venv/bin/pip install pytest scikit-image && .venv/bin/python -m pytest -q tests`
Face models: YuNet and SFace from OpenCV Zoo.

## Tank isn't found

If `lsusb` shows `1a86:7523` but there is no `/dev/ttyUSB0`, the Jetson is missing the driver for the tank's USB chip. Run `robot tank-driver` once.

## Full motor power

The tank's original code stops at about 70% power going forward and back. `robot tank-firmware` loads the version in this repo, which allows 100% and reports the battery. It saves the old code first; `robot tank-firmware restore` puts it back. The source is in `ConquerorCar_Driver_20210104`, built with `build.sh`.

## Response time

Every answer is timed, from your last word to the first sound of its voice. The hub shows the latest under **Response time**; `robot trace` prints everything, grouped by version and model, so you can see whether a change helped. `robot trace clear` starts over. The log includes what was said. It stays in `data/trace.jsonl` on the robot and is never uploaded.
