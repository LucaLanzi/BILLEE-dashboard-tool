"""The commander: the dashboard's web server, on the ground station.

It drives two agents (agent.py): its own, in this process, for the ground station, and the
rover's, over SSH (rover_link.py). The page talks only to this server:

    GET  /api/catalog            modes, options, links, CAN nodes
    GET  /api/state              links, containers, processes, the running mode
    GET  /api/logs?since=&wait=  output of every process on both machines (long poll)
    GET  /api/rcsetup            Arm · RoboClaw setup: the selected motor, counts, bounds
    GET  /api/arm                Teleop · Arm: the selected joint(s), live position + encoder counts
    POST /api/mode/preview|start|stop
    POST /api/rcsetup            Arm · RoboClaw setup: select / zero / set_min / set_max / save ...
    POST /api/can                CAN tools on the rover host
    POST /api/container          start / rebuild a dev container, or Ctrl-C everything in it
    POST /api/build              pixi run build in one or both dev containers (preview: the commands)
    POST /api/proc/stop          stop one process
    POST /api/service            systemd services on the rover (the F' GDS units)
    POST /api/open               open a link (GDS, Foxglove) on this machine
    POST /api/rover/reconnect

POSTs must carry `X-Billee-Dash: 1` and JSON, which a page on another site can't send without
the browser asking this server first, so a random website can't drive the rover.
"""

import collections
import errno
import json
import mimetypes
import os
import platform
import re
import signal
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import agent as agent_mod
from . import modes
from .rover_link import ClientError, LocalClient, RoverLink

PKG_DIR = os.path.dirname(os.path.realpath(__file__))
TOOL_DIR = os.path.dirname(PKG_DIR)
WEB_DIR = os.path.join(TOOL_DIR, "web")
CONFIG_DIR = os.path.join(TOOL_DIR, "config")

SPLASH = r"""
	   ██████╗ ██╗██╗     ██╗     ███████╗███████╗
	   ██╔══██╗██║██║     ██║     ██╔════╝██╔════╝
	   ██████╔╝██║██║     ██║     █████╗  █████╗
	   ██╔══██╗██║██║     ██║     ██╔══╝  ██╔══╝
	   ██████╔╝██║███████╗███████╗███████╗███████╗
	   ╚═════╝ ╚═╝╚══════╝╚══════╝╚══════╝╚══════╝

          Rover Control Module  ·  Science Control Module
     Powered by ROS2 Humble and F` Flight Software (NASA/JPL)
"""


# --------------------------------------------------------------------------- config
def _merge(base, over):
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(path=None):
    """config/dashboard.json, then config/local.json (written by `make setup-dash`, not in
    git), then the file given with --config."""
    with open(os.path.join(CONFIG_DIR, "dashboard.json")) as f:
        cfg = json.load(f)
    for extra in (os.path.join(CONFIG_DIR, "local.json"), path):
        if extra and os.path.exists(extra):
            with open(extra) as f:
                cfg = _merge(cfg, json.load(f))
    ground = cfg["ground"]
    if not ground.get("repo"):
        # The dashboard is a submodule of billee-software-2027: the repo is one level up.
        parent = os.path.dirname(TOOL_DIR)
        ground["repo"] = parent if os.path.isdir(os.path.join(parent, "ros2_ws")) else \
            os.path.expanduser("~/billee-software-2027")
    ground["repo"] = os.path.realpath(os.path.expanduser(ground["repo"]))
    # Links are templates on the rover's address: whatever Jetson IP `make setup-dash` saved
    # (rover.host) is what the GDS, Foxglove and astronaut links open.
    host = cfg["rover"].get("host") or "10.110.0.230"
    if host in ("local", "localhost-agent"):
        host = "localhost"
    cfg["links"] = {k: str(v).replace("{rover}", host) for k, v in cfg["links"].items()}
    # mode: container (the x86 dev container runs the ground side) | none (nothing runs here:
    # a Mac, or any machine without the container) | auto (none on macOS, else container)
    gmode = ground.get("mode", "auto")
    if gmode == "auto":
        gmode = "none" if platform.system() == "Darwin" else "container"
    ground["enabled"] = gmode == "container"
    return cfg


