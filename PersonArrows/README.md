# PersonArrows

A native iOS app: live camera + green arrows pointing from the center of the
screen toward each detected person. Arrow length/thickness scales with an
approximate distance (bigger = further, by default). Front/back camera toggle.
Multiple people = multiple arrows. Detection runs on-device via Apple Vision.

## How it works
- `CameraManager` runs the capture session and `VNDetectHumanRectanglesRequest`
  on every frame, publishing a `[PersonArrow]`.
- `OverlayView` draws one arrow per person with a SwiftUI `Canvas`.
- Distance is **approximated from body size** (no LiDAR needed, works on iPhone 12).

## Build it (no Mac required) via GitHub Actions
1. Create a new GitHub repo and push these files to it.
2. The workflow in `.github/workflows/build-ipa.yml` runs automatically
   (or trigger it manually under the repo's **Actions** tab -> "Run workflow").
3. When it finishes, open the run and download the **PersonArrows-unsigned-ipa**
   artifact. Unzip it to get `PersonArrows-unsigned.ipa`.

## Install it on your iPhone (sideload)
The `.ipa` is UNSIGNED. Sign + install it with either:
- **AltStore** (auto-refreshes the 7-day free cert), or
- **Sideloadly** (plug in over USB, sign with your Apple ID).
Both re-sign with your own Apple ID; a free Apple ID works (7-day expiry).

## Tweaks you may need on first run
- **Overlay rotated/mirrored?** Edit the `orientation` line in
  `CameraManager.captureOutput` (`.right` back / `.leftMirrored` front).
- **Flip the scaling** (arrow shrinks with distance instead): set
  `OverlayView.FLIP_SCALING = true`.
- Deployment target is iOS 15.0.

## Next step for the robot
`CameraManager.people` is the full detection result each frame. To feed the
Nano, add a tiny networking layer that serializes that array (direction +
boxHeight per person) and sends it over BLE/WiFi/USB. The phone keeps doing the
vision; the Nano just consumes positions.

## Objects
Orange boxes come from a small YOLO model (`Models/ObjectDetector.mlpackage`, YOLO11n from Ultralytics, AGPL-3.0 license).
The GitHub build runs it on `ModelCheck/cup.jpg` and fails if it can't find the cup.

## Connecting to the robot
Tap **Connect robot**, enter the token (`robot token` shows it). The address is already filled in as 10.0.0.76, and allow local network access.
Or plug the phone into the Jetson with a USB cable, tap **Trust**, and open the app: it connects by itself, no token needed.
It then sends people and live video, and speaks the robot's replies. The mic is on while it's connected, so just talk;
tap the mic to mute it. Every reply comes out of the phone's speaker, including answers to questions typed on the hub, even
with the silent switch on. In a noisy room, turn on **Only listen when I say "Robot"** in the app's robot settings. The protocol is in the Jetson app's README.
