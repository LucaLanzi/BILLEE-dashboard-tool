"""Arm · RoboClaw setup (roboclaw_setup.py) against a fake RoboClaw: jog gating, one motor at a
time, zero, and the save sequence (PID kept, min/max written, EEPROM, encoders restored)."""
import json
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from billee_dash import roboclaw_setup as rs  # noqa: E402
from billee_dash.commander import Output, rc_setup_update  # noqa: E402

GAINS = {"p": 55944, "i": 1670, "d": 501123, "max_i": 50, "deadzone": 0}


class FakeUnit:
    """The packet-serial side of one RoboClaw 2x7A."""

    def __init__(self, address):
        self.address = address
        self.enc = [0, 0]
        self.duty = [0, 0]
        self.pid = [dict(GAINS, min=-787, max=1072), dict(GAINS, min=-1927, max=1905)]
        self.nvm = [dict(p) for p in self.pid]
        self.log = []      # (cmd, payload) of every write
        self.resets = 0

    def reset(self):  # command 94: settings from EEPROM, encoders 0
        self.resets += 1
        self.enc = [0, 0]
        self.duty = [0, 0]
        self.pid = [dict(p) for p in self.nvm]

    def handle(self, pkt):
        """-> reply bytes, or None if the packet is incomplete."""
        addr, cmd = pkt[0], pkt[1]
        reads = {24: lambda: struct.pack(">H", 195), 78: lambda: struct.pack(">ii", *self.enc),
                 48: lambda: struct.pack(">hh", *self.duty), 49: lambda: struct.pack(">hh", 12, 0),
                 63: lambda: self._pid(0), 64: lambda: self._pid(1)}
        if cmd in reads:
            data = reads[cmd]()
            return data + struct.pack(">H", rs.crc16(pkt[:2] + data))
        sizes = {22: 4, 23: 4, 32: 2, 33: 2, 61: 28, 62: 28, 94: 4}
        n = sizes[cmd]
        if len(pkt) < 2 + n + 2:
            return None
        body = pkt[2:2 + n]
        assert struct.unpack(">H", pkt[2 + n:4 + n])[0] == rs.crc16(pkt[:2 + n]), "bad CRC"
        self.log.append((cmd, body))
        if cmd in (22, 23):
            self.enc[cmd - 22] = struct.unpack(">i", body)[0]
        elif cmd in (32, 33):
            self.duty[cmd - 32] = struct.unpack(">h", body)[0]
        elif cmd in (61, 62):
            d, p, i, mi, dz, lo, hi = struct.unpack(">7i", body)
            self.pid[cmd - 61] = {"p": p, "i": i, "d": d, "max_i": mi, "deadzone": dz,
                                  "min": lo, "max": hi}
        elif cmd == 94:
            assert struct.unpack(">I", body)[0] == rs.NVM_KEY
            self.nvm = [dict(p) for p in self.pid]
            self.reset()
            return b""
        return b"\xff"

    def _pid(self, i):
        p = self.pid[i]
        return struct.pack(">7i", p["p"], p["i"], p["d"], p["max_i"], p["deadzone"],
                           p["min"], p["max"])


class FakeSerial:
    def __init__(self, unit):
        self.unit, self.buf, self.out, self.closed = unit, b"", b"", False

    def reset_input_buffer(self):
        self.out = b""

    def write(self, data):
        self.buf += data
        if self.buf[0] != self.unit.address:
            self.buf = b""  # another unit's address: no reply
            return
        r = self.unit.handle(self.buf)
        if r is not None:
            self.out += r
            self.buf = b""

    def read(self, n):
        r, self.out = self.out[:n], self.out[n:]
        return r

    def close(self):
        self.closed = True


MOTORS = [{"joint": "joint_arm_4", "address": 129, "channel": 1, "label": "Axis 4"},
          {"joint": "joint_arm_5", "address": 129, "channel": 2, "label": "Axis 5"},
          {"joint": "end_effector", "address": 128, "channel": 2, "label": "Gripper"}]


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def make():
    units = {"/dev/ttyACM2": FakeUnit(128), "/dev/ttyACM3": FakeUnit(129)}
    clock = Clock()
    lines = []
    s = rs.Setup(MOTORS, ports=lambda: sorted(units), opener=lambda p: FakeSerial(units[p]),
                 out=lines.append, clock=clock, sleep=clock.sleep, users=lambda p: [])
    s.connect()
    return s, units["/dev/ttyACM2"], units["/dev/ttyACM3"], clock, lines


def pad(s, ly=0.0, lt=False, buttons=None):
    s.on_line(json.dumps({"axes": [0, ly, -1.0 if lt else 1.0, 0, 0, 1, 0, 0],
                          "buttons": buttons or [0] * 11}))


