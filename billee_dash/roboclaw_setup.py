"""Arm · RoboClaw setup: jog ONE RoboClaw motor by PWM, set its zero / min / max, save to EEPROM.

Runs on the rover host (not in the dev container: it needs only pyserial and PyYAML, no ROS) while
the dashboard's "Arm · RoboClaw setup" mode runs. Teleop · Arm must be stopped: this opens the
RoboClaws' USB serial ports itself.

    python3 roboclaw_setup.py [port] [arm_axes.yaml]      (default 8771, the gamepad relay port)

It listens on 127.0.0.1:<port> (the dashboard's gamepad tunnel) for JSON lines:
    {"axes": [...], "buttons": [...]}     the gamepad, Linux joy_node layout
    {"cmd": "select", "joint": "..."}     | "next" | "prev" | "zero" | "set_min" | "set_max"
    {"cmd": "set_range", "min": n, "max": n} | "revert" | "save"
and prints its state as one line `rc_setup {json}` (the dashboard folds it into its page).

Only the selected motor moves: hold LT (axis 2 below -0.5) and push the left stick (axis 1); duty
is the stick times that motor's jog limit (a slider in the page: up to 30 % for the arm axes,
10 % for the gripper; 10 % to start). Every other channel gets duty 0. X / B (buttons 2 / 1) pick the
next / previous motor while LT is released. With no fresh gamepad line for STALE_S the duty is 0.

Zero: sets the encoder count to 0 where the motor is (RAM only: a quadrature count is 0 at every
power-up anyway, so put the arm at home before powering it, or zero it here again).
Save: writes the selected motor's MinPos / MaxPos (its position PID gains unchanged) and stores
the unit's settings in EEPROM (command 94). That resets the unit, which zeroes both its encoders,
so both counts are read first and put back afterwards.
"""

import json
import os
import select
import signal
import socket
import struct
import sys
import time

MAX_DUTY = 0.10        # jog limit each motor starts at (fraction of full PWM)
AXIS_DUTY_CAP = 0.30   # the most the slider allows for an arm axis (joint_arm_*)
TOOL_DUTY_CAP = 0.10   # ... and for anything else (the gripper)
STALE_S = 0.3          # gamepad input older than this: duty 0
TICK_S = 0.05          # 20 Hz
STATE_S = 0.2          # state line / readings every 0.2 s
IDLE_RESEND_S = 0.5    # duty 0 is repeated this often while idle
NVM_KEY = 0xE22EAB7A
ROBOCLAW_USB_IDS = {("03eb", "2404")}  # as arm_bringup/launch/arm.launch.py
DEFAULT_AXES = "ros2_ws/src/arm_bringup/config/arm_axes.yaml"

# packet serial commands (BasicMicro RoboClaw user manual)
SET_ENC = {1: 22, 2: 23}
READ_MAIN_BATT = 24
DUTY = {1: 32, 2: 33}
READ_PWMS = 48
READ_CURRENTS = 49
SET_POS_PID = {1: 61, 2: 62}
READ_POS_PID = {1: 63, 2: 64}
READ_ENCODERS = 78
WRITE_NVM = 94


def crc16(data, crc=0):
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


class RoboClawError(Exception):
    pass


