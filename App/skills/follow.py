"""Follow skill — servo-tracking with body assist.

Strategy: the camera head pans/tilts every frame to keep the largest person
centered in the image. The body drives ONLY when the pan saturates near
its limit (target is past the head's reach) or when the target is too
far/too close. This is the right pattern for a robot with a pan/tilt rig:
servos slew at hundreds of degrees per second, whole-body turning is slow
and floods the command socket.

No VLM calls. Pure YOLO + servo math.

Tunable via env:
- FOLLOW_PAN_GAIN       angular correction per unit image-error (default 55)
- FOLLOW_TILT_GAIN      same for tilt (default 30)
- FOLLOW_SERVO_DEADBAND_DEG  skip transport send if angle barely changed (default 2)
- FOLLOW_BODY_PAN_THRESH    body turns when |pan| exceeds this (default 35)
- FOLLOW_BODY_COOLDOWN_S    min seconds between body drives (default 1.2)
- FOLLOW_LOOP_HZ        decision rate (default 10)
- FOLLOW_LOSS_GRACE_S   end if target not seen for this long (default 4)
"""
from __future__ import annotations

import os
import time

from perception import grab_frame_b64
from perception.detect import detect_persons
from transport import get_transport

try:
    from dashboard.bus import publish as _publish
except Exception:
    def _publish(_):
        pass


def _emit(kind: str, **fields):
    _publish({"src": "skill", "kind": kind, **fields})


PAN_GAIN = float(os.environ.get("FOLLOW_PAN_GAIN", "55"))
TILT_GAIN = float(os.environ.get("FOLLOW_TILT_GAIN", "30"))
# Acquisition gain — one-shot move when the target first appears (or
# reappears after a loss). Approximates the camera's horizontal FOV in
# degrees so the bbox is snapped to image center in a single servo update.
ACQUIRE_PAN_GAIN = float(os.environ.get("FOLLOW_ACQUIRE_PAN_GAIN", "80"))
ACQUIRE_TILT_GAIN = float(os.environ.get("FOLLOW_ACQUIRE_TILT_GAIN", "50"))
SERVO_DEADBAND_DEG = float(os.environ.get("FOLLOW_SERVO_DEADBAND_DEG", "2"))
BODY_PAN_THRESH = float(os.environ.get("FOLLOW_BODY_PAN_THRESH", "35"))
BODY_COOLDOWN_S = float(os.environ.get("FOLLOW_BODY_COOLDOWN_S", "1.2"))
LOOP_HZ = float(os.environ.get("FOLLOW_LOOP_HZ", "10"))
LOSS_GRACE_S = float(os.environ.get("FOLLOW_LOSS_GRACE_S", "4"))

BODY_TURN_SPEED = int(os.environ.get("FOLLOW_TURN_SPEED", "60"))
BODY_PULSE_MS = int(os.environ.get("FOLLOW_BODY_PULSE_MS", "220"))

