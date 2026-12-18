# BILLEE Dashboard

The easy way to operate the BILLEE rover: one web page on the ground station that replaces the
SSH sessions, dev-container terminals and `ros2 launch` commands. Pick a mode, press **Run**, and
the dashboard does the rest:
- starts the rover's and the ground station's dev containers;
- brings CAN up and clears ODESC faults;
- launches the rover and the ground station;
- opens the F´ GDS pages and Foxglove.

Everything both machines print is one click away.

It lives in [billee-software-2027](https://github.com/BILLEE-BroncoSTAR/billee-software-2027) as
the `BILLEE-dashboard-tool/` submodule.

## Quick start

On the ground station, from billee-software-2027's root:

```bash
make setup-dash
```

```bash
make start
```

`make setup-dash` asks for the **Jetson's IP address**, the SSH user (default `billee`) and the
repo paths on the rover, then sets up SSH and checks the rover (details in
[Setup](#setup-make-setup-dash)). Run both in a terminal on the ground station itself, not inside
a dev container: the dashboard starts the containers.

`make start` opens the dashboard at `http://localhost:7780` and the RCM GDS. Ctrl-C in that
terminal stops the dashboard and what it started on the ground station; the rover keeps running.

## Using it

- **State machine** (top): the rover state machine, live.
  - **Highlighting:** whichever mode runs lights up (blue while it starts, green running, amber if
    a process died), and so does the edge from Idle into it. Idle is lit when nothing runs.
  - **Devcontainers:** their boxes follow the real containers.
  - **Using it:** hover a state for its note, click one to select that mode (it doesn't run it),
    and collapse the strip from its header.
- **Modes** (left): pick one, check its settings, press **Run**. **Stop** shuts it down with
  Ctrl-C. Pressing **Run** on another mode while one is running offers to switch.
- **Settings** (middle): the common ones on the card, everything else under **Advanced**.
  **Commands** shows exactly what will run, and where.
- **Links** (top right): RCM GDS, Science GDS, Foxglove and the Astronaut page. The status pills
  next to them show what is reachable.
- **Systems** (right):
  - the rover link and the free RAM on each machine;
  - each dev container, with **Start**, **Stop all** and **Rebuild** ([below](#rebuild));
  - the GDS services, with **Restart**.
- **Build** (right): `pixi run build` in the rover's container, the ground's, or both
  ([below](#build)).
- **CAN** (right): every `can-up` and `can-clear-faults` command, per node ([below](#can-panel)).
- **Output** (bottom bar): the verbose terminal output of the **Rover**, the **Ground** station,
  the **Dashboard** itself (what it did and why), or **All** of it. Pick a process on the left to
  see only its output, or stop it. ROS log colours are kept.

## Modes

The modes follow the rover state machine. Each starts from sensible defaults that you can change
before **Run**. The commands are the ones in billee-software-2027's `docs/running.md`.

| Mode | Rover | Ground station | Opens |
|---|---|---|---|
| **Teleop · Drive** | `can-up` → `can-clear-faults` → `rover.launch.py mode:=real camera:=cloud` (ZED video + point cloud) | `ground_station.launch.py use_sim_time:=false view:=cloud` | Foxglove |
| **Teleop · Arm** | Drive (real or sim), + `arm_bringup arm.launch.py` (real, mock or off) + `arm_teleop.launch.py joy:=false` (option), + the arm's TF (`arm_tf:=`) | Drive's | Foxglove |
| **Teleop · Science** | Drive without the ZED 2i (`camera:=none`) | `view:=drivetrain` | Foxglove, Science GDS |
| Autonomous | TODO | | |
| **Astronaut** | hotspot up → astronaut server → stream watcher, + Drive (option) | Drive's (option) | Astronaut page, Foxglove |
| Sim · Ground station only | nothing | `sim_gz.launch.py foxglove:=true` | Foxglove (local) |
| Bench test · Jetson only | `can-up` → `can-clear-faults` → `onboard_test.launch.py` | nothing | |
| Arm · RoboClaw setup | `roboclaw_setup.py` on the rover host (no ROS): jog one RoboClaw motor, set zero / min / max, save to EEPROM ([below](#arm--roboclaw-setup)) | nothing | |

The settings cover every argument in `running.md`:
- **drivetrain:** real ODESCs, or Gazebo on the Jetson (`xvfb-run -a vglrun -d egl`);
- **ZED:** Off, Video, Video + point cloud, Video + point cloud + OpenPose, or Video + OpenPose
  (`camera:=none|video|cloud|both|openpose`). The video shows the skeletons when OpenPose runs;
- **gamepad:** where it's read ([below](#gamepad));
- **CAN:** `can_interface`, `fault_policy`, `gear_ratio`, `vio`, `odom_tf`, `arm_camera`;
- **Arm marker detection:** ArUco only, ArUco + keyboard, or None (`arm_keyboard:=`, `arm_aruco:=`);
- **Keyboard marker ids** and **ArUco dictionary:** the URC markers on the day (`keyboard_ids:=`,
  `aruco_dictionary:=`, [below](#urc-markers-dictionary-keyboard-ids-sizes));
- **ArUco marker sizes:** the printed markers' sizes in mm (`marker_size:=`, `marker_sizes:=`,
  [below](#aruco-marker-sizes));
- **ground station:** the RViz `view`, `fixed_frame`, RViz and Foxglove-bridge toggles;
- **extra:** free `name:=value` arguments for either side.

Values are checked before they reach a command line, so nothing typed in the page can inject
shell syntax.

**Run order:**
1. the rover link, then the dev containers the mode needs;
2. the CAN or astronaut steps (a failed `can-up` or hotspot stops the run);
3. the rover launch, then 5 s later the ground launch;
4. the links.

### Arm · RoboClaw setup

Sets each RoboClaw motor's home (zero) and its soft limits (MinPos / MaxPos) from the dashboard,
with no Motion Studio. Stop Teleop · Arm first: this mode opens the RoboClaws' USB ports itself
(`billee_dash/roboclaw_setup.py`, run on the rover host with its python3: pyserial + PyYAML, no
ROS). The motors are the `control: position` RoboClaw joints of `arm_axes.yaml` (axis 4, axis 5,
the gripper); the solenoid isn't one.

- **One motor at a time.** The panel's banner shows the selected motor (and the header a
  *RoboClaw setup* pill); it turns orange while jogging. Pick another with the dropdown or the
  gamepad's **X / B** (LT released). Switching stops every channel and drops unsaved edits.
- **Jog:** hold **LT** and push the **left stick**: duty on the selected channel only, with no
  position limits. Full stick = the **Jog limit** slider: axes 4 and 5 up to 30 % of full PWM,
  the gripper up to 10 %; each starts at its top and the slider lowers it. Release LT, or lose the gamepad
  stream for 0.3 s, and it is 0.
- **Zero here:** sets the encoder count to 0 where the motor is. It isn't saved: a quadrature
  count is 0 at every power-up anyway, so 0 is "where the arm was at power-up". Power the arm on
  at its home pose, or re-zero it here before Teleop · Arm.
- **Set min here / Set max here** (or type them, **Use these**), then **Save to EEPROM**: writes
  that motor's MinPos / MaxPos with its position PID gains unchanged, then stores the unit's
  settings (command 94). The unit resets, which stops both its motors for a moment and zeroes
  both counts, so the tool reads both counts first and puts them back. It refuses to save a
  range that doesn't contain the motor's count (Teleop · Arm would disable it) or a motor whose
  position P is 0 (untuned).
- Teleop · Arm reads these at start: it clamps every target into MinPos / MaxPos and leaves out
  a motor whose count is outside them.

Commands go over the gamepad tunnel (`POST /api/rcsetup` → the relay port, 8771); its state
comes back as `rc_setup {json}` lines (`GET /api/rcsetup`).

### Teleop · Arm: real or sim

**Drivetrain** picks the real ODESCs or Gazebo on the Jetson, and **Arm** picks what drives the arm.
Each combination works:

| Drivetrain | Arm | Runs on the rover |
|---|---|---|
| Real | Real (default) | `can-up can2` + `can3`, `rover.launch.py mode:=real arm_tf:=arm`, `arm.launch.py`, the jog teleop |
| Sim | Mock | `rover.launch.py mode:=sim arm_tf:=arm` in Gazebo, `arm.launch.py can_interface:=mock roboclaw_port:=mock`, the jog teleop: no CAN, and jogging moves the arm model and the RealSense on it |
| Sim | Off | `rover.launch.py mode:=sim arm_tf:=zero`: the arm model with every joint at 0, e.g. a RealSense on a testbed Jetson |
| Sim | Real | `can-up can3` only, the real arm next to the simulated drivetrain |

**Arm TF** (Advanced) is `rover.launch.py arm_tf:=`, the arm's URDF with the RealSense on its end
effector, which places the ArUco markers and the keyboard relative to `base_link`
(billee-software-2027's `docs/arm-camera.md`). **Follow the arm** (default) means `arm` when
`arm.launch.py` runs (real or mock) and `zero` when it's off. **Joints held at 0** is refused next to
an arm driver, because both would publish `/arm/joint_states`. The arm RealSense starts whenever one
is plugged in (**Arm RealSense**), in either drivetrain mode, with the ArUco and keyboard nodes.
**Arm marker detection** (on the card) picks which of them run: **ArUco only**
(`arm_keyboard:=false`), **ArUco + keyboard** (default), or **None** (`arm_aruco:=false`): just the
camera and its video, which frees the Jetson's CPU when the arm only picks things up. Foxglove then
shows the video without marker outlines.

**The arm line** (above the cards, while Teleop · Arm runs with the jog teleop) shows the joint the
gamepad has selected (X / B, or axes 4 + 5 together with A) and, live while you jog it, its position
in rad and degrees and its **encoder count**: the P17/P20's own count (6064h, 65536 per motor turn,
× the reduction) or the RoboClaw's (absolute since it powered up or was zeroed in Arm · RoboClaw
setup). The jog teleop prints these as `arm_jog {json}` lines whenever they change; the commander
keeps them as state (`GET /api/arm`, polled 4 times a second) and out of the output pane. The same
values are on `/arm/jog_status` for Foxglove.

Foxglove opens on the rover's bridge in both modes, with the `rover_arm.json` layout
([Foxglove layouts](#foxglove-layouts)): the camera feed with the keyboard's keys drawn over it,
and the arm model with the RealSense on the rover, the ArUco markers and the keyboard in 3D. In
sim, the arm's TF and the ArUco and keyboard nodes run on Gazebo's clock like the rest of the
rover (the RealSense and the arm driver stay on the wall clock and are restamped), so the arm and
the markers show in `odom` as well as `base_link`. The arm's TF needs `/arm/joint_states`: with
**Arm** Mock or Real, `arm_bringup` must be built on the rover (`pixi run build --packages-up-to
arm_bringup`), or the arm, the camera and the markers have nowhere to attach.

#### URC markers: dictionary, keyboard ids, sizes

URC 2027 (rules 1.d, 1.e.xii) uses ArUco **4x4_50** for every marker: 2 × 2 cm on the keyboard's
four corners (a Redragon K552, mounted upright), 1 × 1 cm on the key and keyhole, 20 cm faces on the
AR posts. The sizes include the one-cell white border, so the black squares are 15 mm, 7.5 mm and
15 cm. The rules don't publish the ids. The rover needs 3 of the keyboard's 4 markers in view to
place it (~0.5 m away at 640×480); closer in, it keeps that pose.

- **Keyboard marker ids** (on the Teleop · Arm card): the four ids read off the keyboard's markers
  on the day, bottom left, top left, bottom right, top right (`keyboard_ids:=3,7,21,40`). Empty =
  the rover's `keyboard_layout.yaml`: **2 1 3 4**, our keyboard (top left 1, top right 4, bottom
  left 2, bottom right 3). The field's help shows the corners. A wrong order fits the keyboard
  rotated or mirrored. Only passed with ArUco + keyboard detection.
- **ArUco dictionary** (Advanced): 4x4_50 (default, URC) or 5x5_50 for older test prints
  (`aruco_dictionary:=DICT_5X5_50`).

#### ArUco marker sizes

**ArUco marker sizes (mm)** (Advanced, every mode with the arm RealSense) sets the printed side of
the markers' black square, as measured with a ruler, without editing the rover's config files:

| Value | Passes to `rover.launch.py` | Means |
|---|---|---|
| *(empty, default)* | nothing | the rover's `config/aruco.yaml` and `keyboard_layout.yaml`: every marker 15 mm (URC 2027's 2 × 2 cm keyboard markers) |
| `16` | `marker_size:=0.016` | every marker without a size of its own is 16 mm |
| `5:7.5` | `marker_sizes:=5:0.0075` | marker 5 (e.g. a 1 × 1 cm key/keyhole marker) is 7.5 mm |
| `15 5-6:7.5, 7:100` | `marker_size:=0.015 marker_sizes:=5-6:0.0075,7:0.1` | both; `id:mm` and `first-last:mm` entries, spaces or commas |

The per-id sizes reach both the ArUco node and the keyboard node, which fits the keyboard with the
same sizes; ids not named keep the size their config gives them. Sizes are 5-1000 mm, ids 0-49.
A wrong size moves the markers' PnP distance and gets the keyboard fit rejected ("reprojection
error" in `keyboard_node`'s status line).

### Mode light

The rover's blink(1) USB LED shows the state (billee-software-2027's `status_light` package):

| State | Light |
|---|---|
| Idle (nothing running) | yellow, slowly pulsing |
| Teleop · Drive, Arm, Science | solid blue |
| Autonomous, Astronaut | solid red |
| the autonomous mode reached its goal (for later) | flashing green |

- **Teleop and Astronaut:** each mode passes its colour to the rover launch
  (`rover.launch.py status_light:=teleop`). Astronaut without driving runs the light node itself.
- **Idle:** while nothing runs, the dashboard keeps the idle light going on the rover
  (`status_light.idle`), and stops it before a mode starts.
- **Setting:** **Mode light** turns the light off for one mode.
- **State machine:** the dot in each state shows that state's light colour.

### Astronaut

Runs billee-hardware-2027's astronaut-streamer on the Jetson host, in `~/billee-hardware-2027`
(`rover.hardware_repo`):
1. **Hotspot:** `sudo bash astronaut-streamer/jetson/hotspot.sh up` (or `start`, the saved one).
2. **Server:** `sudo systemctl restart astronaut-mediamtx astronaut-web`.
3. **The Pi** joins the hotspot and starts streaming by itself. A watcher in the Rover output
   reports when it does: the Pi's address, signal and temperature, and the feed going LIVE.
4. Opens the astronaut page (`https://<jetson>:8443`, with talk-back).

**Drive the rover too** (on by default) runs Teleop · Drive alongside it. **Stop** leaves the
server and hotspot running (they also start at boot) unless **Stop server + hotspot on Stop** is
on.

The streamer must be installed on the Jetson once, with its hotspot password: see
astronaut-streamer's `docs/RUN_GUIDE.md` (`make astronaut jetson`).

## Links

Every page the dashboard opens uses the **Jetson IP address entered in `make setup-dash`**.
Enter `192.168.4.97` and the dashboard opens:

| Link | Address | Opened |
|---|---|---|
| RCM GDS | `http://192.168.4.97:5000` | once, at `make start` |
| Science GDS | `http://192.168.4.97:5001` | with Teleop · Science |
| Foxglove | `ws://192.168.4.97:8765` (the rover's bridge) | with every mode |
| Astronaut | `https://192.168.4.97:8443` | with Astronaut |

Run `make setup-dash` again to change the address; every link follows.

Foxglove uses the desktop app if it's installed (a `foxglove://` link), otherwise
app.foxglove.dev (`foxglove.open_with`).

### Foxglove layouts

There are two layouts, in billee-software-2027's `ros2_ws/src/chassis_bringup/foxglove/`, and the
dashboard opens the one for the mode:

| Layout | Opened by | Shows |
|---|---|---|
| `rover.json` | Teleop · Drive, Teleop · Science, Autonomous, Astronaut, Sim | the five CSI cameras, the ZED 2i, the GPS map, and the rover on its own in 3D |
| `rover_arm.json` | Teleop · Arm | all of `rover.json`, plus the arm RealSense feed with the ArUco markers and the keyboard drawn over it, and the arm with the RealSense, the markers and the keyboard in 3D |

Foxglove only selects a layout from a link by its **layoutId**, the ID of a layout saved in your
Foxglove account; it can't open a file from a link. Once:
1. In Foxglove, **Layouts → Import from file**: `rover.json`, then `rover_arm.json`.
2. Copy each one's ID: in app.foxglove.dev, select the layout in the **Layouts** menu; the ID is
   the `layoutId=` in the address bar.
3. `make setup-dash` asks for both (or set `foxglove.layouts.rover` / `.arm` in
   `config/local.json`).

Until both are set, the links open Foxglove on its last layout and the dashboard's log says which
ID is missing. The page's **opens** line shows the layout a mode will open.

## Gamepad

**Gamepad on** picks where the controller is read. Hold **RT** (right trigger) to drive and **LT** to jog the arm in every case
(`teleop/config/joystick.yaml`):

| Setting | Reads it | Use when |
|---|---|---|
| **Ground station** | `joy_node` in the ground station's x86 container | the normal setup |
| **This browser** | the dashboard page (Gamepad API: Xbox or PS5, USB or Bluetooth) | the computer running the dashboard has no ground-station container, or `joy_node` can't see the pad |
| **Rover (bench)** | `joy_node` on the Jetson | bench testing with the pad plugged into the Jetson |

**This browser** streams the pad's state at 20 Hz through the dashboard's SSH tunnel to
[`joy_relay.py`](billee_dash/joy_relay.py) on the rover. The relay publishes `/joy` for the usual
`joy_tank_drive`. The mode card shows the pad, both sticks and the LT / RT deadmen live. Press any button once
after plugging it in: browsers only show a gamepad after that.

It stops on its own:
- the page stops sending when its tab is hidden or the pad disconnects;
- the relay publishes a zero `/joy` (deadman released) 0.3 s after input stops;
- `diff_drive_controller` stops the wheels 0.25 s after its last command, whatever happens (a
  dropped link, a crashed browser).

## Build

The **Build** card runs `pixi run build` (`colcon build --symlink-install` over `ros2_ws/src`)
in the dev containers, as you would in a `pixi shell`:

| Button | Runs |
|---|---|
| **Rover** | `pixi run -e l4t build --parallel-workers 2 --executor sequential` in the l4t container (the low-RAM flags from `running.md`, `rover.build_args`) |
| **Ground** | `pixi run -e default build` in the x86 container (`ground.build_args`) |
| **Both** | both at once |

- **Packages:** names separated by spaces or commas build only those
  (`--packages-select`). **with their dependencies** builds what they need too
  (`--packages-up-to`). Empty builds the whole workspace.
- **Container:** a stopped container is started first.
- **Progress:** the card shows each side's command and how its last build ended. The output is
  under Output (process **pixi run build**), where **Stop** cancels it.
- **While a mode runs:** the dashboard asks first. The new build replaces files the running nodes
  use: run the mode again to load it. Launches always go through `pixi run`, so they pick up a
  new build without `source install/local_setup.bash`.

### Rebuild

**Rebuild** on a container's row is VS Code's **Rebuild Container**:
`devcontainer up --remove-existing-container`, on the machine that has the container.
1. It Ctrl-Cs what the dashboard runs in the container.
2. It builds the image again from the container's `devcontainer.json`. Docker's cache keeps the
   slow layers, so OpenPose isn't recompiled unless an early layer changed.
3. It creates a new container and runs its lifecycle commands (`postStartCommand`, `pixi install`).
4. With **Then build the workspace** ticked (the default), it runs `pixi run build` over the whole
   workspace once the rebuild succeeded, the same as the Build panel with no packages (the
   machine's `build_args` included). Steps 1-3 don't compile `ros2_ws`, so without the build,
   code pulled since the last build isn't installed: a launch that uses a new node dies with
   `executable '…' not found`.

- **What stays:** the workspace is the repo, mounted into the container, so `ros2_ws/build`,
  `install` and `.pixi` stay.
- **What stops:** a VS Code window attached to the container disconnects.
- **Not while a mode runs:** stop the mode first.
- **The CLI:** it needs the devcontainer CLI on that machine. `make setup-dash` installs it on
  both (step 6).

## CAN panel

Every command of `tooling/can-up` and `tooling/can-clear-faults`, run on the Jetson host:

| Button | Runs |
|---|---|
| Up / Status / Down | `tooling/can-up <iface> [bitrate]`, `can-up status <iface>`, `can-up down <iface>` (`vcan0` creates a virtual bus) |
| Read errors | `can-clear-faults --iface <iface> [--nodes …] --status` |
| Clear faults | `can-clear-faults --iface <iface> [--nodes …]` |
| Clear + reboot stuck | `… --reboot` (reboots boards whose error a clear can't fix) |
| Reboot | `… --force-reboot` (reboots the selected boards, or all; asks first) |

Pick nodes with the chips (named from `ros2_ws/src/odesc/config/node_map.yaml`); none selected
means every wheel node.

## Setup (`make setup-dash`)

[`scripts/setup.sh`](scripts/setup.sh), run on the ground station host (not in a container). It
is safe to run again at any time:
1. installs `python3`, `ssh`, `curl` and `xdg-utils` if missing, and checks Docker access;
2. asks for the Jetson's IP address, the SSH user (default `billee`), and the billee-software-2027 and
   billee-hardware-2027 paths on the rover, and saves them in `config/local.json`;
3. makes an SSH key if you have none and copies it to the rover (you type the password once);
4. checks the rover:
   - python3, docker, the repo and `can-up`;
   - the l4t container and the GDS services;
   - the astronaut-streamer and its services;
5. offers `/etc/sudoers.d/billee-dash` on the rover, checked with `visudo -c`. Without a password
   it only allows:
   - `ip` and `modprobe vcan` (for `can-up`);
   - the astronaut `hotspot.sh up|start|stop`;
   - start, stop and restart of the GDS and astronaut units.

   The hotspot script lives in your home directory, so this lets your user run that script as
   root. That is fine on the team's Jetson, but it's worth knowing;
6. installs the devcontainer CLI, on the ground station and on the rover, for
   [Rebuild](#rebuild) and to create a container that was never built:
   - **Ground station:** with npm, into `~/.billee-dash/tools` (needs Node 20+).
   - **Rover:** gets a copy of it. If the Jetson has no Node 20+, the ground station downloads
     Node 24 from nodejs.org, checks its SHA-256 and unpacks it into `~/.billee-dash/tools/node`
     on the rover. The Jetson needs no internet for this.

Non-interactive: `YES=1 ROVER_HOST=192.168.4.97 make setup-dash` (`ROVER_USER=` for a user other
than `billee`).

**Which computer.** The ground station is the x86 Linux machine with the ground-station dev
container, and the dashboard runs the ground side (RViz, the gamepad, a local Foxglove bridge)
there. Any other computer with Python 3 and `ssh` can run the dashboard without a ground-station
container: every mode then runs on the rover only, and the gamepad is read by the browser.
- **macOS:** the dashboard switches to this by itself, with no Docker needed.
- **Any other machine:** set `ground.mode` to `none`.

## Configuration

`config/dashboard.json` holds the defaults. `config/local.json` (written by setup, not in git)
overrides any of them:

| Key | Default | |
|---|---|---|
| `rover.host` / `rover.user` | `10.110.0.230` / (setup) | the Jetson; every link uses this address |
| `rover.repo` / `rover.hardware_repo` | `~/billee-software-2027` / `~/billee-hardware-2027` | on the Jetson host |
| `rover.devcontainer` / `ground.devcontainer` | `.devcontainer/l4t/…`, `.devcontainer/devcontainer.json` | which container |
| `*.container_name` | empty | use a fixed container name instead of the labels |
| `rover.services` | `billee-lan-gds` (RCM), `billee-scm-lan-gds` (Science) | the GDS units shown under Systems, and named in the sudo rule |
| `rover.build_args` / `ground.build_args` | `--parallel-workers 2 --executor sequential` / empty | extra colcon flags for **Build** |
| `rover.joy_relay_port` | `8771` | the gamepad relay on the rover (reached through the SSH tunnel) |
| `ground.mode` | `auto` | `container` (runs the ground side here), `none` (rover only); `auto` = `none` on macOS |
| `links.*` | `http://{rover}:5000`, `:5001`, `ws://{rover}:8765`, `https://{rover}:8443` | `{rover}` is `rover.host` |
| `astronaut.web_port` | `8080` | the astronaut server's status API, on the Jetson |
| `foxglove.open_with` | `auto` | `desktop`, `web` or `auto` |
| `status_light.idle` | `true` | show Idle on the rover's blink(1) (slow yellow pulse) while nothing runs |
| `startup.open_rcm_gds` / `startup.start_containers` | `true` | at `make start` |
| `mode.ground_delay_s` | `5` | wait between the rover and ground launches |

Options: `make start ARGS="--help"`, e.g. `make start ARGS="--no-browser --port 7781"`
(`--no-browser`, `--port`, `--no-autostart`, `--config extra.json`).

## How it works

```
 Ground station                                         Rover (Jetson)
 ┌──────────────────────────────────────┐   SSH         ┌──────────────────────────────────┐
 │ browser ── commander (billee-dash)   │══ tunnel ════▶│ agent.py (listener, host)        │
 │              │ in-process agent      │               │   ├─ host: can-up, clear-faults, │
 │              ├─ docker exec ────────▶│ x86 container │   │   astronaut, GDS services    │
 │              │   pixi -e default     │               │   └─ docker exec ─▶ l4t container│
 │              └─ opens GDS, Foxglove  │               │        pixi -e l4t  ros2 launch  │
 └──────────────────────────────────────┘               └──────────────────────────────────┘
```

- **One dashboard, two roles.** The commander (this repo, on the ground station) serves the page
  and decides what to run. The listener, [`billee_dash/agent.py`](billee_dash/agent.py), runs the
  commands. On the ground station it runs inside the commander. On the rover the commander uploads
  it over SSH on connect and starts it, so there is nothing to install or keep in sync there.
- **The same steps you'd type.** A ROS launch runs as
  `docker exec <devcontainer> bash -c "cd ros2_ws && pixi run -e l4t ros2 launch …"`, which is
  what SSH-ing in, opening the dev container, `pixi shell -e l4t` and launching would do.
- **Dev containers.** The dashboard finds them by the labels VS Code puts on them, starts them
  with `docker start` and runs their `postStartCommand`, as **Reopen in Container** does.
- **Radio-link safe.**
  - The rover's agent and its processes keep running when the link drops. Their output is
    buffered there and fetched on reconnect.
  - Ctrl-C on the dashboard stops what it started on the ground station only.
  - A restarted dashboard picks up the mode still running on the rover.
- **Stop is Ctrl-C.** Each process runs in its own process group. Stop sends SIGINT to the whole
  group (so `ros2 launch` shuts its nodes down cleanly), then SIGTERM after 10 s and SIGKILL after
  15 s. **Nothing outlives its command:** whenever a command ends (stopped, finished or crashed),
  whatever is still in its group gets SIGINT, SIGTERM, SIGKILL, 10 s apart, and the process
  shows *stopping* until then (output: `[agent] left running after the command exited, sending
  SIGINT: 1 realsense2_camera_node ...`). Before this, a `ros2 launch` that died first left its
  nodes running with no parent: a second RealSense driver and set of camera encoders under the
  next run, which took every NVENC channel.
- **Standard library only.** Python 3.8+, `ssh` and `docker`; no pip packages and no web CDNs, so
  it works offline in the field.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `make setup-dash`: "This is a dev container" | Run it in a terminal on the ground station itself, not in a dev container (a prompt like `ros_user@rover:/workspaces/…` is the rover's container). |
| `make start`: "the dashboard is already running" | One is already open from another terminal: it opens that one. To restart it, Ctrl-C in that terminal (`lsof -nP -iTCP:7780 -sTCP:LISTEN` finds it). |
| Rover link `down: Permission denied` | `make setup-dash` (copies your SSH key). |
| Rover link `down: No route to host` | The rover is off or the radio link is down. It reconnects by itself. |
| `can-up` or the hotspot: `a password is required` | Install the sudo rule: `make setup-dash`, step 5. |
| Astronaut: `astronaut-streamer is not set up` | On the Jetson, in `~/billee-hardware-2027`: `make rover`, then `make astronaut jetson`. |
| Astronaut: `HOTSPOT_PSK is empty` | Set the hotspot password in `astronaut-streamer/config/astronaut.local.env` on the Jetson. |
| Astronaut page warns about the certificate | It's the Jetson's own; accept it once (needed for talk-back). |
| Container `missing` | Build it once in VS Code (**Reopen in Container**), or install the devcontainer CLI in setup. |
| Docker `permission denied` | `sudo usermod -aG docker $USER`, then log out and in (on that machine). |
| Foxglove opens the web app instead of the desktop app | Install the desktop app, or set `foxglove.open_with` to `desktop`. The web app can't reach `ws://` addresses on the LAN in every browser. |
| Leftover ROS processes after the dashboard was killed | **Systems → Stop all** on that container. |
| A GDS service: `no such unit on the rover` | `rover.services` names a unit the Jetson doesn't have. List them on the Jetson with `systemctl list-units '*gds*'`, set `rover.services` in `config/local.json`, then `make setup-dash` (step 5 updates the sudo rule). |
| GDS **Restart**: `a password is required` | The sudo rule names other units: `make setup-dash`, step 5. |
| **Rebuild**: `needs the devcontainer CLI` | `make setup-dash`, step 6. |
| Gamepad box says "No gamepad" | Press a button on it: browsers hide a pad until then. |
| Gamepad box says "gamepad relay not reachable" | The relay is still starting, or it died: see Rover output, process **gamepad relay**. |

## Development

```bash
python3 -m unittest discover -s tests       # = make test-dash in billee-software-2027
./billee-dash --rover-local --no-browser    # "rover" agent in-process, no SSH (testing)
```

The rover's agent logs to `~/.billee-dash/agent.log` on the Jetson.