class RoboClaw:
    """One unit on one serial port. ser: anything with write / read / reset_input_buffer."""

    def __init__(self, ser, address, port_name=""):
        self.ser, self.address, self.port = ser, address, port_name

    def _read(self, cmd, n, tries=3):
        head = bytes([self.address, cmd])
        for _ in range(tries):
            self.ser.reset_input_buffer()
            self.ser.write(head)
            r = self.ser.read(n + 2)
            if len(r) == n + 2 and crc16(head + r[:n]) == struct.unpack(">H", r[n:])[0]:
                return r[:n]
        raise RoboClawError(f"{self.address}: no valid reply to command {cmd}")

    def _write(self, cmd, payload=b"", tries=3, ack=True):
        pkt = bytes([self.address, cmd]) + payload
        pkt += struct.pack(">H", crc16(pkt))
        for _ in range(tries):
            self.ser.reset_input_buffer()
            self.ser.write(pkt)
            if not ack:
                return
            if self.ser.read(1) == b"\xff":
                return
        raise RoboClawError(f"{self.address}: command {cmd} not acknowledged")

    def main_battery(self):
        return struct.unpack(">H", self._read(READ_MAIN_BATT, 2))[0] / 10.0

    def encoders(self):
        return list(struct.unpack(">ii", self._read(READ_ENCODERS, 8)))

    def pwms(self):
        return [v / 32767.0 for v in struct.unpack(">hh", self._read(READ_PWMS, 4))]

    def currents(self):
        return [v / 100.0 for v in struct.unpack(">hh", self._read(READ_CURRENTS, 4))]

    def position_pid(self, ch):
        """-> dict p, i, d (raw x1024), max_i, deadzone, min, max."""
        v = struct.unpack(">7i", self._read(READ_POS_PID[ch], 28))
        return dict(zip(("p", "i", "d", "max_i", "deadzone", "min", "max"), v))

    def set_position_pid(self, ch, pid):
        # the set command sends D first: D, P, I, MaxI, Deadzone, MinPos, MaxPos
        self._write(SET_POS_PID[ch], struct.pack(
            ">7i", pid["d"], pid["p"], pid["i"], pid["max_i"], pid["deadzone"],
            pid["min"], pid["max"]))

    def duty(self, ch, fraction):
        v = int(round(max(-1.0, min(1.0, fraction)) * 32767))
        self._write(DUTY[ch], struct.pack(">h", v))

    def set_encoder(self, ch, count):
        self._write(SET_ENC[ch], struct.pack(">i", int(count)))

    def write_nvm(self):
        """Store the settings in EEPROM. The unit resets right after (encoders back to 0, and a
        USB RoboClaw drops off the bus for a moment), so the reply isn't waited for."""
        self._write(WRITE_NVM, struct.pack(">I", NVM_KEY), tries=1, ack=False)


# ------------------------------------------------------------------ ports and config
def usb_ports(base="/sys/class/tty"):
    """/dev/ttyACMn of every USB RoboClaw plugged in (sorted)."""
    ports = []
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        if not name.startswith("ttyACM"):
            continue
        dev = os.path.realpath(os.path.join(base, name, "device"))
        for path in (dev, os.path.dirname(dev)):
            try:
                with open(os.path.join(path, "idVendor")) as v, \
                        open(os.path.join(path, "idProduct")) as pr:
                    if (v.read().strip(), pr.read().strip()) in ROBOCLAW_USB_IDS:
                        ports.append(f"/dev/{name}")
                    break
            except OSError:
                continue
    return ports


def port_users(path, proc="/proc"):
    """Other processes that have the port open (e.g. the arm's ros2_control_node), as
    "name (pid)". Best effort: processes we can't inspect aren't listed."""
    real = os.path.realpath(path)
    users = []
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit() and int(p) != os.getpid()]
    except OSError:
        return users
    for pid in pids:
        fd_dir = os.path.join(proc, pid, "fd")
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                if os.path.realpath(os.path.join(fd_dir, fd)) == real:
                    with open(os.path.join(proc, pid, "comm")) as f:
                        users.append(f"{f.read().strip()} ({pid})")
                    break
            except OSError:
                continue
    return users


def open_serial(path):
    import serial  # pyserial: on the rover host, not needed by the dashboard itself
    return serial.Serial(path, 38400, timeout=0.1, exclusive=True)


def load_motors(path):
    """The position-mode RoboClaw joints of arm_axes.yaml, in file order:
    [{"joint", "address", "channel" (1|2), "label"}]."""
    import yaml
    with open(path) as f:
        doc = yaml.safe_load(f) or {}
    motors = []
    for a in doc.get("axes") or []:
        if not isinstance(a, dict) or a.get("driver") != "roboclaw":
            continue
        if a.get("control", "velocity") != "position":
            continue  # the solenoid (duty) has no encoder or bounds
        joint = a["joint"]
        ch = 1 if str(a.get("channel", "M1")).upper() == "M1" else 2
        motors.append({"joint": joint, "address": int(a["address"]), "channel": ch,
                       "label": joint_label(joint), "duty_cap": duty_cap(joint)})
    return motors