def open_url(url):
    """Open a URL or app link (foxglove://) on this machine."""
    opener = {"Darwin": ["open"], "Linux": ["xdg-open"]}.get(platform.system())
    if opener:
        try:
            subprocess.Popen(opener + [url], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            return True
        except OSError:
            pass
    return webbrowser.open_new_tab(url)


def can_nodes(repo):
    """Wheel nodes from ros2_ws/src/odesc/config/node_map.yaml (joint + its position comment)."""
    path = os.path.join(repo, "ros2_ws", "src", "odesc", "config", "node_map.yaml")
    try:
        text = open(path).read()
    except OSError:
        return [{"node": n, "joint": "", "where": ""} for n in (2, 3, 4, 5, 6, 7)]
    out = []
    for m in re.finditer(r"joint:\s*(\S+)\s*(?:#\s*([^\n]*?))?\s*\n\s*node_id:\s*(\d+)", text):
        out.append({"node": int(m.group(3)), "joint": m.group(1), "where": (m.group(2) or "").strip()})
    return out or [{"node": n, "joint": "", "where": ""} for n in (2, 3, 4, 5, 6, 7)]


def tcp_open(url, timeout=0.6):
    u = urlparse(url)
    port = u.port or (443 if u.scheme in ("https", "wss") else 80)
    try:
        with socket.create_connection((u.hostname, port), timeout=timeout):
            return True
    except (OSError, TypeError):
        return False


# --------------------------------------------------------------------------- arm teleop state
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
ARM_SELECTED_RE = re.compile(r"selected \[(\d+|S)/(\d+)\] (\S+) \((\w+)\) pos (\S+) rad")
ARM_JOGGING_RE = re.compile(r"jogging (\S+) from (\S+) rad")
ARM_STOPPED_RE = re.compile(r"(\S+) stopped at (\S+) rad")
ARM_SOLENOID_RE = re.compile(r"solenoid (ON|off)")
ARM_SYNC_RE = re.compile(r"\bsync (ON|off)\b(?: (pitch|roll))?")


def arm_teleop_update(arm, text):
    """Fold one arm_joy_teleop log line into the arm state shown in the dashboard: the joint the
    gamepad has selected, its position, whether it's jogging, the solenoid, the drive lockout.
    The teleop logs each of these anyway, so the dashboard needs no ROS connection for it."""
    text = ANSI_RE.sub("", text)
    m = ARM_SELECTED_RE.search(text)
    if m:
        # A: axes 4 + 5 together, "[S/6] joint_arm_4+joint_arm_5 (pitch)" or "(roll)"
        sync = m.group(4) if m.group(1) == "S" else False
        arm.update(index=None if sync else int(m.group(1)), count=int(m.group(2)),
                   joint=m.group(3), driver=m.group(4), pos=m.group(5), jogging=False, sync=sync)
        return True
    m = ARM_SYNC_RE.search(text)
    if m:
        arm["sync"] = (m.group(2) or "sync") if m.group(1) == "ON" else False
        return True
    m = ARM_JOGGING_RE.search(text)
    if m:
        arm.update(joint=m.group(1), pos=m.group(2), jogging=True, locked=False)
        return True
    m = ARM_STOPPED_RE.search(text)
    if m:
        arm.update(joint=m.group(1), pos=m.group(2), jogging=False)
        return True
    m = ARM_SOLENOID_RE.search(text)
    if m:
        arm["solenoid"] = m.group(1) == "ON"
        return True
    if "arm locked out" in text:
        arm.update(locked=True, jogging=False)
        return True
    return False


ARM_JOG_PREFIX = "arm_jog "


def arm_jog_update(arm, text):
    """arm_joy_teleop prints `arm_jog {json}` whenever the selected joint(s) move: their live
    position (rad, deg) and the drive's encoder counts. Kept as arm["enc"] (a list, one per
    selected joint), not in the output."""
    text = ANSI_RE.sub("", text)
    i = text.find(ARM_JOG_PREFIX + "{")
    if i < 0:
        return False
    try:
        state = json.loads(text[i + len(ARM_JOG_PREFIX):])
    except ValueError:
        return False
    joints = state.get("joints")
    if not isinstance(joints, list):
        return False
    arm["enc"] = [{k: j.get(k) for k in ("joint", "driver", "rad", "deg", "counts")}
                  for j in joints if isinstance(j, dict)]
    arm["enc_t"] = time.time()
    if "jogging" in state:
        arm["jogging"] = bool(state["jogging"])
    return True


RC_SETUP_PREFIX = "rc_setup "


def rc_setup_update(rc, text):
    """roboclaw_setup.py prints its whole state as `rc_setup {json}`: keep the newest."""
    text = ANSI_RE.sub("", text).strip()
    if not text.startswith(RC_SETUP_PREFIX):
        return False
    try:
        state = json.loads(text[len(RC_SETUP_PREFIX):])
    except ValueError:
        return False
    rc.clear()
    rc.update(state, t=time.time())
    return True


# --------------------------------------------------------------------------- combined output
class Output:
    """Every line from both machines plus the dashboard's own, in one sequence."""

    def __init__(self, maxlen=60000):
        self.lines = collections.deque(maxlen=maxlen)
        self.seq = 0
        self.cond = threading.Condition()
        self.arm = {}  # Teleop · Arm: what the gamepad has selected (arm_teleop_update)
        self.rcsetup = {}  # Arm · RoboClaw setup: roboclaw_setup.py's last state line

    def add(self, side, proc, text, stream="out", ts=None):
        with self.cond:
            if proc == "mode-rc-setup" and rc_setup_update(self.rcsetup, text):
                return  # 5 state lines a second: kept as state, not in the output
            if proc == "mode-arm-jog" and arm_jog_update(self.arm, text):
                return  # up to 5 a second while jogging: state, not output
            self.seq += 1
            self.lines.append([self.seq, ts or round(time.time(), 3), side, proc, stream, text])
            if proc == "mode-arm-jog":
                arm_teleop_update(self.arm, text)
            self.cond.notify_all()

    def since(self, seq, wait=0.0, limit=3000):
        deadline = time.monotonic() + wait
        with self.cond:
            if seq > self.seq:  # the server restarted: start over
                seq = 0
            while True:
                out = [e for e in self.lines if e[0] > seq] if self.seq > seq else []
                left = deadline - time.monotonic()
                if out or left <= 0:
                    break
                self.cond.wait(left)
            last = self.seq
        return {"lines": out[-limit:], "last": last}


# --------------------------------------------------------------------------- gamepad
class JoyLink:
    """Streams the page's gamepad state to the rover's joy_relay as JSON lines, through the
    SSH tunnel (or straight to localhost in --rover-local mode). Sends are best effort: a lost
    message is replaced 50 ms later, and the relay zeroes /joy when they stop coming."""

    def __init__(self, rover_link):
        self.rover_link = rover_link
        self.sock = None
        self.addr = None
        self.lock = threading.Lock()

    def send(self, axes, buttons):
        self.send_obj({"axes": axes, "buttons": buttons})

    def send_obj(self, obj):
        """One JSON line to whatever listens on the relay port: joy_relay, or in Arm · RoboClaw
        setup roboclaw_setup.py (gamepad lines and its commands share the stream)."""
        port = self.rover_link.joy_port
        if not port:
            raise ClientError("rover link is down")
        line = (json.dumps(obj) + "\n").encode()
        with self.lock:
            if self.sock is not None and self.addr != port:
                self.close()
            if self.sock is None:
                try:
                    s = socket.create_connection(("127.0.0.1", port), timeout=0.5)
                except OSError as e:
                    raise ConnectionError(f"gamepad relay not reachable: {e}")
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                s.settimeout(0.3)
                self.sock, self.addr = s, port
            try:
                self.sock.sendall(line)
            except OSError as e:
                self.close()
                raise ConnectionError(f"gamepad relay: {e}")

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None


def needs_container(plan, side):
    """True if something in the plan runs in that side's dev container (not just its host)."""
    steps = plan[side] + (plan["pre"] if side == "rover" else [])
    return any(s["where"] == "container" for s in steps)


# --------------------------------------------------------------------------- commander
class Commander:
    def __init__(self, cfg):
        self.cfg = cfg
        self.state_dir = os.path.expanduser(cfg["dashboard"].get("state_dir", "~/.billee-dash"))
        self.out = Output()
        self.ground_agent = agent_mod.Agent("ground")
        self.ground = LocalClient(self.ground_agent)
        self.rover_link = RoverLink(cfg["rover"], self.state_dir, self.note)
        self.ground_enabled = cfg["ground"]["enabled"]
        self.joy = JoyLink(self.rover_link)
        self.job = None
        self.job_lock = threading.Lock()
        self.building = set()  # sides whose build is waiting for its container
        self.cache = {"rover": None, "ground": None, "links": {}, "updated": 0}
        self.nodes = can_nodes(cfg["ground"]["repo"])

    # ---- logging
    def note(self, text, proc="dashboard", stream="meta"):
        self.out.add("dash", proc, text, stream)

    def client(self, side):
        if side == "ground":
            return self.ground
        c = self.rover_link.client
        if c is None:
            raise ClientError(f"rover link is {self.rover_link.state}"
                              f"{': ' + self.rover_link.message if self.rover_link.message else ''}")
        return c

    def container_spec(self, side):
        c = self.cfg[side]
        spec = {"key": side, "repo": c["repo"], "config": c["devcontainer"]}
        if c.get("container_name"):
            spec["name"] = c["container_name"]
        return spec

    # ---- background loops
    def start(self):
        self.rover_link.start()
        for side in ("ground", "rover"):
            threading.Thread(target=self._pull_output, args=(side,), daemon=True).start()
        threading.Thread(target=self._poll_status, daemon=True).start()

    def _pull_output(self, side):
        since, epoch = 0, None
        while True:
            try:
                client = self.client(side)
            except ClientError:
                time.sleep(1.0)
                continue
            if side == "rover" and epoch is not self.rover_link.client:
                epoch = self.rover_link.client  # new connection: the agent may be new too
            try:
                r = client.logs(since, wait=20.0)
            except (ConnectionError, ClientError):
                time.sleep(1.0)
                continue
            if r["last"] < since:  # the agent restarted
                since = 0
                continue
            for seq, ts, proc, stream, text in r["lines"]:
                self.out.add(side, proc, text, stream, ts)
            if r.get("gap"):
                self.out.add(side, "dashboard", "... (older output dropped)", "meta")
            since = r["last"]

    def _poll_status(self):
        services = self.cfg["rover"].get("services", [])
        while True:
            try:
                self.cache["ground"] = self.ground.status(
                    [self.container_spec("ground")] if self.ground_enabled else [])
            except Exception as e:
                self.cache["ground"] = {"error": str(e)}
            try:
                self.cache["rover"] = self.client("rover").status(
                    [self.container_spec("rover")], services)
            except (ClientError, ConnectionError) as e:
                self.cache["rover"] = {"error": str(e)}
            links = self.cfg["links"]
            self.cache["links"] = {k: tcp_open(v) for k, v in links.items()}
            self.cache["updated"] = time.time()
            self._adopt_job()
            self._check_job()
            self._idle_light()
            time.sleep(1.5)

    # ---- links
    def foxglove_layout_id(self, layout="rover"):
        """The Foxglove layoutId of a layout (modes.FOXGLOVE_LAYOUTS) from foxglove.layouts in the
        config, or "" if it isn't set."""
        return str((self.cfg.get("foxglove", {}).get("layouts") or {}).get(layout) or "").strip()

    def foxglove_url(self, ws=None, layout="rover"):
        ws = ws or self.cfg["links"]["foxglove_ws"]
        how = self.cfg.get("foxglove", {}).get("open_with", "auto")
        params = {"ds": "foxglove-websocket", "ds.url": ws}
        layout_id = self.foxglove_layout_id(layout)
        if layout_id:
            params["layoutId"] = layout_id
        q = urllib.parse.urlencode(params)
        desktop = f"foxglove://open?{q}"
        web = f"https://app.foxglove.dev/~/view?{q}"
        if how == "desktop":
            return desktop
        if how == "web":
            return web
        # auto: the desktop app if it is installed, else the web app
        return desktop if self.foxglove_desktop_installed() else web

    def foxglove_desktop_installed(self):
        if platform.system() == "Darwin":
            return any(os.path.isdir(os.path.join(d, app))
                       for d in ("/Applications", os.path.expanduser("~/Applications"))
                       for app in ("Foxglove.app", "Foxglove Studio.app"))
        try:
            res = subprocess.run(["xdg-mime", "query", "default", "x-scheme-handler/foxglove"],
                                 capture_output=True, text=True, timeout=3)
            return bool(res.stdout.strip())
        except (OSError, subprocess.TimeoutExpired):
            return False

    def link_url(self, name, layout="rover"):
        links = self.cfg["links"]
        if name == "foxglove":
            return self.foxglove_url(layout=layout)
        if name == "foxglove_local":
            return self.foxglove_url("ws://localhost:8765", layout=layout)
        if name in links:
            return links[name]
        raise ValueError(f"unknown link {name!r}")

    def open_link(self, name, layout="rover"):
        url = self.link_url(name, layout)
        self.note(f"opening {name}: {url}")
        if name.startswith("foxglove") and not self.foxglove_layout_id(layout):
            self.note(f"Foxglove layout {modes.FOXGLOVE_LAYOUTS[layout]} has no layoutId "
                      f"(config foxglove.layouts.{layout}), so Foxglove keeps its last layout. "
                      "README: Foxglove layouts.")
        if not open_url(url) and url.startswith("foxglove://"):
            url = url.replace("foxglove://open?", "https://app.foxglove.dev/~/view?")
            webbrowser.open_new_tab(url)
        return url

    # ---- commands
    def proc_spec(self, side, step, tag=None):
        """A plan step -> an agent start spec."""
        c = self.cfg[side]
        cmd = step["cmd"]
        spec = {"id": step["id"], "label": step["label"], "tag": tag}
        if step["where"] == "container":
            spec["target"] = "container"
            spec["container"] = self.container_spec(side)
            if step.get("ros"):
                pixi = c.get("pixi_run", "pixi run -e {env}").format(env=c["pixi_env"])
                cmd = f"cd ros2_ws && exec {pixi} {cmd}"
            if step.get("prep"):
                cmd = f"{step['prep']} && {cmd}"
            env = {"ROS_DOMAIN_ID": str(self.cfg.get("ros_domain_id", 42))}
            if side == "ground" and os.environ.get("DISPLAY"):
                env["DISPLAY"] = os.environ["DISPLAY"]
        else:
            spec["target"] = "host"
            # cwd: the repo (billee-software-2027), or another path key of this side's config
            spec["cwd"] = c.get(step.get("cwd", "repo")) or c["repo"]
            env = {}
        if step.get("embed"):  # a dashboard file the command reads from an environment variable
            with open(os.path.join(PKG_DIR, step["embed"])) as f:
                env[step["embed_env"]] = f.read()
        spec["env"] = env
        spec["cmd"] = cmd
        return spec

    def run_step(self, side, step, tag=None):
        return self.client(side).start(self.proc_spec(side, step, tag))

    def wait_proc(self, side, proc_id, timeout, cancellable=True):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for p in self.client(side).procs():
                if p["id"] == proc_id and p["state"] not in ("starting", "running", "stopping"):
                    return p
            if cancellable and self.job and self.job.get("cancel"):
                return None
            time.sleep(0.5)
        return None

    def ensure_container(self, side, timeout=900, cancellable=True):
        client = self.client(side)
        st = client.status([self.container_spec(side)])["containers"][side]
        if st.get("state") == "running":
            return True, "running"
        if st.get("state") in ("no-docker", "error"):
            return False, st.get("error", st["state"])
        self.note(f"{side} container is {st.get('state')}: starting it")
        p = client.container_start(self.container_spec(side))
        done = self.wait_proc(side, p["id"], timeout, cancellable)
        if not done:
            return False, "timed out (or cancelled) starting the container"
        return done["rc"] == 0, f"exit {done['rc']}"

    def gamepad(self, body):
        """POST /api/joy: one gamepad state from the page (Linux joy_node layout)."""
        job = self.job
        if not job or job["state"] not in ("running", "degraded") or not job.get("gamepad"):
            raise ClientError("no running mode takes the browser gamepad")
        axes = [max(-1.0, min(1.0, float(a))) for a in body["axes"]][:16]
        buttons = [1 if b else 0 for b in body["buttons"]][:32]
        self.joy.send(axes, buttons)
        return {"ok": True}

    RC_SETUP_CMDS = ("select", "next", "prev", "zero", "set_min", "set_max", "set_range", "set_duty",
                     "revert", "save")

    def rc_setup(self, body):
        """POST /api/rcsetup: a command for roboclaw_setup.py (Arm · RoboClaw setup)."""
        job = self.job
        if not job or job["mode"] != "arm-setup" or job["state"] not in ("running", "degraded"):
            raise ClientError("Arm · RoboClaw setup isn't running")
        cmd = body.get("cmd")
        if cmd not in self.RC_SETUP_CMDS:
            raise ClientError(f"unknown RoboClaw setup command {cmd!r}")
        msg = {"cmd": cmd}
        if cmd in ("select", "save", "set_duty") and body.get("joint"):
            msg["joint"] = str(body["joint"])
        if cmd == "set_duty":
            try:
                msg["value"] = max(0.0, min(1.0, float(body["value"])))
            except (KeyError, TypeError, ValueError):
                raise ClientError("set_duty needs a value 0 .. 1")
        if cmd == "set_range":
            try:
                msg["min"], msg["max"] = int(body["min"]), int(body["max"])
            except (KeyError, TypeError, ValueError):
                raise ClientError("set_range needs whole numbers min and max")
        self.joy.send_obj(msg)
        return {"ok": True}

    def rc_setup_state(self):
        return dict(self.out.rcsetup)

    def build(self, body):
        """POST /api/build: `pixi run build` in the rover's and/or the ground's dev container,
        starting the container first if needed. preview: only return the commands."""
        side = body.get("side")
        sides = {"rover": ["rover"], "ground": ["ground"], "both": ["rover", "ground"]}.get(side)
        if sides is None:
            raise ValueError("side must be rover, ground or both")
        if not self.ground_enabled:
            if side == "ground":
                raise ValueError("this machine has no ground-station container")
            sides = ["rover"]
        steps, cmds = {}, {}
        for s in sides:
            steps[s] = modes.build_step(body.get("packages", ""), bool(body.get("deps")),
                                        self.cfg[s].get("build_args", ""))
            c = self.cfg[s]
            pixi = c.get("pixi_run", "pixi run -e {env}").format(env=c["pixi_env"])
            cmds[s] = f"{pixi} {steps[s]['cmd']}"
        if body.get("preview"):
            return {"commands": cmds}
        with self.job_lock:  # one build per container; the agent refuses a second one too
            for s in sides:
                if s in self.building or any(
                        p["id"] == "build" and p["state"] in ("starting", "running", "stopping")
                        for p in self.client(s).procs()):
                    raise ClientError(f"the {s} build is already running")
            self.building.update(sides)
        for s in sides:
            threading.Thread(target=self._build, args=(s, steps[s]), daemon=True).start()
        return {"commands": cmds, "started": sides}

    def _build(self, side, step):
        try:
            ok, msg = self.ensure_container(side, cancellable=False)
            if not ok:
                self.note(f"{side} build not started: the container isn't up ({msg})", stream="err")
                return
            self.note(f"{side}: {step['label']}")
            self.run_step(side, step, tag="build")
        except (ClientError, ConnectionError) as e:
            self.note(f"{side} build not started: {e}", stream="err")
        finally:
            self.building.discard(side)

    def rebuild_container(self, side, build=True):
        """Rebuild Container, from the page. Not while a mode runs: it removes the container.
        build: then `pixi run build` over the whole workspace in the new container."""
        job = self.job
        if job and job["state"] in ("starting", "running", "degraded", "stopping"):
            raise ClientError(f"{job['title']} is {job['state']}: stop it first (a rebuild "
                              f"removes the {side} container)")
        self.note(f"rebuilding the {side} dev container")
        p = self.client(side).container_rebuild(self.container_spec(side))
        if build:
            # Rebuilding the container doesn't compile ros2_ws: a pulled package (a new node, a
            # new package) stays missing from install/ and the next launch dies on it. Build the
            # whole workspace once the new container is up, as the Build panel would.
            with self.job_lock:
                self.building.add(side)
            threading.Thread(target=self._rebuild_then_build, args=(side, p["id"]),
                             daemon=True).start()
        return p

    def _rebuild_then_build(self, side, proc_id):
        step = None
        try:
            # the image build can take long (OpenPose when an early layer changed)
            done = self.wait_proc(side, proc_id, timeout=4 * 3600, cancellable=False)
            if not done:
                self.note(f"{side}: not building the workspace: the container rebuild timed out",
                          stream="err")
            elif done.get("rc") != 0:
                self.note(f"{side}: not building the workspace: the container rebuild failed "
                          f"(exit {done.get('rc')})", stream="err")
            else:
                step = modes.build_step("", False, self.cfg[side].get("build_args", ""))
        except (ClientError, ConnectionError) as e:
            self.note(f"{side}: not building the workspace after the rebuild: {e}", stream="err")
        finally:
            if step is None:
                self.building.discard(side)
        if step is not None:
            self._build(side, step)  # takes side out of self.building when it's done

    def can_action(self, body):
        step = modes.can_command(body.get("action"), body.get("iface", "can2"),
                                 body.get("bitrate"), body.get("nodes"))
        # one CAN tool at a time: reuse its fixed id so a second click while running is refused
        return self.run_step("rover", step, tag="can")

    # ---- modes
    def job_view(self):
        j = self.job
        if not j:
            return None
        view = {k: j[k] for k in ("mode", "title", "state", "message", "steps", "started",
                                  "options", "plan", "links")}
        view["gamepad"] = bool(j.get("gamepad"))
        return view

    def start_mode(self, mode_id, options):
        plan = modes.build(mode_id, options, self.cfg, ground=self.ground_enabled)
        self.out.arm.clear()  # a new run: nothing selected until its teleop says so
        self.out.rcsetup.clear()
        with self.job_lock:
            if self.job and self.job["state"] in ("starting", "running", "degraded", "stopping"):
                raise ClientError(f"{self.job['title']} is {self.job['state']}: stop it first")
            mode = modes.MODE_BY_ID[mode_id]
            steps = []
            if plan["rover"] or plan["pre"]:
                steps.append({"name": "Rover link", "state": "pending"})
            if needs_container(plan, "rover"):
                steps.append({"name": "Rover container", "state": "pending"})
            if needs_container(plan, "ground"):
                steps.append({"name": "Ground container", "state": "pending"})
            steps += [{"name": s["label"], "state": "pending"} for s in plan["pre"]]
            steps += [{"name": s["label"], "state": "pending"} for s in plan["rover"]]
            steps += [{"name": s["label"], "state": "pending"} for s in plan["ground"]]
            if plan["links"]:
                steps.append({"name": "Open links", "state": "pending"})
            self.job = {"mode": mode_id, "title": mode["title"], "state": "starting",
                        "message": "", "steps": steps, "started": time.time(),
                        "options": plan["options"], "plan": plan, "links": plan["links"],
                        "cancel": False, "procs": [], "gamepad": plan.get("gamepad", False)}
        threading.Thread(target=self._run_job, args=(self.job,), daemon=True).start()
        return self.job_view()

    def _step(self, job, name, state, message=""):
        for s in job["steps"]:
            if s["name"] == name:
                s["state"] = state
                if message:
                    s["message"] = message
        if state in ("failed", "warn"):
            self.note(f"{job['title']}: {name}: {state}{' - ' + message if message else ''}")

    def _fail(self, job, name, message):
        if job["cancel"]:  # Stop was pressed while starting: not a failure
            self._step(job, name, "cancelled")
            return
        self._step(job, name, "failed", message)
        job["state"], job["message"] = "failed", f"{name}: {message}"
        self.note(f"{job['title']} not started: {name}: {message}", stream="err")
        self._stop_job_procs(job)

    def _run_job(self, job):
        plan = job["plan"]
        self.note(f"=== {job['title']} ===")
        try:
            if plan["rover"] or plan["pre"]:
                self._step(job, "Rover link", "active")
                for _ in range(60):
                    if self.rover_link.client or job["cancel"]:
                        break
                    time.sleep(0.5)
                if not self.rover_link.client:
                    return self._fail(job, "Rover link", self.rover_link.message or "not connected")
                self._step(job, "Rover link", "done")
            if needs_container(plan, "rover"):
                self._step(job, "Rover container", "active")
                ok, msg = self.ensure_container("rover")
                if not ok:
                    return self._fail(job, "Rover container", msg)
                self._step(job, "Rover container", "done")
                self._stop_idle_light()
            if needs_container(plan, "ground"):
                self._step(job, "Ground container", "active")
                ok, msg = self.ensure_container("ground")
                if not ok:
                    return self._fail(job, "Ground container", msg)
                self._step(job, "Ground container", "done")
            for step in plan["pre"]:
                if job["cancel"]:
                    return
                self._step(job, step["label"], "active")
                p = self.run_step("rover", step, tag="can")
                done = self.wait_proc("rover", p["id"], 120)
                if done is None:
                    return self._fail(job, step["label"], "did not finish")
                if done["rc"] != 0:
                    if step.get("fatal"):
                        return self._fail(job, step["label"],
                                          f"exit {done['rc']} (see Rover output; sudo rights? "
                                          "`make setup-dash`)")
                    # can-clear-faults exits 1 when a node keeps an error or is missing; the
                    # drivetrain's fault_policy decides what that means, so carry on.
                    self._step(job, step["label"], "warn", f"exit {done['rc']}: see Rover output")
                else:
                    self._step(job, step["label"], "done")
            for side in ("rover", "ground"):
                for i, step in enumerate(plan[side]):
                    if job["cancel"]:
                        return
                    self._step(job, step["label"], "active")
                    p = self.run_step(side, step, tag=f"mode:{job['mode']}")
                    job["procs"].append((side, p["id"]))
                    if p["state"] not in ("running", "starting"):
                        return self._fail(job, step["label"], f"{p['state']} (exit {p['rc']})")
                    self._step(job, step["label"], "done")
                if side == "rover" and plan["rover"] and plan["ground"]:
                    # Let the rover's controllers and bridge come up before the ground side.
                    delay = float(self.cfg.get("mode", {}).get("ground_delay_s", 5))
                    end = time.monotonic() + delay
                    while time.monotonic() < end and not job["cancel"]:
                        time.sleep(0.25)
            if plan["links"]:
                self._step(job, "Open links", "active")
                for name in plan["links"]:
                    try:
                        self.open_link(name, plan.get("foxglove_layout", "rover"))
                    except Exception as e:
                        self.note(f"could not open {name}: {e}", stream="err")
                self._step(job, "Open links", "done")
            if not job["cancel"]:
                job["state"] = "running"
                self.note(f"{job['title']} running")
        except (ClientError, ConnectionError) as e:
            current = next((s["name"] for s in job["steps"] if s["state"] == "active"), "start")
            self._fail(job, current, str(e))

    # ---- the blink(1) mode light while nothing runs (status_light package, pattern idle)
    IDLE_RETRY_S = 60.0

    def _idle_light(self):
        """Keep the idle light (slow yellow pulse) on while the rover container is up and no mode
        runs. A mode's own light (rover.launch.py status_light:=...) replaces it."""
        if not self.cfg.get("status_light", {}).get("idle", True):
            return
        job = self.job
        if job and (job["state"] in ("starting", "running", "degraded", "stopping")
                    or job.get("post_pending")):
            return
        rover = self.cache.get("rover") or {}
        if "error" in rover or \
                (rover.get("containers") or {}).get("rover", {}).get("state") != "running":
            return
        procs = rover.get("procs", [])
        if any(q["id"] == "container-rover" and q["state"] in ("starting", "running")
               for q in procs):
            return  # the container is being started or rebuilt
        p = next((q for q in procs if q["id"] == modes.IDLE_LIGHT["id"]), None)
        if p and p["state"] in ("starting", "running", "stopping"):
            return
        if p and p["state"] == "failed" and time.time() - (p.get("ended") or 0) < self.IDLE_RETRY_S:
            return  # e.g. status_light not built: don't retry every 1.5 s
        try:
            self.run_step("rover", modes.IDLE_LIGHT, tag="light")
        except (ClientError, ConnectionError):
            pass

    def _stop_idle_light(self):
        """Before a mode starts: let the idle light go, so the mode's light owns the blink(1)."""
        try:
            client = self.client("rover")
            if client.stop(modes.IDLE_LIGHT["id"]):
                self.wait_proc("rover", modes.IDLE_LIGHT["id"], 10, cancellable=False)
        except (ClientError, ConnectionError):
            pass

    def _adopt_job(self):
        """After a dashboard restart, pick the running mode back up from the processes the
        agents still run (the rover's survive; tags say which mode started them)."""
        if self.job is not None:
            return
        found = []
        for side in ("rover", "ground"):
            for p in (self.cache.get(side) or {}).get("procs", []):
                tag = p.get("tag") or ""
                if tag.startswith("mode:") and p["state"] in ("starting", "running"):
                    found.append((side, p["id"], tag[5:]))
        if not found:
            return
        mode_id = found[0][2]
        mode = modes.MODE_BY_ID.get(mode_id, {"title": mode_id})
        with self.job_lock:
            if self.job is not None:
                return
            self.job = {"mode": mode_id, "title": mode["title"], "state": "running",
                        "message": "picked up after a dashboard restart", "steps": [],
                        "started": time.time(), "options": {}, "plan": None, "links": [],
                        "cancel": False, "procs": [(s, i) for s, i, _ in found],
                        "gamepad": any(i in ("mode-joy-relay", "mode-rc-setup")
                                       for _, i, _ in found)}
        self.note(f"{mode['title']} is already running: picked it up")

    def _check_job(self):
        job = self.job
        if not job or job["state"] not in ("running", "degraded", "stopping"):
            return
        alive, dead = [], []
        for side, pid in job["procs"]:
            info = self.cache.get(side) or {}
            procs = {p["id"]: p for p in info.get("procs", [])}
            p = procs.get(pid)
            if p is None:
                if "error" in info:
                    alive.append(pid)  # link down: assume still running
                continue
            (alive if p["state"] in ("starting", "running", "stopping") else dead).append(
                f"{side}:{p['label']}")
        if job["state"] == "stopping":
            if not alive and not job.get("post_pending"):
                job["state"], job["message"] = "stopped", ""
                self.note(f"{job['title']} stopped")
        elif dead:
            job["state"] = "degraded"
            job["message"] = "exited: " + ", ".join(dead)

    def _stop_job_procs(self, job):
        for side, pid in reversed(job.get("procs", [])):
            try:
                self.client(side).stop(pid)
            except (ClientError, ConnectionError) as e:
                self.note(f"could not stop {side}:{pid}: {e}", stream="err")

    def stop_mode(self):
        job = self.job
        if not job:
            return None
        job["cancel"] = True
        self.joy.close()
        if job["state"] in ("starting", "running", "degraded"):
            job["state"] = "stopping"
            self.note(f"stopping {job['title']}")
            self._stop_job_procs(job)
            post = (job.get("plan") or {}).get("post") or []
            if post:
                job["post_pending"] = True
                threading.Thread(target=self._run_post, args=(job, post), daemon=True).start()
        return self.job_view()

    def _run_post(self, job, steps):
        """Steps a mode runs after its processes have stopped (Astronaut: stop the server)."""
        try:
            end = time.monotonic() + 30
            while time.monotonic() < end:
                live = [pid for side, pid in job["procs"]
                        if any(p["id"] == pid and p["state"] in ("starting", "running", "stopping")
                               for p in self.client(side).procs())]
                if not live:
                    break
                time.sleep(0.5)
            for step in steps:
                p = self.run_step("rover", step, tag="post")
                done = self.wait_proc("rover", p["id"], 60, cancellable=False)
                if done is None or done["rc"] != 0:
                    why = "did not finish" if done is None else f"exit {done['rc']}"
                    self.note(f"{step['label']}: {why} (see Rover output)", stream="err")
        except (ClientError, ConnectionError) as e:
            self.note(f"after-stop steps failed: {e}", stream="err")
        finally:
            job["post_pending"] = False

    # ---- state for the page
    def state(self):
        rover = self.cache.get("rover") or {}
        ground = self.cache.get("ground") or {}
        return {
            "ground_enabled": self.ground_enabled,
            "rover": {"link": self.rover_link.state, "message": self.rover_link.message,
                      "ssh": self.rover_link.ssh_command_text(), **rover},
            "ground": ground,
            "links": self.cache.get("links", {}),
            "job": self.job_view(),
            "arm": dict(self.out.arm),
            "rcsetup": dict(self.out.rcsetup),
            "updated": self.cache.get("updated"),
        }

    def catalog(self):
        cat = modes.catalog(ground=self.ground_enabled)
        cfg = self.cfg
        cat["links"] = {
            "rcm_gds": {"label": "RCM GDS", "url": cfg["links"]["rcm_gds"]},
            "scm_gds": {"label": "Science GDS", "url": cfg["links"]["scm_gds"]},
            "foxglove": {"label": "Foxglove", "url": self.foxglove_url(),
                         "ws": cfg["links"]["foxglove_ws"]},
            "astronaut": {"label": "Astronaut", "url": cfg["links"]["astronaut"]},
        }
        cat["hosts"] = {"rover": cfg["rover"].get("host"), "ground": cfg["ground"].get("host"),
                        "rover_user": cfg["rover"].get("user")}
        cat["services"] = cfg["rover"].get("services", [])
        cat["devcontainers"] = {s: cfg[s]["devcontainer"] for s in ("rover", "ground")}
        cat["can_nodes"] = self.nodes
        cat["can_default_iface"] = cfg.get("can", {}).get("iface", "can2")
        cat["can_default_bitrate"] = cfg.get("can", {}).get("bitrate", 500000)
        cat["can_arm_default_iface"] = cfg.get("can_arm", {}).get("iface", "can3")
        cat["can_arm_default_bitrate"] = cfg.get("can_arm", {}).get("bitrate", 1000000)
        return cat

    # ---- startup
    def bring_up(self):
        """Start both dev containers as soon as they're reachable (startup.start_containers)."""
        def run():
            if self.ground_enabled:
                ok, msg = self.ensure_container("ground")
                self.note(f"ground container: {'ready' if ok else 'NOT ready - ' + msg}")
            else:
                self.note("no ground-station container on this machine (ground.mode none): "
                          "everything runs on the rover, the gamepad comes from this browser")
            for _ in range(240):
                if self.rover_link.client:
                    break
                time.sleep(0.5)
            if not self.rover_link.client:
                self.note("rover not reachable yet: start its container from the page once it is")
                return
            try:
                ok, msg = self.ensure_container("rover")
                self.note(f"rover container: {'ready' if ok else 'NOT ready - ' + msg}")
            except (ClientError, ConnectionError) as e:
                self.note(f"rover container: {e}", stream="err")
        threading.Thread(target=run, daemon=True).start()


# --------------------------------------------------------------------------- HTTP
def make_handler(cmd):
    class Handler(BaseHTTPRequestHandler):
        server_version = "billee-dash"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, obj=None, body=None, ctype="application/json"):
            body = body if body is not None else json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            url = urlparse(self.path)
            q = {k: v[-1] for k, v in parse_qs(url.query).items()}
            try:
                if url.path == "/api/catalog":
                    return self._send(200, cmd.catalog())
                if url.path == "/api/state":
                    return self._send(200, cmd.state())
                if url.path == "/api/rcsetup":
                    return self._send(200, cmd.rc_setup_state())
                if url.path == "/api/arm":
                    return self._send(200, dict(cmd.out.arm))
                if url.path == "/api/logs":
                    return self._send(200, cmd.out.since(int(q.get("since", 0)),
                                                         min(float(q.get("wait", 0)), 25.0)))
            except Exception as e:
                return self._send(500, {"error": str(e)})
            path = "index.html" if url.path in ("/", "") else url.path.lstrip("/")
            full = os.path.realpath(os.path.join(WEB_DIR, path))
            if not full.startswith(os.path.realpath(WEB_DIR) + os.sep) or not os.path.isfile(full):
                return self._send(404, {"error": "not found"})
            with open(full, "rb") as f:
                data = f.read()
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            return self._send(200, body=data, ctype=ctype)

        def do_POST(self):
            if self.headers.get("X-Billee-Dash") != "1":
                return self._send(403, {"error": "missing X-Billee-Dash header"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                path = urlparse(self.path).path
                if path == "/api/mode/preview":
                    return self._send(200, modes.build(body["mode"], body.get("options"), cmd.cfg,
                                                       ground=cmd.ground_enabled))
                if path == "/api/joy":
                    return self._send(200, cmd.gamepad(body))
                if path == "/api/rcsetup":
                    return self._send(200, cmd.rc_setup(body))
                if path == "/api/mode/start":
                    return self._send(200, cmd.start_mode(body["mode"], body.get("options")))
                if path == "/api/mode/stop":
                    return self._send(200, {"job": cmd.stop_mode()})
                if path == "/api/can":
                    return self._send(200, cmd.can_action(body))
                if path == "/api/container":
                    side, action = body.get("side"), body.get("action")
                    if side not in ("rover", "ground"):
                        raise ValueError("side must be rover or ground")
                    if side == "ground" and not cmd.ground_enabled:
                        raise ValueError("this machine has no ground-station container")
                    spec = cmd.container_spec(side)
                    if action == "start":
                        return self._send(200, cmd.client(side).container_start(spec))
                    if action == "rebuild":
                        return self._send(200, cmd.rebuild_container(
                            side, build=bool(body.get("build", True))))
                    if action == "stop_ros":
                        return self._send(200, {"result": cmd.client(side).container_stop_ros(spec)})
                    raise ValueError("action must be start, rebuild or stop_ros")
                if path == "/api/build":
                    return self._send(200, cmd.build(body))
                if path == "/api/proc/stop":
                    side = body.get("side")
                    if side not in ("rover", "ground"):
                        raise ValueError("side must be rover or ground")
                    return self._send(200, {"stopped": cmd.client(side).stop(body.get("id"))})
                if path == "/api/service":
                    name = body.get("name")
                    if name not in cmd.cfg["rover"].get("services", []):
                        raise ValueError(f"unknown service {name!r}")
                    return self._send(200, cmd.client("rover").service(name, body.get("action")))
                if path == "/api/open":
                    return self._send(200, {"url": cmd.open_link(body.get("link"))})
                if path == "/api/rover/reconnect":
                    cmd.rover_link.reconnect()
                    return self._send(200, {"ok": True})
                return self._send(404, {"error": "not found"})
            except (modes.OptionError, ValueError, KeyError, TypeError) as e:
                return self._send(400, {"error": str(e)})
            except ClientError as e:
                return self._send(409, {"error": str(e)})
            except ConnectionError as e:
                return self._send(503, {"error": f"rover unreachable: {e}"})
            except Exception as e:
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})

    return Handler


