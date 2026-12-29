"""Turns 'track person 3' into head and track commands. No AI in here on purpose.

Head: pan in degrees, -90 (left) to 90 (right). Body: None or (direction, power)."""

PAN_LIMIT = 85


class Motion:
    IDLE, LOOK, FOLLOW, DRIVE = "idle", "track", "follow", "drive"

    def __init__(self, cfg):
        self.cfg, self.pan, self.mode, self.target, self.reason = cfg, 0.0, self.IDLE, None, ""
        self.centering, self.last_at, self.manual = False, 0.0, None
        self.spin_until = self.spin_next = 0.0
        self.spin_dir = "left"
        self.front_camera = False                       # which phone camera is in use

    def set(self, mode, target=None):
        self.mode, self.target, self.reason, self.manual, self.centering = mode, target, "", None, True
        self.spin_until = 0.0

    def stop(self):
        self.set(self.IDLE)

    def drive(self, direction, seconds, now):
        self.set(self.DRIVE)
        self.manual = (direction, now + min(max(0.2, seconds), self.cfg["max_drive_s"]))

    def blocked(self, distance_cm):
        """Why driving forward isn't allowed right now, or an empty string."""
        if not self.cfg["allow_driving"]:
            return "driving is switched off in my settings"
        if abs(self.pan) > 15:
            return "my head isn't facing forward"       # the distance sensor turns with the head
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
        off = (p["cx"] - 0.5) * fov                     # degrees off centre, right is positive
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
        if abs(self.pan) > 35 and now >= self.spin_next and not p.get("held"):
            self.spin_dir = "right" if (self.pan > 0) != c["invert_pan"] else "left"
            self.spin_until, self.spin_next = now + 0.22, now + 1.2
            return self.pan, (self.spin_dir, c["spin_power"])
        if self.mode == self.FOLLOW and not p.get("held") and abs(off) < 10 and c["follow_height"] - p["h"] > 0.05:
            self.reason = self.blocked(distance_cm)
            if self.front_camera != (c["forward_camera"] == "front"):
                self.reason = "I'm looking through the camera that faces backwards"      # forward would be away from them
            if not self.reason:
                return self.pan, ("forward", c["forward_power"])
        return self.pan, None