def duty_cap(joint):
    return AXIS_DUTY_CAP if joint.startswith("joint_arm_") else TOOL_DUTY_CAP


def joint_label(joint):
    """joint_arm_4 -> Axis 4, end_effector -> Gripper."""
    if joint.startswith("joint_arm_"):
        return "Axis " + joint[len("joint_arm_"):]
    if joint == "end_effector":
        return "Gripper"
    return joint


# ------------------------------------------------------------------ the setup tool
class Setup:
    def __init__(self, motors, ports=usb_ports, opener=open_serial, out=None, clock=time.monotonic,
                 sleep=time.sleep, users=port_users):
        self.motors = motors
        self.ports, self.opener, self.clock, self.sleep = ports, opener, clock, sleep
        self.users = users
        self.out = out or (lambda line: print(line, flush=True))
        self.units = {}           # address -> RoboClaw
        self.sel = 0
        self.pending = {}         # joint -> {"min", "max"} not saved yet
        self.duty_limit = {m["joint"]: min(MAX_DUTY, self.cap(m)) for m in motors}
        self.saved = {}           # joint -> position PID read from the unit
        self.live = {}            # joint -> {"count", "pwm", "current"}
        self.battery = {}         # address -> V
        self.pad = None           # (axes, buttons, t)
        self.prev_buttons = []
        self.duty_now = {}        # (address, ch) -> last duty sent
        self.last_duty_t = 0.0
        self.last_state_t = 0.0
        self.busy = ""
        self.msg, self.err = "", ""

    # ---- connecting
    def connect(self):
        want = {m["address"] for m in self.motors}
        for path in self.ports():
            users = self.users(path)
            if users:
                self.log(f"{path} is open in {', '.join(users)}: stop Teleop · Arm first")
                continue
            try:
                ser = self.opener(path)
            except Exception as e:  # noqa: BLE001 (busy port, permissions)
                self.log(f"{path}: can't open ({e}). Is Teleop · Arm still running? Stop it first.")
                continue
            found = False
            for addr in sorted(want - set(self.units)):
                rc = RoboClaw(ser, addr, path)
                try:
                    rc.main_battery()
                except RoboClawError:
                    continue
                self.units[addr] = rc
                found = True
                self.log(f"RoboClaw {addr} on {path}")
                break
            if not found:
                ser.close()
        missing = sorted(want - set(self.units))
        if missing:
            self.err = f"RoboClaw {', '.join(map(str, missing))} not found"
            self.log(self.err)
        for m in self.motors:
            if m["address"] in self.units:
                self.read_saved(m)
        self.all_stop()

    def unit(self, m):
        rc = self.units.get(m["address"])
        if rc is None:
            raise RoboClawError(f"RoboClaw {m['address']} is not connected")
        return rc

    def read_saved(self, m):
        try:
            self.saved[m["joint"]] = self.unit(m).position_pid(m["channel"])
        except RoboClawError as e:
            self.log(f"{m['joint']}: can't read its settings: {e}")

    # ---- output
    def log(self, text):
        self.out(text)

    @staticmethod
    def cap(m):
        return m.get("duty_cap", duty_cap(m["joint"]))

    def selected(self):
        return self.motors[self.sel] if self.motors else None

    def state(self):
        m = self.selected()
        motors = []
        for x in self.motors:
            s = self.saved.get(x["joint"]) or {}
            p = self.pending.get(x["joint"]) or {}
            motors.append({**x, **self.live.get(x["joint"], {}),
                           "connected": x["address"] in self.units,
                           "saved_min": s.get("min"), "saved_max": s.get("max"),
                           "p": s.get("p"), "pending_min": p.get("min"), "pending_max": p.get("max"),
                           "dirty": bool(p), "duty_cap": self.cap(x),
                           "duty_limit": self.duty_limit[x["joint"]]})
        return {"selected": m["joint"] if m else None, "index": self.sel, "motors": motors,
                "jogging": self.jogging(), "duty": self.duty_now.get(
                    (m["address"], m["channel"]), 0.0) if m else 0.0,
                "max_duty": self.duty_limit[m["joint"]] if m else MAX_DUTY, "battery": self.battery, "busy": self.busy,
                "msg": self.msg, "err": self.err}

    def emit(self):
        self.out("rc_setup " + json.dumps(self.state(), separators=(",", ":")))

    # ---- driving
    def lt_held(self):
        if not self.pad:
            return False
        axes, _, t = self.pad
        return self.clock() - t < STALE_S and len(axes) > 2 and axes[2] < -0.5

    def jogging(self):
        return self.lt_held() and not self.busy

    def wanted_duty(self):
        if not self.jogging():
            return 0.0
        ly = self.pad[0][1] if len(self.pad[0]) > 1 else 0.0
        return max(-1.0, min(1.0, ly)) * self.duty_limit[self.selected()["joint"]]

    def send_duty(self, m, fraction):
        key = (m["address"], m["channel"])
        self.unit(m).duty(m["channel"], fraction)
        self.duty_now[key] = fraction

    def all_stop(self):
        """Duty 0 on both channels of every unit (the solenoid's too)."""
        for addr, rc in self.units.items():
            for ch in (1, 2):
                try:
                    rc.duty(ch, 0.0)
                    self.duty_now[(addr, ch)] = 0.0
                except RoboClawError as e:
                    self.log(f"RoboClaw {addr} M{ch}: duty 0 not acknowledged: {e}")

    def tick(self):
        now = self.clock()
        m = self.selected()
        if m and not self.busy and m["address"] in self.units:
            want = self.wanted_duty()
            have = self.duty_now.get((m["address"], m["channel"]))
            if want != 0.0 or want != have or now - self.last_duty_t >= IDLE_RESEND_S:
                try:
                    self.send_duty(m, want)
                    self.last_duty_t = now
                except RoboClawError as e:
                    self.err = str(e)
        if now - self.last_state_t >= STATE_S:
            self.last_state_t = now
            if not self.busy:
                self.read_live()
            self.emit()

    def read_live(self):
        for addr, rc in self.units.items():
            try:
                enc, pwm, cur = rc.encoders(), rc.pwms(), rc.currents()
                self.battery[str(addr)] = rc.main_battery()
            except RoboClawError as e:
                self.err = str(e)
                continue
            for m in self.motors:
                if m["address"] == addr:
                    i = m["channel"] - 1
                    self.live[m["joint"]] = {"count": enc[i], "pwm": round(pwm[i], 3),
                                             "current": cur[i]}

    # ---- input
    def on_line(self, line):
        try:
            obj = json.loads(line)
        except ValueError:
            return
        if "cmd" in obj:
            self.command(obj)
            self.emit()
        elif "axes" in obj:
            axes = [float(a) for a in obj.get("axes", [])]
            buttons = [int(b) for b in obj.get("buttons", [])]
            self.pad = (axes, buttons, self.clock())
            if not self.lt_held():
                pressed = lambda i: len(buttons) > i and buttons[i] and not (  # noqa: E731
                    len(self.prev_buttons) > i and self.prev_buttons[i])
                if pressed(2):
                    self.command({"cmd": "next"})
                    self.emit()
                elif pressed(1):
                    self.command({"cmd": "prev"})
                    self.emit()
            self.prev_buttons = buttons

    def command(self, c):
        self.msg, self.err = "", ""
        try:
            getattr(self, "cmd_" + str(c.get("cmd")), self.cmd_unknown)(c)
        except RoboClawError as e:
            self.err = str(e)
        if self.err:
            self.log("error: " + self.err)
        elif self.msg:
            self.log(self.msg)

    def cmd_unknown(self, c):
        self.err = f"unknown command {c.get('cmd')!r}"

    def _select(self, index):
        if self.busy:
            self.err = "busy: " + self.busy
            return
        if self.jogging():
            self.err = "release LT before picking another motor"
            return
        self.all_stop()
        old = self.selected()
        self.pending.pop(old["joint"], None)
        self.sel = index % len(self.motors)
        m = self.selected()
        self.msg = f"selected {m['joint']} (RoboClaw {m['address']} M{m['channel']})"

    def cmd_select(self, c):
        for i, m in enumerate(self.motors):
            if m["joint"] == c.get("joint"):
                return self._select(i)
        self.err = f"no RoboClaw motor {c.get('joint')!r}"

    def cmd_next(self, c):
        self._select(self.sel + 1)

    def cmd_prev(self, c):
        self._select(self.sel - 1)

    def _count(self, m):
        return self.unit(m).encoders()[m["channel"] - 1]

    def _pend(self, m):
        s = self.saved.get(m["joint"]) or {}
        return self.pending.setdefault(m["joint"], {"min": s.get("min", 0), "max": s.get("max", 0)})

    def cmd_zero(self, c):
        m = self.selected()
        if self.busy or self.jogging():
            self.err = "release LT first" if not self.busy else "busy: " + self.busy
            return
        self.unit(m).set_encoder(m["channel"], 0)
        self.msg = f"{m['joint']}: encoder set to 0 here (home)"

    def cmd_set_min(self, c):
        m = self.selected()
        self._pend(m)["min"] = self._count(m)
        self.msg = f"{m['joint']}: min = {self.pending[m['joint']]['min']} (not saved yet)"

    def cmd_set_max(self, c):
        m = self.selected()
        self._pend(m)["max"] = self._count(m)
        self.msg = f"{m['joint']}: max = {self.pending[m['joint']]['max']} (not saved yet)"

    def cmd_set_range(self, c):
        m = self.selected()
        p = self._pend(m)
        p["min"], p["max"] = int(c["min"]), int(c["max"])
        self.msg = f"{m['joint']}: range {p['min']} .. {p['max']} (not saved yet)"

    def cmd_set_duty(self, c):
        """The selected motor's jog limit, a fraction 0 .. its cap (the page's slider)."""
        m = self.selected()
        if c.get("joint") and c["joint"] != m["joint"]:
            self.err = f"{c['joint']} isn't the selected motor ({m['joint']})"
            return
        v = max(0.0, min(self.cap(m), float(c.get("value", 0.0))))
        self.duty_limit[m["joint"]] = round(v, 3)
        self.msg = f"{m['joint']}: jog limit {round(v * 100)} % PWM"

    def cmd_revert(self, c):
        m = self.selected()
        self.pending.pop(m["joint"], None)
        self.msg = f"{m['joint']}: back to the saved range"

    def cmd_save(self, c):
        m = self.selected()
        if c.get("joint") and c["joint"] != m["joint"]:
            self.err = f"{c['joint']} isn't the selected motor ({m['joint']}): nothing saved"
            return
        if self.busy or self.jogging():
            self.err = "release LT first" if not self.busy else "busy: " + self.busy
            return
        p = self.pending.get(m["joint"])
        if not p:
            self.err = f"{m['joint']}: no changes to save"
            return
        lo, hi = int(p["min"]), int(p["max"])
        if lo >= hi:
            self.err = f"{m['joint']}: min ({lo}) must be below max ({hi})"
            return
        rc = self.unit(m)
        count = self._count(m)
        if not lo <= count <= hi:
            self.err = (f"{m['joint']}: it is at {count}, outside {lo} .. {hi}; the arm would "
                        "disable it. Move it inside first")
            return
        pid = rc.position_pid(m["channel"])
        if pid["p"] == 0:
            self.err = f"{m['joint']}: its position P is 0 (not tuned): tune it in Motion Studio first"
            return
        self.busy = f"saving {m['joint']}"
        self.emit()
        try:
            self.all_stop()
            new = {**pid, "min": lo, "max": hi}
            rc.set_position_pid(m["channel"], new)
            back = rc.position_pid(m["channel"])
            if back != new:
                raise RoboClawError(f"read back {back}, wanted {new}")
            counts = rc.encoders()
            self.log(f"{m['joint']}: range {lo} .. {hi} set; RoboClaw {m['address']} counts "
                     f"{counts}; writing EEPROM (the unit resets)")
            rc.write_nvm()
            rc = self._reconnect(m["address"])
            for ch in (1, 2):
                rc.set_encoder(ch, counts[ch - 1])
            after_counts = rc.encoders()
            after = rc.position_pid(m["channel"])
            if (after["min"], after["max"]) != (lo, hi):
                raise RoboClawError(f"after the reset the unit has {after['min']} .. "
                                    f"{after['max']}: EEPROM write didn't take")
            # counts can creep by a few while restoring; anything larger means it moved
            if any(abs(a - b) > 5 for a, b in zip(after_counts, counts)):
                raise RoboClawError(f"counts after the reset {after_counts}, before {counts}")
            self.saved[m["joint"]] = after
            self.pending.pop(m["joint"], None)
            self.msg = (f"{m['joint']}: saved {lo} .. {hi} to RoboClaw {m['address']}'s EEPROM; "
                        f"counts restored {after_counts}")
        except RoboClawError as e:
            self.err = f"{m['joint']}: save failed: {e}"
        finally:
            self.busy = ""
            try:
                self.all_stop()
            except Exception:  # noqa: BLE001
                pass

    def _reconnect(self, address, timeout=15.0):
        old = self.units.pop(address)
        try:
            old.ser.close()
        except Exception:  # noqa: BLE001
            pass
        self.sleep(1.5)  # let it reset and come back on USB
        end = self.clock() + timeout
        taken = {u.port for u in self.units.values()}
        while self.clock() < end:
            for path in self.ports():
                if path in taken:
                    continue
                try:
                    ser = self.opener(path)
                except Exception:  # noqa: BLE001
                    continue
                rc = RoboClaw(ser, address, path)
                try:
                    rc.main_battery()
                except RoboClawError:
                    ser.close()
                    continue
                self.units[address] = rc
                self.log(f"RoboClaw {address} back on {path}")
                return rc
            self.sleep(0.5)
        raise RoboClawError(f"RoboClaw {address} didn't come back after the reset")

    def close(self):
        self.all_stop()
        for rc in self.units.values():
            try:
                rc.ser.close()
            except Exception:  # noqa: BLE001
                pass


