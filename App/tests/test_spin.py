"""The spin primitive must be symmetric: one speed, one direction, always both
treads. These tests lock that no drive path can emit an asymmetric spin."""
from transport.conqueror import ConquerorTransport, SPIN_MIN_PCT
from transport.mock import MockTransport


def _capture():
    t = ConquerorTransport()
    sent = []
    t._send = lambda payload, **kw: sent.append(payload) or None
    return t, sent


def test_spin_is_single_symmetric_command():
    t, sent = _capture()
    t.spin(cw=True, speed_pct=80, duration_ms=500)
    assert sent == [{"N": 2, "D1": 2, "D2": int(80 * 2.55), "T": 500}]
    # State reflects equal & opposite wheel speeds.
    assert t._state["left"] == -t._state["right"] == 80


def test_spin_floors_slow_requests():
    t, sent = _capture()
    t.spin(cw=False, speed_pct=20, duration_ms=300)  # below stiction
    assert sent[0]["D1"] == 1  # ccw
    assert sent[0]["D2"] == int(SPIN_MIN_PCT * 2.55)  # floored, never a pivot


def test_drive_routes_spins_through_spin():
    # Opposite signs = spin → exactly one N:2 command, symmetric magnitude.
    for left, right, d1 in [(40, -40, 2), (-40, 40, 1), (100, -30, 2)]:
        t, sent = _capture()
        t.drive(left, right, 400)
        assert len(sent) == 1, (left, right)
        assert sent[0]["N"] == 2 and sent[0]["D1"] == d1
        assert abs(t._state["left"]) == abs(t._state["right"])


def test_yaw_deg_applies_firmware_scale():
    # yaw_deg() must return YAW_SCALE-corrected degrees. Default scale is 1 for
    # the fixed firmware (was 0.25 to undo the old millis*4 4× inflation).
    from transport.conqueror import YAW_SCALE
    t = ConquerorTransport()
    t._send = lambda payload, **kw: "{_400.00}"
    assert abs(t.yaw_deg() - 400.0 * YAW_SCALE) < 1e-6


def test_read_telemetry_parses_combined():
    from transport.conqueror import YAW_SCALE
    t = ConquerorTransport()
    t._send = lambda payload, **kw: "{_35:106.47}"      # N:25 combined reply
    cm, yaw = t.read_telemetry()
    assert cm == 35.0
    assert abs(yaw - 106.47 * YAW_SCALE) < 1e-6


def test_read_telemetry_no_echo_is_none():
    t = ConquerorTransport()
    t._send = lambda payload, **kw: "{_0:106.47}"       # cm 0 = no echo
    cm, yaw = t.read_telemetry()
    assert cm is None and yaw is not None


def test_read_telemetry_unsupported_firmware():
    t = ConquerorTransport()
    t._send = lambda payload, **kw: ""                  # old firmware ignores N:25
    assert t.read_telemetry() == (None, None)


def test_mock_spin_advances_yaw():
    t = MockTransport()
    y0 = t.yaw_deg()
    t.spin(cw=True, speed_pct=60, duration_ms=200)
    import time
    time.sleep(0.15)
    assert t.yaw_deg() > y0  # clockwise → yaw increases