class TestPackets(unittest.TestCase):
    def test_crc(self):  # CRC16-CCITT (XMODEM): the RoboClaw's
        self.assertEqual(rs.crc16(b"123456789"), 0x31C3)

    def test_save_pid_sends_d_first(self):
        u = FakeUnit(128)
        rc = rs.RoboClaw(FakeSerial(u), 128)
        rc.set_position_pid(2, dict(GAINS, min=-5, max=7))
        cmd, body = u.log[-1]
        self.assertEqual(cmd, 62)
        self.assertEqual(struct.unpack(">7i", body), (GAINS["d"], GAINS["p"], GAINS["i"], 50, 0, -5, 7))


class TestJog(unittest.TestCase):
    def test_found_both_units_and_stopped_everything(self):
        s, u128, u129, _, _ = make()
        self.assertEqual(sorted(s.units), [128, 129])
        self.assertEqual(s.saved["end_effector"]["min"], -1927)  # 128 M2
        for u in (u128, u129):
            self.assertIn((32, struct.pack(">h", 0)), u.log)
            self.assertIn((33, struct.pack(">h", 0)), u.log)

    def test_only_the_selected_motor_moves_with_lt_at_10_percent(self):
        s, u128, u129, clock, _ = make()
        pad(s, ly=1.0, lt=True)
        s.tick()
        self.assertEqual(u129.duty, [int(round(0.30 * 32767)), 0])  # axis 4 = 129 M1
        self.assertEqual(u128.duty, [0, 0])
        pad(s, ly=-0.5, lt=True)
        s.tick()
        self.assertEqual(u129.duty[0], int(round(-0.15 * 32767)))

    def test_jog_limit_slider_caps_per_motor(self):
        s, u128, u129, _, _ = make()
        self.assertEqual(s.duty_limit, {"joint_arm_4": 0.30, "joint_arm_5": 0.30,
                                        "end_effector": 0.10})  # each starts at its top
        s.command({"cmd": "set_duty", "value": 0.25})                # axis 4: up to 30 %
        pad(s, ly=1.0, lt=True)
        s.tick()
        self.assertEqual(u129.duty[0], int(round(0.25 * 32767)))
        s.command({"cmd": "set_duty", "value": 0.9})
        self.assertEqual(s.duty_limit["joint_arm_4"], 0.30)
        pad(s)
        s.command({"cmd": "select", "joint": "end_effector"})
        self.assertEqual(s.duty_limit["end_effector"], 0.10)          # each motor its own
        s.command({"cmd": "set_duty", "value": 0.3})
        self.assertEqual(s.duty_limit["end_effector"], 0.10)          # gripper: 10 % at most
        s.command({"cmd": "set_duty", "joint": "joint_arm_5", "value": 0.2})
        self.assertIn("isn't the selected motor", s.err)
        st = {x["joint"]: x for x in s.state()["motors"]}
        self.assertEqual((st["joint_arm_4"]["duty_cap"], st["joint_arm_4"]["duty_limit"]), (0.30, 0.30))

    def test_no_lt_no_motion(self):
        s, _, u129, _, _ = make()
        pad(s, ly=1.0, lt=False)
        s.tick()
        self.assertEqual(u129.duty, [0, 0])

    def test_stale_gamepad_stops(self):
        s, _, u129, clock, _ = make()
        pad(s, ly=1.0, lt=True)
        s.tick()
        self.assertNotEqual(u129.duty[0], 0)
        clock.t += rs.STALE_S + 0.01
        s.tick()
        self.assertEqual(u129.duty[0], 0)

    def test_x_and_b_cycle_only_with_lt_released(self):
        s, _, u129, _, lines = make()
        x = [0, 0, 1] + [0] * 8
        b = [0, 1] + [0] * 9
        pad(s, buttons=x)
        self.assertEqual(s.selected()["joint"], "joint_arm_5")
        pad(s, buttons=x)  # held: no repeat
        self.assertEqual(s.selected()["joint"], "joint_arm_5")
        pad(s)
        pad(s, buttons=b)
        pad(s)
        pad(s, buttons=b)
        self.assertEqual(s.selected()["joint"], "end_effector")  # wraps
        pad(s, lt=True)
        pad(s, lt=True, buttons=x)
        self.assertEqual(s.selected()["joint"], "end_effector")
        self.assertTrue(any(l.startswith("rc_setup ") for l in lines))

    def test_select_stops_and_drops_pending(self):
        s, _, u129, _, _ = make()
        pad(s, ly=1.0, lt=True)
        s.tick()
        s.command({"cmd": "select", "joint": "end_effector"})
        self.assertEqual(s.err, "release LT before picking another motor")
        pad(s)
        s.command({"cmd": "set_range", "min": -10, "max": 10})
        s.command({"cmd": "select", "joint": "end_effector"})
        self.assertEqual(u129.duty, [0, 0])
        self.assertNotIn("joint_arm_4", s.pending)
        self.assertEqual(s.state()["selected"], "end_effector")