PAN_LIMIT = 85
TILT_LIMIT = 40


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def follow(duration_s: float = 30.0, description: str = "first person") -> dict:
    """Track the largest visible person for up to duration_s seconds."""
    duration_s = max(1.0, float(duration_s))
    transport = get_transport()
    period = 1.0 / max(1.0, LOOP_HZ)

    # Servo state we maintain ourselves (robot doesn't echo angles).
    pan = 0.0
    tilt = 0.0
    last_pan_sent: float | None = None
    last_tilt_sent: float | None = None

    last_seen = time.time()
    last_body_ts = 0.0
    detections = 0
    servo_sends = 0
    body_sends = 0
    actions: dict[str, int] = {}
    end_reason = "duration"
    # True when we had no target in the previous frame — next detection should
    # snap to center rather than gain-correcting incrementally.
    just_acquired = True
    # Remember which way the target was last drifting; if we lose them, the
    # search rotation goes that direction first.
    last_pan_when_seen = 0.0

    _emit("follow_start", duration_s=duration_s, description=description, mode="servo_track")
    try:
        # Center first so we have a known starting pose.
        transport.servo(0, 0)
        last_pan_sent = 0.0
        last_tilt_sent = 0.0
        started = time.time()

        while True:
            now = time.time()
            if now - started >= duration_s:
                end_reason = "duration"
                break

            try:
                img = grab_frame_b64()
                boxes = detect_persons(img)
                detections += 1
            except Exception as e:
                _emit("follow_detect_error", error=str(e))
                time.sleep(0.2)
                continue

            if not boxes:
                if now - last_seen > LOSS_GRACE_S:
                    end_reason = "target_lost"
                    break
                # Search: rotate body in the direction the target was last
                # heading. This is what catches a person who walked off the
                # edge of frame faster than the body could turn. Rate-limited
                # by the same body cooldown to avoid socket flooding.
                if (now - last_body_ts) >= BODY_COOLDOWN_S and abs(last_pan_when_seen) > 10:
                    sign = 1 if last_pan_when_seen > 0 else -1
                    transport.drive(sign * BODY_TURN_SPEED, -sign * BODY_TURN_SPEED, BODY_PULSE_MS)
                    pan -= sign * 25
                    last_pan_sent = None
                    last_body_ts = now
                    body_sends += 1
                    actions["search"] = actions.get("search", 0) + 1
                    _emit("follow_detect", present=False, searching=True, pan=round(pan, 1), tilt=round(tilt, 1))
                else:
                    _emit("follow_detect", present=False, pan=round(pan, 1), tilt=round(tilt, 1))
                just_acquired = True  # next detection counts as re-acquire
                time.sleep(period)
                continue

            target = boxes[0]
            last_seen = now

            # Image-space error: how far off-center the target is. For tilt,
            # we aim ~30% from the top of the bbox so the camera tracks the
            # head / upper body rather than the geometric center. This avoids
            # tilting down at someone's feet when they're standing close.
            ex = target.cx - 0.5
            head_y = target.cy - target.h * 0.20  # ~upper-body / head
            ey = head_y - 0.5

            # On acquisition (first detection or re-acquire after loss), use
            # an aggressive one-shot gain that approximates the camera FOV so
            # the target snaps to center in a single servo move. After that,
            # revert to the smaller stability gain for smooth tracking.
            pan_g = ACQUIRE_PAN_GAIN if just_acquired else PAN_GAIN
            tilt_g = ACQUIRE_TILT_GAIN if just_acquired else TILT_GAIN
            just_acquired = False

            # Convention: positive ex (target on right of frame) → pan camera
            # right → robot pan angle increases.
            pan = _clamp(pan + ex * pan_g, -PAN_LIMIT, PAN_LIMIT)
            tilt = _clamp(tilt + ey * tilt_g, -TILT_LIMIT, TILT_LIMIT)

            # Send servo updates only if changed beyond deadband.
            if last_pan_sent is None or abs(pan - last_pan_sent) > SERVO_DEADBAND_DEG:
                transport.servo_pan(int(pan))
                last_pan_sent = pan
                servo_sends += 1
            if last_tilt_sent is None or abs(tilt - last_tilt_sent) > SERVO_DEADBAND_DEG:
                transport.servo_tilt(int(tilt))
                last_tilt_sent = tilt
                servo_sends += 1

            # Body turn ONLY when the pan saturates. Cooldown is normally 1.2s,
            # but when the target is near the image edge AND pan is already
            # saturated, the target is escaping faster than 1.2s lets us
            # respond. Drop the cooldown to a much shorter "urgent" interval
            # in that case so the body can chase.
            action = "track"
            urgent = abs(ex) > 0.35 and abs(pan) > BODY_PAN_THRESH
            cooldown = 0.35 if urgent else BODY_COOLDOWN_S
            if abs(pan) > BODY_PAN_THRESH and (now - last_body_ts) >= cooldown:
                sign = 1 if pan > 0 else -1
                transport.drive(sign * BODY_TURN_SPEED, -sign * BODY_TURN_SPEED, BODY_PULSE_MS)
                # Account for the body rotation in our internal pan estimate.
                pan -= sign * 25
                last_pan_sent = None  # force re-send next frame
                last_body_ts = now
                body_sends += 1
                action = "body_right" if sign > 0 else "body_left"
            last_pan_when_seen = pan  # remember for search-on-loss

            actions[action] = actions.get(action, 0) + 1

            _emit(
                "follow_detect",
                present=True,
                cx=round(target.cx, 3), cy=round(target.cy, 3),
                w=round(target.w, 3), h=round(target.h, 3),
                area=round(target.area, 3),
                confidence=round(target.confidence, 2),
                pan=round(pan, 1), tilt=round(tilt, 1),
                action=action,
            )
            time.sleep(period)

    except KeyboardInterrupt:
        end_reason = "interrupted"
    finally:
        try:
            transport.stop()
            transport.servo(0, 0)  # recenter head
        except Exception:
            pass
        _emit(
            "follow_done",
            end_reason=end_reason,
            elapsed_s=round(time.time() - started if 'started' in locals() else 0, 1),
            detections=detections,
            servo_sends=servo_sends,
            body_sends=body_sends,
            actions=actions,
        )

    return {
        "end_reason": end_reason,
        "detections": detections,
        "servo_sends": servo_sends,
        "body_sends": body_sends,
        "actions": actions,
    }