# ------------------------------------------------------------------ main
def serve(setup, port, stop=None):
    """Until SIGINT / SIGTERM (or something appended to stop): gamepad and commands in, duty
    out. Every channel gets duty 0 on the way out."""
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(2)
    conns = {}  # socket -> buffer
    if stop is None:
        stop = []
        signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
        signal.signal(signal.SIGINT, lambda *_: stop.append(1))
    setup.log(f"listening on 127.0.0.1:{port}; hold LT + left stick to jog the selected motor "
              f"(starts at {int(MAX_DUTY * 100)} % PWM; the page's slider: up to "
              f"{int(AXIS_DUTY_CAP * 100)} % on the arm axes)")
    setup.emit()
    try:
        while not stop:
            ready, _, _ = select.select([srv] + list(conns), [], [], TICK_S)
            for s in ready:
                if s is srv:
                    c, _ = srv.accept()
                    conns[c] = b""
                    continue
                try:
                    data = s.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    conns.pop(s)
                    s.close()
                    setup.pad = None  # dropped link: no jog
                    continue
                buf = conns[s] + data
                *lines, conns[s] = buf.split(b"\n")
                for line in lines:
                    if line.strip():
                        setup.on_line(line.decode(errors="replace"))
            setup.tick()
    finally:
        for c in conns:
            c.close()
        srv.close()
        setup.close()
        setup.log("stopped: duty 0 on every RoboClaw channel")


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8771
    axes = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_AXES
    motors = load_motors(axes)
    if not motors:
        print(f"no position-mode RoboClaw joints in {axes}", flush=True)
        sys.exit(1)
    setup = Setup(motors)
    setup.connect()
    if not setup.units:
        print("no RoboClaw answered: check USB and power, and that Teleop · Arm is stopped",
              flush=True)
        sys.exit(1)
    serve(setup, port)


if __name__ == "__main__":
    main()