def running_dashboard(port):
    """True if a BILLEE dashboard already answers on this port."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/catalog", timeout=2) as r:
            return "modes" in json.load(r)
    except (OSError, ValueError):
        return False


def bind_server(cmd, bind, port, tries=20):
    """Listen on `port`, or the next free one if another program holds it."""
    for p in range(port, port + tries):
        try:
            return ThreadingHTTPServer((bind, p), make_handler(cmd))
        except OSError as e:
            if e.errno not in (errno.EADDRINUSE, errno.EACCES):
                raise
    raise SystemExit(f"billee-dash: ports {port}-{port + tries - 1} are all in use; "
                     "pick another with: make start ARGS=\"--port 7900\"")


def serve(cfg, open_browser=True, autostart=True):
    dash = cfg["dashboard"]
    bind, port = dash.get("bind", "127.0.0.1"), int(dash.get("port", 7780))
    if running_dashboard(port):
        # A second copy would fight the first over the rover; use the one that's running.
        url = f"http://localhost:{port}"
        print(f"billee-dash: the dashboard is already running at {url} (in another terminal); "
              "opening it.\n  To restart it, press Ctrl-C in that terminal (or find it with: "
              f"lsof -nP -iTCP:{port} -sTCP:LISTEN), then make start again.")
        if open_browser:
            open_url(url)
        return None
    cmd = Commander(cfg)
    server = bind_server(cmd, bind, port)
    server.daemon_threads = True
    if server.server_address[1] != port:
        print(f"billee-dash: port {port} is used by another program; "
              f"using {server.server_address[1]} instead.")

    def interrupt(*_):
        raise KeyboardInterrupt
    # Also when started in the background (SIGINT ignored there) or stopped with SIGTERM.
    signal.signal(signal.SIGINT, interrupt)
    signal.signal(signal.SIGTERM, interrupt)
    url = f"http://localhost:{server.server_address[1]}"
    print(SPLASH)
    print(f"  Dashboard     {url}")
    print(f"  Rover         {cfg['rover'].get('user') or '?'}@{cfg['rover'].get('host')}"
          f"  (repo {cfg['rover'].get('repo')})")
    print(f"  Ground repo   {cfg['ground']['repo']}"
          + ("" if cfg["ground"]["enabled"] else "  (no ground container: rover only)"))
    print("  Ctrl-C stops the dashboard and what it started on this machine;"
          " the rover keeps running.\n", flush=True)
    cmd.note(f"dashboard up at {url}")
    cmd.start()
    startup = cfg.get("startup", {})
    if autostart and startup.get("start_containers", True):
        cmd.bring_up()
    if open_browser:
        open_url(url)
        if startup.get("open_rcm_gds", True):
            cmd.open_link("rcm_gds")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        signal.signal(signal.SIGINT, signal.SIG_DFL)  # a second Ctrl-C quits at once
        try:
            print("\nstopping: Ctrl-C to everything the dashboard started on the ground station "
                  "(Ctrl-C again to quit now)", flush=True)
        except OSError:
            pass
        cmd.ground_agent.stop_all()
        for _ in range(60):
            if not any(p["state"] in ("running", "stopping") for p in cmd.ground_agent.proc_list()):
                break
            time.sleep(0.25)
        cmd.rover_link.close()
    return cmd
