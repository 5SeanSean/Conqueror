"""Turns 'track person 3' into head and track commands. No AI in here on purpose.

Head: pan in degrees, -90 (left) to 90 (right). Body: None or (direction, power)."""

import math

PAN_LIMIT = 85
HOLD_S = 0.4            # the hub repeats a held button every 0.1 s. This long without one, and it stops.


class Motion:
    IDLE, LOOK, FOLLOW, DRIVE, REMOTE = "idle", "track", "follow", "drive", "remote"

    def __init__(self, cfg):
        self.cfg, self.pan, self.mode, self.target, self.reason = cfg, 0.0, self.IDLE, None, ""
        self.centering, self.last_at, self.manual = False, 0.0, None
        self.spin_until = self.spin_next = 0.0
        self.spin_dir = "left"
        self.off = None                                # how far off-centre the target last was, for timing
        self.press = self.dead = None                   # the button press being held, and the one STOP ended
        self.held, self.held_until, self.step_at, self.speed = (None, None), 0.0, 0.0, 1.0
        self.front_camera = False                       # which phone camera is in use

    def set(self, mode, target=None):
        self.mode, self.target, self.reason, self.manual, self.centering = mode, target, "", None, True
        self.spin_until, self.dead = 0.0, self.press

    def stop(self):
        self.set(self.IDLE)

    def drive(self, direction, seconds, now):
        self.set(self.DRIVE)
        self.manual = (direction, now + min(max(0.2, seconds), self.cfg["max_drive_s"]))

    def hold(self, press, body, head, now, speed=1.0):
        """A button or key is held in the hub. body: forward, back, left, right. head: left, right, center. speed: 0-1.
        After a stop, the same press can't move it again: the button has to be let go first."""
        if press == self.dead:
            return False
        new = self.mode != self.REMOTE or press != self.press
        if new:
            self.set(self.REMOTE)
            self.step_at = now
        self.press, self.dead, self.speed = press, None, max(0.0, min(1.0, speed))
        self.held, self.held_until = (body, head), now + (3 if head == "center" and not body else HOLD_S)
        return new

    def remote(self, now, distance_cm):
        c, (body, head) = self.cfg, self.held
        dt, self.step_at = min(0.1, max(0.0, now - self.step_at)), now
        if now >= self.held_until or not (body or head):
            self.mode, self.held, self.reason = self.IDLE, (None, None), ""
            return self.pan, None
        most = c["pan_speed_dps"] * dt
        if head == "center":
            self.pan -= max(-most, min(most, self.pan))
            if not self.pan:
                self.held = (body, None)
        elif head:
            self.pan += most * (1 if (head == "right") != c["invert_pan"] else -1)
            self.pan = max(-PAN_LIMIT, min(PAN_LIMIT, self.pan))
        self.reason = ""
        if body and not c["allow_driving"]:
            self.reason = "driving is switched off"
        elif body == "forward" and (abs(self.pan) <= 15 or not c["sensor_on_head"]) and distance_cm is not None and distance_cm < c["min_clearance_cm"]:
            self.reason = "something is in the way"      # with a person at the controls, no reading isn't a reason to refuse
        if not body or self.reason:
            return self.pan, None
        low, top = (60, c["top_forward"]) if body in ("forward", "back") else (140, 255)     # below these the tracks stall
        return self.pan, (body, round(low + (top - low) * self.speed))

    def blocked(self, distance_cm):
        """Why driving forward isn't allowed right now, or an empty string."""
        if not self.cfg["allow_driving"]:
            return "driving is switched off in my settings"
        if self.cfg["sensor_on_head"] and abs(self.pan) > 15:
            return "my head isn't facing forward"
        if distance_cm is None:
            return "I have no distance reading"
        if distance_cm < self.cfg["min_clearance_cm"]:
            return "something is in the way"
        return ""

    def step(self, now, people, people_at, fov, distance_cm):
        """Returns (pan degrees, body)."""
        c = self.cfg
        if self.mode == self.IDLE:
            return self.pan, None
        if self.mode == self.REMOTE:
            return self.remote(now, distance_cm)
        if self.mode == self.DRIVE:
            direction, until = self.manual
            why = self.blocked(distance_cm) if direction == "forward" else \
                ("" if c["allow_driving"] else "driving is switched off in my settings")
            if why or now >= until:
                self.stop()
                self.reason = why
                return self.pan, None
            return self.pan, (direction, c["forward_power"] if direction in ("forward", "back") else c["spin_power"])

        if now - people_at > c["stale_s"]:
            self.reason = "phone data is stale"
            return self.pan, None
        p = next((p for p in people if p["id"] == self.target), None)
        if p is None:
            self.reason = "can't see the target"
            return self.pan, None
        self.reason = ""
        wide = math.tan(math.radians(fov / 2))
        off = math.degrees(math.atan((p["cx"] - 0.5) * 2 * wide))        # degrees off centre, right is positive
        self.off = off if people_at != self.last_at else None
        tall = p["h"] * wide / math.tan(math.radians(20))                # how tall they'd look at 1x, whatever the zoom
        if people_at != self.last_at and now - self.last_at >= 0.08:
            dt = min(0.2, now - self.last_at)
            self.last_at = people_at
            self.centering = abs(off) > (1.5 if self.centering else 3.5)
            if self.centering:
                most = c["pan_speed_dps"] * dt
                step = max(-most, min(most, off * c["pan_gain"])) * (-1 if c["invert_pan"] else 1)
                self.pan = max(-PAN_LIMIT, min(PAN_LIMIT, self.pan + step))

        if not c["allow_driving"]:
            if self.mode == self.FOLLOW or abs(self.pan) > 80:
                self.reason = "driving is switched off in my settings"
            return self.pan, None
        # Head is far round: turn the body in short pulses, and the head swings back as it re-centres.
        if now < self.spin_until:
            return self.pan, (self.spin_dir, c["spin_power"])
        # Following turns sooner, because it can drive straight ahead while the head looks to the side.
        if abs(self.pan) > (25 if self.mode == self.FOLLOW else 35) and now >= self.spin_next and not p.get("held"):
            self.spin_dir = "right" if (self.pan > 0) != c["invert_pan"] else "left"
            self.spin_until, self.spin_next = now + 0.22, now + 1.2
            return self.pan, (self.spin_dir, c["spin_power"])
        if self.mode == self.FOLLOW and not p.get("held") and abs(off) < 10 and c["follow_height"] - tall > 0.05:
            self.reason = self.blocked(distance_cm) or ("turning toward them first" if abs(self.pan) > 35 else "")
            if self.front_camera != (c["forward_camera"] == "front"):
                self.reason = "I'm looking through the camera that faces backwards"      # forward would be away from them
            if not self.reason:
                return self.pan, ("forward", c["forward_power"])
        return self.pan, None