class TestZeroAndSave(unittest.TestCase):
    def test_zero_sets_the_selected_count_only(self):
        s, _, u129, _, _ = make()
        u129.enc = [500, -300]
        s.command({"cmd": "zero"})
        self.assertEqual(u129.enc, [0, -300])

    def test_save_writes_range_keeps_gains_and_restores_counts(self):
        s, u128, u129, _, lines = make()
        s.command({"cmd": "select", "joint": "joint_arm_5"})
        u129.enc = [1234, 40]
        s.command({"cmd": "set_range", "min": -2000, "max": 2500})
        s.command({"cmd": "save", "joint": "joint_arm_5"})
        self.assertEqual(s.err, "")
        self.assertEqual(u129.resets, 1)
        self.assertEqual(u129.nvm[1], dict(GAINS, min=-2000, max=2500))
        self.assertEqual(u129.nvm[0], dict(GAINS, min=-787, max=1072))  # axis 4 untouched
        self.assertEqual(u129.enc, [1234, 40])                          # both counts restored
        self.assertEqual(u128.resets, 0)
        self.assertNotIn("joint_arm_5", s.pending)
        self.assertEqual(s.saved["joint_arm_5"]["max"], 2500)
        self.assertIn("saved -2000 .. 2500", s.msg)

    def test_set_min_max_from_count(self):
        s, _, u129, _, _ = make()
        u129.enc = [-100, 0]
        s.command({"cmd": "set_min"})
        u129.enc = [300, 0]
        s.command({"cmd": "set_max"})
        self.assertEqual(s.pending["joint_arm_4"], {"min": -100, "max": 300})
        u129.enc = [0, 0]
        s.command({"cmd": "save"})
        self.assertEqual(u129.nvm[0]["min"], -100)

    def test_save_refused(self):
        s, _, u129, _, _ = make()
        s.command({"cmd": "save"})
        self.assertIn("no changes", s.err)
        s.command({"cmd": "set_range", "min": 10, "max": 5})
        s.command({"cmd": "save"})
        self.assertIn("must be below", s.err)
        s.command({"cmd": "set_range", "min": 100, "max": 500})  # count 0 is outside
        s.command({"cmd": "save"})
        self.assertIn("outside", s.err)
        s.command({"cmd": "save", "joint": "end_effector"})       # not the selected one
        self.assertIn("isn't the selected motor", s.err)
        u129.pid[0]["p"] = 0
        s.command({"cmd": "set_range", "min": -5, "max": 5})
        s.command({"cmd": "save"})
        self.assertIn("not tuned", s.err)
        self.assertEqual(u129.resets, 0)


class TestConfig(unittest.TestCase):
    def test_motors_from_arm_axes(self):
        yaml_text = """
axes:
  - joint: joint_arm_1
    driver: pxx
  - joint: joint_arm_4
    driver: roboclaw
    address: 129
    channel: M1
    control: position
  - joint: end_effector
    driver: roboclaw
    address: 128
    channel: M2
    control: position
  - joint: solenoid
    driver: roboclaw
    output: duty
    address: 128
    channel: M1
"""
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("PyYAML not installed")
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            f.write(yaml_text)
        try:
            m = rs.load_motors(f.name)
        finally:
            os.unlink(f.name)
        self.assertEqual([(x["joint"], x["address"], x["channel"], x["label"]) for x in m],
                         [("joint_arm_4", 129, 1, "Axis 4"), ("end_effector", 128, 2, "Gripper")])


class TestServe(unittest.TestCase):
    def test_jog_over_the_socket_stops_when_the_link_drops(self):
        import socket
        import threading
        import time
        s, u128, u129, _, lines = make()
        s.clock = time.monotonic
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.close()
        stop = []
        th = threading.Thread(target=rs.serve, args=(s, port, stop), daemon=True)
        th.start()
        for _ in range(50):
            try:
                c = socket.create_connection(("127.0.0.1", port))
                break
            except OSError:
                time.sleep(0.02)
        line = json.dumps({"axes": [0, 1.0, -1.0, 0, 0, 1, 0, 0], "buttons": [0] * 11}) + "\n"
        for _ in range(4):
            c.sendall(line.encode())
            time.sleep(0.06)
        self.assertEqual(u129.duty[0], int(round(0.30 * 32767)))
        c.close()  # dropped link: the stale timeout / pad reset stops it
        time.sleep(rs.STALE_S + 0.2)
        self.assertEqual(u129.duty[0], 0)
        stop.append(1)
        th.join(2)
        self.assertFalse(th.is_alive())
        self.assertIn("stopped: duty 0 on every RoboClaw channel", lines)


class TestCommanderFold(unittest.TestCase):
    def test_state_lines_become_state_not_output(self):
        out = Output()
        out.add("rover", "mode-rc-setup", 'rc_setup {"selected":"joint_arm_4","busy":""}')
        out.add("rover", "mode-rc-setup", "RoboClaw 129 on /dev/ttyACM3")
        self.assertEqual(out.rcsetup["selected"], "joint_arm_4")
        self.assertEqual([l[5] for l in out.lines], ["RoboClaw 129 on /dev/ttyACM3"])
        self.assertFalse(rc_setup_update({}, "rc_setup {not json"))


if __name__ == "__main__":
    unittest.main()
