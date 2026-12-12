"""Operating modes: what each one runs on the rover and the ground station.

Every mode is a state of the rover state machine (docs: README.md). A mode has a set of options
with defaults; the dashboard shows them, the operator may change them, and `build()` turns them
into the commands from billee-software-2027/docs/running.md:

    rover  (l4t container,  pixi -e l4t)     ros2 launch chassis_bringup rover.launch.py ...
    ground (x86 container,  pixi -e default) ros2 launch chassis_bringup ground_station.launch.py ...

Values are checked against each option's type and pattern before they reach a command line, so
nothing typed in the page can inject shell syntax.
"""

import re

# --------------------------------------------------------------------------- options
# side: which machine the option affects (shown in the page as a tag).
# basic: shown on the mode card; the rest sit under "Advanced".
OPTIONS = {
    "drivetrain": {
        "label": "Drivetrain", "side": "rover", "type": "select", "basic": True,
        "choices": [["real", "Real (ODESCs on CAN)"], ["sim", "Sim (Gazebo on the Jetson)"]],
        "default": "real",
        "help": "rover.launch.py mode:=. Sim runs Gazebo headless (xvfb-run + vglrun).",
    },
    "camera": {
        "label": "ZED 2i", "side": "rover", "type": "select", "basic": True,
        "choices": [["none", "Off"], ["video", "Video"], ["cloud", "Video + point cloud"],
                    ["both", "Video + point cloud + OpenPose"],
                    ["openpose", "Video + OpenPose"]],
        "default": "none",
        "help": "rover.launch.py camera:=video|cloud|both|openpose. The video "
                "(/zed/image/compressed) shows the skeletons when OpenPose runs. OpenPose needs "
                "~3 GB free RAM on the Jetson.",
    },
    "gamepad": {
        "label": "Gamepad on", "side": "both", "type": "select", "basic": True,
        "choices": [["ground", "Ground station"], ["browser", "This browser"],
                    ["rover", "Rover (bench)"]],
        "default": "ground",
        "help": "Where the gamepad is read. Ground station: joy_node in the x86 container. "
                "This browser: the dashboard page reads it (works on a Mac, no container) and "
                "sends it to the rover. Rover: plugged into the Jetson. Teleop runs on exactly "
                "one machine, or every command is sent twice.",
    },
    "can_up": {
        "label": "Bring CAN up first", "side": "rover", "type": "bool", "default": True,
        "help": ("Before launching, switches on the drivetrain's CAN bus on the Jetson "
                 "(tooling/can-up <CAN interface>) at the wheel motor controllers' bitrate "
                 "(500 kbit/s on can2). Without it the rover can't talk to the ODESC boards "
                 "and the drivetrain won't start.\n\n"
                 "Leave it on. It does nothing if the bus is already up, and nothing with the "
                 "Sim drivetrain (no CAN). In Teleop · Arm with a real arm it also brings up "
                 "the arm's bus (1 Mbit/s)."),
    },
    "clear_faults": {
        "label": "Clear ODESC faults first", "side": "rover", "type": "bool", "default": True,
        "help": ("After CAN is up, sends every wheel's ODESC motor controller a Clear Errors "
                 "command (tooling/can-clear-faults). A wheel that faulted last time "
                 "(over-current, lost heartbeat...) stays faulted and won't drive until its "
                 "error is cleared.\n\n"
                 "It only clears error bits: it doesn't arm or move a motor. An error that "
                 "comes straight back (e.g. brake resistor disarmed) needs the board "
                 "rebooted: the CAN panel's Clear + reboot stuck. Real drivetrain only."),
    },
    "can_interface": {
        "label": "CAN interface", "side": "rover", "type": "text", "default": "can2",
        "pattern": r"v?can[0-9]{1,2}", "placeholder": "can2",
        "help": ("The Linux CAN interface the drivetrain's ODESC boards are on "
                 "(rover.launch.py can_interface:=). Normally can2: tooling/can-pin pins the "
                 "drivetrain's USB-CAN adapter to that name by its serial number, so it can't "
                 "swap with the arm's (can3).\n\n"
                 "vcan0 = a virtual bus, to test without motors (with the ODESC emulator). "
                 "Real drivetrain only."),
    },
    "fault_policy": {
        "label": "Wheel fault policy", "side": "rover", "type": "select",
        "choices": [["warn", "Warn, keep driving"], ["fault", "Stop the drivetrain"]],
        "default": "warn",
        "help": ("What the drivetrain does when a wheel goes unhealthy: its ODESC stops "
                 "sending heartbeats (unplugged, no power), reports an axis error, or drops "
                 "out of closed-loop control.\n\n"
                 "Warn, keep driving (default): log it and keep going on the healthy wheels; "
                 "easiest for testing. Stop the drivetrain: stop every wheel, so a failed one "
                 "isn't dragged along; safer on a course. rover.launch.py fault_policy:=. "
                 "Real drivetrain only."),
    },
    "vio": {
        "label": "ZED VIO + EKF", "side": "rover", "type": "bool", "default": False,
        "help": ("Tracks the rover's position with the ZED 2i's visual-inertial odometry "
                 "(camera + IMU) as well as the wheels: an EKF fuses the two and publishes "
                 "the odom frame, steadier than the wheels alone when they slip.\n\n"
                 "Needs the ZED plugged into the Jetson. Turns Wheel-odometry TF off, since "
                 "only one source may publish odom. Real drivetrain only: the sim runs its "
                 "own estimator. rover.launch.py vio:=true."),
    },
    "odom_tf": {
        "label": "Wheel-odometry TF", "side": "rover", "type": "bool", "default": True,
        "help": ("Publishes the rover's position from wheel odometry as the odom -> "
                 "base_footprint transform. RViz and Foxglove use odom as the fixed \"world\" "
                 "frame: with this off and nothing else publishing odom, the 3D views can't "
                 "place the rover.\n\n"
                 "Leave it on. ZED VIO + EKF turns it off, because its EKF publishes odom "
                 "instead. rover.launch.py odom_tf:=. Real drivetrain only."),
    },
    "gear_ratio": {
        "label": "Gear ratio", "side": "rover", "type": "number", "default": 48.0,
        "min": 1, "max": 500,
        "help": ("Motor turns per wheel turn (48 on BILLEE's gearboxes). The drivetrain uses "
                 "it to turn wheel speeds into motor speeds, and motor encoder counts back "
                 "into distance travelled.\n\n"
                 "Change it only if the gearboxes change: a wrong value makes the rover drive "
                 "faster or slower than commanded, and its odometry wrong by the same factor. "
                 "rover.launch.py gear_ratio:=. Real drivetrain only."),
    },
    "arm_camera": {
        "label": "Arm RealSense", "side": "rover", "type": "select",
        "choices": [["auto", "If plugged in"], ["true", "Always"], ["false", "Never"]],
        "default": "auto",
        "help": ("The Intel RealSense D435i on the arm's end effector, with ArUco marker and "
                 "keyboard detection (topics /arm_cam/...).\n\n"
                 "If plugged in (default): start it when a RealSense is on USB at launch. "
                 "Always: start it anyway; the driver waits and connects when the camera is "
                 "plugged in. Never: don't start it, which saves CPU and USB bandwidth. "
                 "rover.launch.py arm_camera:=."),
    },
    "arm_detection": {
        "label": "Arm marker detection", "side": "rover", "type": "select",
        "choices": [["aruco", "ArUco only"], ["aruco_keyboard", "ArUco + keyboard"],
                    ["none", "None (camera only)"]],
        "default": "aruco_keyboard",
        "help": ("What the arm's RealSense looks for. The camera and its video in Foxglove run "
                 "either way.\n\n"
                 "ArUco only: the markers (/arm_cam/aruco/*), no keyboard. ArUco + keyboard "
                 "(default): the markers and the keyboard's pose and keys from its four markers "
                 "(/arm_cam/keyboard/*). None: just the camera, no detection, which frees the "
                 "Jetson's CPU when the arm only picks things up; Foxglove then shows the video "
                 "without marker outlines.\n\n"
                 "rover.launch.py arm_aruco:= / arm_keyboard:=."),
    },
    "aruco_dictionary": {
        "label": "ArUco dictionary", "side": "rover", "type": "select",
        "choices": [["DICT_4X4_50", "4x4_50 (URC 2027)"],
                    ["DICT_5X5_50", "5x5_50 (our older test prints)"]],
        "default": "DICT_4X4_50",
        "help": ("The ArUco library the arm camera looks for. URC 2027 uses 4x4_50 for every "
                 "marker: the keyboard's, the key and keyhole's, and the AR posts (rules 1.d, "
                 "1.e.xii). A marker from another library is simply not seen.\n\n"
                 "5x5_50 only for markers printed before the switch to the URC library. "
                 "rover.launch.py aruco_dictionary:=."),
    },
    "keyboard_ids": {
        "label": "Keyboard marker ids", "side": "rover", "type": "text", "default": "",
        "pattern": r"(?:\d{1,2}(?:[\s,]+\d{1,2}){3})?",
        "placeholder": "2 1 3 4",
        # shown under the field: the default's corners at a glance
        "note": "order: bottom-left, top-left, bottom-right, top-right\n"
                "default 2 1 3 4 = top-left 1 · top-right 4 · bottom-left 2 · bottom-right 3",
        "help": ("The ids of the four ArUco markers on the keyboard's corners, in this order: "
                 "bottom left, top left, bottom right, top right (the keyboard is mounted "
                 "upright; bottom = the space bar's side, top = the F keys). URC doesn't "
                 "publish them in advance: read them off the markers on the day (the ArUco "
                 "overlay in Foxglove shows each marker's id).\n\n"
                 "Empty (default) = 2 1 3 4, our keyboard (the rover's keyboard_layout.yaml):\n"
                 "    top left 1      top right 4\n"
                 "    bottom left 2   bottom right 3\n"
                 "Wrong order = the keyboard is fitted rotated or mirrored and every key is "
                 "off. rover.launch.py keyboard_ids:=."),
    },
    "aruco_sizes": {
        "label": "ArUco marker sizes (mm)", "side": "rover", "type": "text", "default": "",
        "pattern": r"(?:{t}(?:[\s,]+{t})*)?".format(t=r"(?:\d{1,4}(?:-\d{1,4})?:)?\d+(?:\.\d+)?"),
        "placeholder": "15 5:7.5",
        "help": ("The printed size of the ArUco markers, in mm: the side of the black square "
                 "measured with a ruler, without the white border. The camera needs it for a "
                 "marker's orientation, and for its distance when depth isn't available. A "
                 "wrong size gives wrong distances, and the keyboard fit is rejected.\n\n"
                 "A number sets every marker (16). id:mm or first-last:mm sets some ids, "
                 "e.g. the key and keyhole markers once you know their ids (5:7.5). Combine "
                 "them with spaces: 15 5:7.5.\n\n"
                 "URC 2027 (rules 1.d): the sizes include the one-cell white border, so the "
                 "keyboard's 2 x 2 cm markers are a 15 mm black square and the key and "
                 "keyhole's 1 x 1 cm are 7.5 mm.\n\n"
                 "Empty (default) = the rover's config files: every marker 15 mm. "
                 "rover.launch.py marker_size:= / marker_sizes:=."),
    },
    "rover_extra": {
        "label": "Extra rover args", "side": "rover", "type": "args", "default": "",
        "placeholder": "name:=value ...",
        "help": ("Extra name:=value arguments added to the end of the rover's launch command "
                 "(ros2 launch chassis_bringup rover.launch.py ...), for a launch argument "
                 "this page has no setting for.\n\n"
                 "Separate them with spaces. Letters, digits and . , : / + @ % = - _ only. "
                 "Open Commands below to see the full command."),
    },
    "view": {
        "label": "RViz layout", "side": "ground", "type": "select",
        "choices": [["auto", "Match the ZED"], ["drivetrain", "Drivetrain"], ["video", "Video"],
                    ["cloud", "Point cloud"], ["openpose", "OpenPose"], ["both", "Both"]],
        "default": "auto",
        "help": ("Which RViz layout the ground station opens. Match the ZED (default) follows "
                 "the ZED 2i setting: Drivetrain when it's Off or Video, Point cloud, "
                 "OpenPose, or Both.\n\n"
                 "Every layout shows the rover, the five cameras, the arm and its markers; "
                 "they differ in the ZED displays (point cloud, skeletons). "
                 "ground_station.launch.py view:=."),
    },
    "rviz": {
        "label": "RViz on the ground station", "side": "ground", "type": "bool", "default": True,
        "help": ("Opens RViz on the ground station (the x86 computer) with the RViz layout "
                 "above.\n\n"
                 "Turn it off to use only Foxglove, or to save the ground station's CPU and "
                 "GPU. ground_station.launch.py rviz:=."),
    },
    "ground_foxglove": {
        "label": "Ground Foxglove bridge", "side": "ground", "type": "bool", "default": True,
        "help": ("Also runs a Foxglove bridge on the ground station, at ws://localhost:8765. "
                 "It serves the topics the ground station receives from the rover over ROS, "
                 "for a Foxglove connected to this computer.\n\n"
                 "The dashboard opens Foxglove on the rover's own bridge (ws://<rover>:8765) "
                 "either way, so you only need this to connect to localhost. Off saves a "
                 "little CPU. ground_station.launch.py foxglove:=."),
    },
    "fixed_frame": {
        "label": "Fixed frame", "side": "ground", "type": "select",
        "choices": [["odom", "odom"], ["base_link", "base_link (ride along)"]],
        "default": "odom",
        "help": ("The frame RViz draws everything in. odom (default): the world stays still "
                 "and the rover drives across the grid, so you see where it went. base_link "
                 "(ride along): the view moves with the rover, which stays in the middle "
                 "while the world slides past; handy to watch the arm and its camera up "
                 "close.\n\n"
                 "odom needs something publishing it: Wheel-odometry TF, ZED VIO + EKF, or "
                 "the sim. ground_station.launch.py fixed_frame:=."),
    },
    "ground_extra": {
        "label": "Extra ground args", "side": "ground", "type": "args", "default": "",
        "placeholder": "name:=value ...",
        "help": ("Extra name:=value arguments added to the end of the ground station's launch "
                 "command (ros2 launch chassis_bringup ground_station.launch.py ...; "
                 "sim_gz.launch.py in Sim · Ground station), for a launch argument this page "
                 "has no setting for.\n\n"
                 "Separate them with spaces. Letters, digits and . , : / + @ % = - _ only."),
    },
    "status_light": {
        "label": "Mode light (blink(1))", "side": "rover", "type": "bool", "default": True,
        "help": ("The blink(1) USB LED on the rover shows its mode to people nearby: solid "
                 "blue in the Teleop modes, solid red in Autonomous and Astronaut. While "
                 "nothing runs, the dashboard shows Idle as a slow yellow pulse.\n\n"
                 "Turn it off if the LED isn't plugged in, or to leave it as it is. "
                 "rover.launch.py status_light:= (package status_light)."),
    },
    # Astronaut
    "astro_drive": {
        "label": "Drive the rover too", "side": "rover", "type": "bool", "basic": True,
        "default": True,
        "help": "Also run Teleop · Drive (CAN, rover.launch.py, gamepad) with the stream.",
    },
    "hotspot": {
        "label": "Hotspot", "side": "rover", "type": "select", "basic": True,
        "choices": [["up", "Recreate (hotspot.sh up)"], ["start", "Start the saved one"]],
        "default": "up",
        "help": "astronaut-streamer/jetson/hotspot.sh on the Jetson. up recreates it from "
                "config/astronaut.env (+ astronaut.local.env for the password).",
    },
    "astro_stop": {
        "label": "Stop server + hotspot on Stop", "side": "rover", "type": "bool", "default": False,
        "help": ("What the Stop button does to the astronaut setup on the Jetson.\n\n"
                 "Off (default): Stop ends the rover launch but leaves the astronaut web "
                 "server, the video server (MediaMTX) and the Wi-Fi hotspot running. They "
                 "start at boot anyway, and the Pi stays connected. On: Stop also stops "
                 "astronaut-web and astronaut-mediamtx and takes the hotspot down, e.g. when "
                 "you're done with the astronaut stream."),
    },
    # Teleop-Arm
    "arm_hw": {
        "label": "Arm (arm.launch.py)", "side": "rover", "type": "select", "basic": True,
        "choices": [["real", "Real (P17/P20 on CAN, RoboClaws)"],
                    ["mock", "Mock (no arm hardware)"], ["off", "Off"]],
        "default": "real",
        "help": "ros2 launch arm_bringup arm.launch.py on the rover. Real: the P17/P20 drives "
                "over CAN and the RoboClaws over USB. Mock: can_interface:=mock "
                "roboclaw_port:=mock, the same controllers on simulated joints, so the jog "
                "teleop moves the arm model (and the RealSense on it) in Foxglove: a testbed "
                "Jetson or the sim. Off: no arm driver.",
    },
    "arm_tf": {
        "label": "Arm TF (camera on the rover)", "side": "rover", "type": "select",
        "choices": [["auto", "Follow the arm"], ["arm", "Arm joint angles"],
                    ["zero", "Joints held at 0"], ["false", "Off"]],
        "default": "auto",
        "help": ("Places the arm, and the RealSense on its end effector, on the rover (the "
                 "arm's URDF, rover.launch.py arm_tf:=). This is what lets ArUco markers and "
                 "the keyboard be given relative to the rover, and the arm show up in "
                 "Foxglove and RViz.\n\n"
                 "Follow the arm (default): the arm's joint angles when Arm is Real or Mock, "
                 "every joint at 0 when Arm is Off (e.g. a RealSense on a testbed). Arm joint "
                 "angles: always from the arm driver. Joints held at 0: the arm frozen in its "
                 "zero pose; not with an arm driver running, since both would publish "
                 "/arm/joint_states. Off: no arm model; markers stay relative to the camera "
                 "only."),
    },
    "arm_deadzone": {
        "label": "Arm stick deadzone", "side": "rover", "type": "range", "default": 0.1,
        "min": 0.0, "max": 0.5, "step": 0.01,
        "help": ("How far the stick can move from centre before the arm jog reacts, as a "
                 "fraction of full travel (0.10 = the first 10 % is ignored). Sticks rarely "
                 "rest exactly at centre, and without a deadzone a joint would creep with the "
                 "stick let go.\n\n"
                 "Raise it if a joint creeps, lower it for finer control. "
                 "arm_teleop.launch.py deadzone:=. Change it live while running: ros2 param "
                 "set /arm_joy_teleop deadzone 0.2"),
    },
    "arm_can_interface": {
        "label": "Arm CAN interface", "side": "rover", "type": "text", "default": "can3",
        "pattern": r"v?can[0-9]{1,2}", "placeholder": "can3",
        "help": ("The CAN interface the arm's P17/P20 joint drives are on (arm.launch.py "
                 "can_interface:=). Normally can3: tooling/can-pin pins the arm's USB-CAN "
                 "adapter to that name by its serial number. It must differ from the "
                 "drivetrain's (can2).\n\n"
                 "With Bring CAN up first it's switched on too, at 1 Mbit/s. Only used with "
                 "Arm: Real."),
    },
    "arm_jog": {
        "label": "Arm jog teleop", "side": "rover", "type": "bool", "basic": True,
        "default": True,
        "help": "ros2 launch arm_bringup arm_teleop.launch.py joy:=false on the rover, next to "
                "the arm driver, reading the same gamepad (/joy from wherever Gamepad on puts "
                "it). Hold LT to jog, X / B for the next / previous joint, A to move axes 4 + 5 together (pitch, then roll), LT + Y for the solenoid.",
    },
    # Ground-station sim
    "gui": {
        "label": "Gazebo window", "side": "ground", "type": "bool", "basic": True, "default": True,
        "help": "sim_gz.launch.py gui:=.",
    },
    "navigation": {
        "label": "EKF + Nav2", "side": "ground", "type": "bool", "default": True,
        "help": ("Runs the sim's position estimate (a synthetic ZED VIO and an EKF) and "
                 "Nav2's planner and controller. The EKF is the only source of the odom frame "
                 "in the sim, so RViz and Foxglove need it to place the rover in the world.\n\n"
                 "Turn it off only to save CPU when you just want to drive in Gazebo; the 3D "
                 "views then have no odom frame. sim_gz.launch.py navigation:=."),
    },
    "odesc_shadow": {
        "label": "ODESC shadow on vcan0", "side": "ground", "type": "bool", "default": False,
        "help": ("Also runs the real ODESC drivetrain driver against a virtual CAN bus "
                 "(vcan0), fed the same drive commands as Gazebo. Gazebo still moves the "
                 "rover; this exercises the CAN messages the real rover would send, to test "
                 "the driver without motors.\n\n"
                 "Create vcan0 on this computer first: tooling/can-up vcan0. sim_gz.launch.py "
                 "odesc_shadow:=true."),
    },
    "bench_rviz": {
        "label": "RViz on the Jetson", "side": "rover", "type": "bool", "default": True,
        "help": ("Bench test: opens RViz on the Jetson itself, which needs a monitor plugged "
                 "into the Jetson.\n\n"
                 "Turn it off on a Jetson without a screen. onboard_test.launch.py rviz:=."),
    },
}

DRIVE_OPTIONS = ["drivetrain", "camera", "gamepad", "can_up", "clear_faults", "can_interface",
                 "fault_policy", "vio", "odom_tf", "gear_ratio", "arm_camera", "arm_detection",
                 "keyboard_ids", "aruco_dictionary", "aruco_sizes",
                 "status_light", "rover_extra", "view", "rviz", "ground_foxglove", "fixed_frame",
                 "ground_extra"]

# The blink(1) mode light per state (status_light package in billee-software-2027): Teleop modes
# solid blue, Autonomous and Astronaut solid red. Idle (yellow pulse) is the dashboard's
# IDLE_LIGHT, shown while nothing runs; "arrived" (flashing green) is for the autonomous mode to
# publish on /status_light/pattern when it reaches its goal.
MODE_LIGHT = {"teleop-drive": "teleop", "teleop-arm": "teleop", "teleop-science": "teleop",
              "autonomous": "autonomous", "astronaut": "autonomous"}
IDLE_LIGHT = {"id": "status-light-idle", "label": "mode light (idle)", "where": "container",
              "ros": True, "cmd": "ros2 run status_light status_light --ros-args -p pattern:=idle"}


def light_step(pattern):
    """The light on its own, for a mode that runs no rover.launch.py."""
    return {"id": "mode-light", "label": f"mode light ({pattern})", "where": "container",
            "ros": True,
            "cmd": f"ros2 run status_light status_light --ros-args -p pattern:={pattern}"}

# --------------------------------------------------------------------------- modes
MODES = [
    {
        "id": "teleop-drive", "group": "mission", "title": "Teleop · Drive", "short": "Drive",
        "summary": "5 cameras · ZED 2i video + point cloud · Xbox drives the rover",
        "options": DRIVE_OPTIONS, "defaults": {"camera": "cloud"},
        "links": ["foxglove"],
    },
    {
        "id": "teleop-arm", "group": "mission", "title": "Teleop · Arm", "short": "Arm",
        "summary": "Teleop · Drive plus the arm. Xbox mode toggle (drive / arm)",
        "options": ["arm_hw", "arm_can_interface", "arm_jog", "arm_deadzone", "arm_tf"]
                   + DRIVE_OPTIONS,
        "defaults": {"camera": "cloud"},
        # On the card here (set on the day); under Advanced in the other modes.
        "basic": ["arm_detection", "keyboard_ids"],
        "links": ["foxglove"], "foxglove_layout": "arm",
        "todo": "Xbox drive/arm toggle and motion planning are not built yet.",
    },
    {
        "id": "teleop-science", "group": "mission", "title": "Teleop · Science", "short": "Science",
        "summary": "Teleop · Drive without the ZED 2i · opens the Science GDS",
        "options": DRIVE_OPTIONS, "defaults": {"camera": "none"},
        "links": ["foxglove", "scm_gds"],
    },
    {
        "id": "autonomous", "group": "mission", "title": "Autonomous", "short": "Auto",
        "summary": "Autonomous navigation", "options": [], "links": ["foxglove"],
        "todo": "Not defined yet.", "disabled": True,
    },
    {
        "id": "astronaut", "group": "mission", "title": "Astronaut", "short": "Astro",
        "summary": "Jetson hotspot + astronaut server; the Pi joins and streams by itself",
        "options": ["astro_drive", "hotspot", "astro_stop"] + DRIVE_OPTIONS,
        "defaults": {"camera": "none"},
        "links": ["astronaut", "foxglove"],
    },
    {
        "id": "sim-ground", "group": "test", "title": "Sim · Ground station only", "short": "Sim",
        "summary": "Gazebo, rover and teleop on this machine. No Jetson needed",
        "options": ["gui", "navigation", "rviz", "odesc_shadow", "ground_extra"],
        "defaults": {"rviz": False}, "links": ["foxglove_local"],
    },
    {
        "id": "bench", "group": "test", "title": "Bench test · Jetson only", "short": "Bench",
        "summary": "Drivetrain, teleop and RViz all on the Jetson (gamepad + monitor on it)",
        "options": ["can_up", "clear_faults", "can_interface", "fault_policy", "gear_ratio",
                    "bench_rviz", "rover_extra"],
        "links": [],
    },
    {
        "id": "arm-setup", "group": "test", "title": "Arm · RoboClaw setup", "short": "RC setup",
        "summary": "Pick one RoboClaw motor, jog it by PWM (LT + left stick, up to 30 %), set its "
                   "zero / min / max, save them to its EEPROM",
        "options": [], "links": [],
    },
]

MODE_BY_ID = {m["id"]: m for m in MODES}

# The two Foxglove layouts (billee-software-2027 ros2_ws/src/chassis_bringup/foxglove/): the rover
# on its own for every mode, the rover with the arm and its RealSense for Teleop · Arm (a mode's
# "foxglove_layout"). The dashboard opens the one a mode names by its Foxglove layoutId
# (config foxglove.layouts), once it's imported into Foxglove.
FOXGLOVE_LAYOUTS = {"rover": "rover.json", "arm": "rover_arm.json"}

ARGS_RE = re.compile(r"^(\s*[A-Za-z_][A-Za-z0-9_]*:=[A-Za-z0-9_.,:/+@%=-]+)*\s*$")
LAUNCH_DEFAULTS = {  # rover.launch.py defaults: only differing values are passed
    "can_interface": "can2", "fault_policy": "warn", "odom_tf": True, "gear_ratio": 48.0,
    "arm_camera": "auto", "vio": False,
}


class OptionError(ValueError):
    pass


def defaults(mode):
    out = {}
    for key in mode["options"]:
        out[key] = mode.get("defaults", {}).get(key, OPTIONS[key]["default"])
    return out


def validate(mode, values):
    """Merge the submitted values over the defaults; raise OptionError on a bad value."""
    out = defaults(mode)
    for key, raw in (values or {}).items():
        if key not in out:
            continue  # options of another mode: ignore
        spec = OPTIONS[key]
        kind = spec["type"]
        if key == "arm_hw" and str(raw).lower() in ("true", "false"):
            # saved (page, API) when arm_hw was a checkbox, before real / mock / off
            raw = "real" if str(raw).lower() == "true" else "off"
        if kind == "bool":
            if isinstance(raw, str):
                raw = raw.lower() in ("1", "true", "yes", "on")
            out[key] = bool(raw)
        elif kind == "select":
            allowed = [c[0] for c in spec["choices"]]
            if str(raw) not in allowed:
                raise OptionError(f"{spec['label']}: '{raw}' is not one of {', '.join(allowed)}")
            out[key] = str(raw)
        elif kind in ("number", "range"):
            try:
                num = float(raw)
            except (TypeError, ValueError):
                raise OptionError(f"{spec['label']}: '{raw}' is not a number")
            if not spec.get("min", float("-inf")) <= num <= spec.get("max", float("inf")):
                raise OptionError(f"{spec['label']}: {num} is out of range")
            out[key] = num
        elif kind == "text":
            text = str(raw).strip()
            if not re.fullmatch(spec["pattern"], text):
                raise OptionError(f"{spec['label']}: '{text}' is not valid (e.g. {spec['placeholder']})")
            if key == "aruco_sizes":
                text = " ".join(text.replace(",", " ").split())
                parse_aruco_sizes(text)  # ranges and sizes, beyond what the pattern checks
            elif key == "keyboard_ids":
                text = " ".join(str(i) for i in parse_keyboard_ids(text))
            out[key] = text
        elif kind == "args":
            text = " ".join(str(raw).split())
            if not ARGS_RE.match(text):
                raise OptionError(f"{spec['label']}: use name:=value pairs separated by spaces "
                                  "(letters, digits and . , : / + @ % = - _ only)")
            out[key] = text
    return out


def _b(v):
    return "true" if v else "false"


def _fmt_num(v):
    return str(int(v)) if float(v).is_integer() else str(v)


JOY_RELAY_PORT = 8771
NO_GROUND_MSG = "needs the x86 ground-station container, which this machine doesn't use"


RC_AXES = "ros2_ws/src/arm_bringup/config/arm_axes.yaml"  # in the rover's repo (the step's cwd)


def joy_steps(port=JOY_RELAY_PORT):
    """Rover processes for "Gamepad on: This browser": the relay that turns the dashboard's
    gamepad stream into /joy, and the same tank-drive node teleop.launch.py runs."""
    return [
        {"id": "mode-joy-relay", "label": "gamepad relay", "where": "container", "ros": True,
         "prep": 'mkdir -p /tmp/billee-dash && printf "%s" "$BILLEE_JOY_RELAY" > '
                 '/tmp/billee-dash/joy_relay.py',
         "embed": "joy_relay.py", "embed_env": "BILLEE_JOY_RELAY",
         "cmd": f"python3 -u /tmp/billee-dash/joy_relay.py {int(port)}"},
        {"id": "mode-joy-teleop", "label": "joy_tank_drive", "where": "container", "ros": True,
         "cmd": "ros2 run teleop joy_tank_drive --ros-args --params-file "
                "src/teleop/config/joystick.yaml "
                "-r /cmd_vel:=/diff_drive_controller/cmd_vel_unstamped"},
    ]


ARUCO_MM = (5.0, 1000.0)  # a marker's printed side the arm camera can plausibly use, mm
ARUCO_MAX_ID = 49         # DICT_4X4_50 (URC) and DICT_5X5_50 have ids 0-49


def parse_keyboard_ids(text):
    """"3, 7 12 20" -> [3, 7, 12, 20]: the keyboard's four marker ids, or [] for the layout's.
    Raises OptionError."""
    label = OPTIONS["keyboard_ids"]["label"]
    tokens = str(text or "").replace(",", " ").split()
    if not tokens:
        return []
    try:
        ids = [int(t) for t in tokens]
    except ValueError:
        raise OptionError(f"{label}: '{text}' is not four ids, e.g. 2 1 3 4")
    if len(ids) != 4:
        raise OptionError(f"{label}: {len(ids)} ids; give all four (bottom left, top left, "
                          "bottom right, top right)")
    if len(set(ids)) != 4:
        raise OptionError(f"{label}: {' '.join(tokens)}: each id must be different")
    if not all(0 <= i <= ARUCO_MAX_ID for i in ids):
        raise OptionError(f"{label}: ids are 0-{ARUCO_MAX_ID} (4x4_50)")
    return ids


def parse_aruco_sizes(text):
    """"50 10-13:30" -> (50.0, [(10, 13, 30.0)]): the size of every marker (or None) and the
    sizes of id ranges, in mm. Raises OptionError."""
    label = OPTIONS["aruco_sizes"]["label"]
    default, ranges = None, []
    for token in str(text or "").replace(",", " ").split():
        ids, _, mm = token.rpartition(":")
        try:
            mm = float(mm)
            first, _, last = ids.partition("-")
            first, last = (int(first), int(last or first)) if ids else (None, None)
        except ValueError:
            raise OptionError(f"{label}: '{token}' is not mm, id:mm or first-last:mm")
        if not ARUCO_MM[0] <= mm <= ARUCO_MM[1]:
            raise OptionError(f"{label}: {token}: {mm:g} mm is out of range "
                              f"({ARUCO_MM[0]:g}-{ARUCO_MM[1]:g} mm)")
        if first is None:
            if default is not None:
                raise OptionError(f"{label}: one size for every marker ({default:g} and "
                                  f"{mm:g}); give the others as id:mm")
            default = mm
        elif not 0 <= first <= last <= ARUCO_MAX_ID:
            raise OptionError(f"{label}: {token}: ids are 0-{ARUCO_MAX_ID}, first <= last")
        else:
            ranges.append((first, last, mm))
    return default, ranges


def aruco_size_args(text):
    """rover.launch.py marker_size:= (m) and marker_sizes:= ("10-13:0.03,7:0.1") for the arm
    camera's ArUco and keyboard nodes; [] = the rover's config files."""
    default, ranges = parse_aruco_sizes(text)
    args = []
    if default is not None:
        args.append(f"marker_size:={default / 1000:g}")
    if ranges:
        items = [(f"{a}" if a == b else f"{a}-{b}") + f":{mm / 1000:g}" for a, b, mm in ranges]
        args.append("marker_sizes:=" + ",".join(items))
    return args


def arm_tf_arg(o):
    """rover.launch.py arm_tf:= for Teleop · Arm: who publishes /arm/joint_states."""
    if o.get("arm_tf", "auto") != "auto":
        return o["arm_tf"]
    return "zero" if o.get("arm_hw", "real") == "off" else "arm"


def _drive(plan, o, real, iface, cfg, light=None):
    """rover.launch.py + ground_station.launch.py (+ the browser-gamepad relay)."""
    args = [f"mode:={o['drivetrain']}"]
    if o["camera"] != "none":
        args.append(f"camera:={o['camera']}")
    if real:
        if iface != LAUNCH_DEFAULTS["can_interface"]:
            args.append(f"can_interface:={iface}")
        if o["fault_policy"] != LAUNCH_DEFAULTS["fault_policy"]:
            args.append(f"fault_policy:={o['fault_policy']}")
        if float(o["gear_ratio"]) != LAUNCH_DEFAULTS["gear_ratio"]:
            args.append(f"gear_ratio:={_fmt_num(o['gear_ratio'])}")
        if o["vio"]:
            args.append("vio:=true")
        if not o["odom_tf"] and not o["vio"]:
            args.append("odom_tf:=false")
    if o["arm_camera"] != LAUNCH_DEFAULTS["arm_camera"]:
        args.append(f"arm_camera:={o['arm_camera']}")
    detection = o.get("arm_detection", "aruco_keyboard")
    if o["arm_camera"] != "false":
        if detection == "none":
            args.append("arm_aruco:=false")
        else:
            if detection == "aruco":
                args.append("arm_keyboard:=false")
            dictionary = o.get("aruco_dictionary", OPTIONS["aruco_dictionary"]["default"])
            if dictionary != OPTIONS["aruco_dictionary"]["default"]:
                args.append(f"aruco_dictionary:={dictionary}")
            args += aruco_size_args(o.get("aruco_sizes", ""))
            ids = parse_keyboard_ids(o.get("keyboard_ids", ""))
            if ids and detection == "aruco_keyboard":
                args.append("keyboard_ids:=" + ",".join(str(i) for i in ids))
    if "arm_tf" in o:  # Teleop · Arm: always explicit (rover.launch.py's auto can't see the arm)
        args.append(f"arm_tf:={arm_tf_arg(o)}")
    else:  # every other mode: no arm model, so the arm doesn't show in RViz / Foxglove
        args.append("arm_tf:=false")
    if o["gamepad"] == "rover":
        args.append("joy_control:=true")
    if light:
        args.append(f"status_light:={light}")
    if o["rover_extra"]:
        args.append(o["rover_extra"])
    prefix = "" if real else "xvfb-run -a vglrun -d egl "
    plan["rover"].append({
        "id": "mode-rover", "label": "rover.launch.py", "where": "container", "ros": True,
        "cmd": f"{prefix}ros2 launch chassis_bringup rover.launch.py {' '.join(args)}"})
    if o["gamepad"] == "browser":
        port = (cfg or {}).get("rover", {}).get("joy_relay_port", JOY_RELAY_PORT)
        plan["rover"] += joy_steps(port)
        plan["gamepad"] = True

    view = o["view"] if o["view"] != "auto" else (
        o["camera"] if o["camera"] != "none" else "drivetrain")
    gargs = [f"use_sim_time:={_b(not real)}", f"view:={view}"]
    if o["fixed_frame"] != "odom":
        gargs.append(f"fixed_frame:={o['fixed_frame']}")
    if not o["rviz"]:
        gargs.append("rviz:=false")
    if not o["ground_foxglove"]:
        gargs.append("foxglove:=false")
    if o["gamepad"] != "ground":
        gargs.append("joystick:=false")
    if o["ground_extra"]:
        gargs.append(o["ground_extra"])
    plan["ground"].append({
        "id": "mode-ground", "label": "ground_station.launch.py", "where": "container",
        "ros": True,
        "cmd": f"ros2 launch chassis_bringup ground_station.launch.py {' '.join(gargs)}"})



def build(mode_id, values, cfg=None, ground=True):
    """-> {"mode", "options", "pre": [step], "rover": [proc], "ground": [proc], "links": [...]}.

    A step/proc is {"id", "label", "cmd", "where": "host"|"container", "ros": bool}.
    "ros" commands run through pixi in the container's ros2_ws.
    ground=False: this machine has no ground-station container (e.g. a Mac): nothing runs
    on the ground side, and the gamepad comes from the browser."""
    mode = MODE_BY_ID.get(mode_id)
    if mode is None:
        raise OptionError(f"unknown mode {mode_id!r}")
    if mode.get("disabled"):
        raise OptionError(f"{mode['title']} is not available yet: {mode.get('todo', '')}")
    if not ground and mode_id == "sim-ground":
        raise OptionError(f"{mode['title']} {NO_GROUND_MSG}")
    o = validate(mode, ground_defaults(mode, values) if not ground else values)
    if not ground and o.get("gamepad") == "ground":
        raise OptionError(f"Gamepad on: Ground station {NO_GROUND_MSG}. Pick This browser.")
    plan = {"mode": mode_id, "options": o, "pre": [], "rover": [], "ground": [], "post": [],
            "links": list(mode.get("links", [])),
            "foxglove_layout": mode.get("foxglove_layout", "rover")}

    real = o.get("drivetrain", "real") == "real"
    iface = o.get("can_interface", "can2")
    drive = mode_id in ("teleop-drive", "teleop-arm", "teleop-science") or \
        (mode_id == "astronaut" and o["astro_drive"])
    if (drive or mode_id == "bench") and real:
        if o.get("can_up"):
            plan["pre"].append(can_up_step(iface))
        if o.get("clear_faults"):
            plan["pre"].append(clear_faults_step(iface))
    if mode_id == "astronaut":
        plan["pre"] += astronaut_steps(o["hotspot"])
        port = (cfg or {}).get("astronaut", {}).get("web_port", 8080)
        plan["rover"].append({
            "id": "mode-astro-watch", "label": "astronaut stream", "where": "host",
            "cwd": "hardware_repo", "embed": "astro_watch.py", "embed_env": "BILLEE_ASTRO_WATCH",
            "show": f"(dashboard) astro_watch.py {int(port)}: reports the Pi and the feed",
            "cmd": f'exec python3 -u -c "$BILLEE_ASTRO_WATCH" {int(port)}'})
        if o["astro_stop"]:
            plan["post"] = astronaut_stop_steps()
        if not o["astro_drive"]:
            plan["links"] = ["astronaut"]

    light = MODE_LIGHT.get(mode_id) if o.get("status_light", True) else None
    if drive:
        _drive(plan, o, real, iface, cfg, light)
    elif light:  # no rover.launch.py to carry it (Astronaut without driving)
        plan["rover"].append(light_step(light))
    if mode_id == "teleop-arm":
        if o["arm_tf"] == "zero" and o["arm_hw"] != "off":
            raise OptionError("Arm TF: Joints held at 0 can't run with the arm driver (both "
                              "publish /arm/joint_states). Use Follow the arm, or Arm: Off")
        if o["arm_hw"] == "real":
            arm_iface = o.get("arm_can_interface", "can3")
            if arm_iface == iface:
                raise OptionError(f"Arm CAN interface: {arm_iface} is the drivetrain's bus; "
                                  "the arm needs its own (can3)")
            if o.get("can_up") and not arm_iface.startswith("vcan"):
                # can-up's own default bitrate for can3 is the arm's 1 Mbit/s.
                plan["pre"].append({**can_up_step(arm_iface), "id": "can-up-arm"})
            cmd = "ros2 launch arm_bringup arm.launch.py"
            if arm_iface != "can3":
                cmd += f" can_interface:={arm_iface}"
        elif o["arm_hw"] == "mock":
            cmd = "ros2 launch arm_bringup arm.launch.py can_interface:=mock roboclaw_port:=mock"
        if o["arm_hw"] != "off":
            plan["rover"].append({
                "id": "mode-arm", "label": "arm.launch.py", "where": "container", "ros": True,
                "cmd": cmd})
        if o["arm_jog"]:
            # On the rover: the teleop reads arm_axes.yaml and talks to the arm's /arm topics,
            # so it must match the rover's arm_bringup, not whatever the ground station has.
            cmd = "ros2 launch arm_bringup arm_teleop.launch.py joy:=false"
            deadzone = float(o.get("arm_deadzone", 0.1))
            if abs(deadzone - 0.1) > 1e-9:
                cmd += f" deadzone:={deadzone:.2f}"
            plan["rover"].append({
                "id": "mode-arm-jog", "label": "arm_teleop.launch.py", "where": "container",
                "ros": True, "cmd": cmd})

    if mode_id == "arm-setup":
        # On the rover host (pyserial, no ROS). It listens on the gamepad relay's port, so the
        # dashboard's gamepad stream and its setup commands (POST /api/rcsetup) both reach it.
        port = (cfg or {}).get("rover", {}).get("joy_relay_port", JOY_RELAY_PORT)
        plan["rover"].append({
            "id": "mode-rc-setup", "label": "RoboClaw setup", "where": "host",
            "embed": "roboclaw_setup.py", "embed_env": "BILLEE_RC_SETUP",
            "show": f"(dashboard) roboclaw_setup.py {int(port)} {RC_AXES}",
            "cmd": f'exec python3 -u -c "$BILLEE_RC_SETUP" {int(port)} {RC_AXES}'})
        plan["gamepad"] = True

    if mode_id == "sim-ground":
        args = ["foxglove:=true", f"gui:={_b(o['gui'])}", f"navigation:={_b(o['navigation'])}",
                f"rviz:={_b(o['rviz'])}"]
        if o["odesc_shadow"]:
            args.append("odesc_shadow:=true")
        if o["ground_extra"]:
            args.append(o["ground_extra"])
        plan["ground"].append({
            "id": "mode-ground", "label": "sim_gz.launch.py", "where": "container", "ros": True,
            "cmd": f"ros2 launch chassis_bringup sim_gz.launch.py {' '.join(args)}"})

    elif mode_id == "bench":
        args = []
        if iface != "can2":
            args.append(f"can_interface:={iface}")
        if o["fault_policy"] != "warn":
            args.append(f"fault_policy:={o['fault_policy']}")
        if float(o["gear_ratio"]) != 48.0:
            args.append(f"gear_ratio:={_fmt_num(o['gear_ratio'])}")
        if not o["bench_rviz"]:
            args.append("rviz:=false")
        if o["rover_extra"]:
            args.append(o["rover_extra"])
        plan["rover"].append({
            "id": "mode-rover", "label": "onboard_test.launch.py", "where": "container",
            "ros": True,
            "cmd": f"ros2 launch chassis_bringup onboard_test.launch.py {' '.join(args)}".strip()})
    if not ground:
        plan["ground"] = []
    return plan


# --------------------------------------------------------------------------- astronaut
# billee-hardware-2027's astronaut-streamer on the Jetson host (cwd: rover.hardware_repo). Its
# hotspot script and two systemd services are installed once with `make astronaut jetson`; the
# Pi then joins the hotspot and streams by itself. sudo runs without a password through the rule
# `make setup-dash` installs, which names the hotspot script by its absolute path ($(pwd -P)).
HOTSPOT_SH = '"$(pwd -P)/astronaut-streamer/jetson/hotspot.sh"'
ASTRO_UNITS = "astronaut-mediamtx astronaut-web"
_NO_ASTRO = ('{ echo "astronaut-streamer is not set up in $(pwd -P): in ~/billee-hardware-2027 run '
             'make rover, then make astronaut jetson"; exit 1; }')


def astronaut_steps(hotspot="up"):
    return [
        {"id": "astro-hotspot", "label": f"hotspot {hotspot}", "where": "host",
         "cwd": "hardware_repo", "fatal": True,
         "show": f"sudo bash astronaut-streamer/jetson/hotspot.sh {hotspot}",
         "cmd": f"[ -f astronaut-streamer/jetson/hotspot.sh ] || {_NO_ASTRO}; "
                f"sudo -n bash {HOTSPOT_SH} {hotspot} && bash {HOTSPOT_SH} status"},
        {"id": "astro-server", "label": "astronaut server", "where": "host",
         "cwd": "hardware_repo", "fatal": True,
         "show": f"sudo systemctl restart {ASTRO_UNITS}",
         "cmd": f"[ -f /etc/systemd/system/astronaut-web.service ] || {_NO_ASTRO}; "
                f"sudo -n systemctl restart {ASTRO_UNITS} && systemctl is-active {ASTRO_UNITS}"},
    ]


def astronaut_stop_steps():
    return [{"id": "astro-stop", "label": "stop astronaut server + hotspot", "where": "host",
             "cwd": "hardware_repo",
             "show": "sudo systemctl stop astronaut-web astronaut-mediamtx; "
                     "sudo bash astronaut-streamer/jetson/hotspot.sh stop",
             "cmd": f"sudo -n systemctl stop astronaut-web astronaut-mediamtx; "
                    f"sudo -n bash {HOTSPOT_SH} stop"}]


# --------------------------------------------------------------------------- CAN tools
def can_up_step(iface, bitrate=None):
    cmd = f"tooling/can-up {iface}" + (f" {int(bitrate)}" if bitrate else "")
    return {"id": "can-up", "label": f"can-up {iface}", "where": "host", "cmd": cmd,
            "ros": False, "fatal": True}


def clear_faults_step(iface, nodes=None, action="clear"):
    cmd = f"tooling/can-clear-faults --iface {iface}"
    if nodes:
        cmd += " --nodes " + ",".join(str(n) for n in nodes)
    flag = {"clear": "", "status": " --status", "reboot": " --reboot",
            "force-reboot": " --force-reboot"}[action]
    return {"id": "can-clear-faults", "label": f"can-clear-faults{flag}", "where": "host",
            "cmd": cmd + flag, "ros": False}


IFACE_RE = re.compile(r"v?can[0-9]{1,2}")


def can_command(action, iface="can2", bitrate=None, nodes=None):
    """A CAN tool command from the CAN panel. -> step dict (runs on the rover host)."""
    if not IFACE_RE.fullmatch(iface or ""):
        raise OptionError(f"bad CAN interface '{iface}'")
    if bitrate not in (None, ""):
        try:
            bitrate = int(bitrate)
        except (TypeError, ValueError):
            raise OptionError("bitrate must be a whole number")
        if not 10000 <= bitrate <= 1000000:
            raise OptionError("bitrate must be 10000-1000000")
    else:
        bitrate = None
    node_list = None
    if nodes:
        try:
            node_list = sorted({int(n) for n in nodes})
        except (TypeError, ValueError):
            raise OptionError("nodes must be numbers")
        if any(n < 0 or n > 63 for n in node_list):
            raise OptionError("node IDs are 0-63")
    if action == "up":
        return can_up_step(iface, bitrate)
    if action == "down":
        return {"id": "can-up", "label": f"can-up down {iface}", "where": "host",
                "cmd": f"tooling/can-up down {iface}", "ros": False}
    if action == "status":
        return {"id": "can-up", "label": f"can-up status {iface}", "where": "host",
                "cmd": f"tooling/can-up status {iface}", "ros": False}
    if action in ("clear", "fault-status", "reboot", "force-reboot"):
        return clear_faults_step(iface, node_list,
                                 "status" if action == "fault-status" else action)
    raise OptionError(f"unknown CAN action {action!r}")


# --------------------------------------------------------------------------- build
PKG_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


def build_step(packages="", deps=False, build_args=""):
    """`pixi run build` (colcon build --symlink-install over src/, ros2_ws/pixi.toml) in a dev
    container. packages: names separated by spaces or commas, none = the whole workspace;
    deps: --packages-up-to (with their dependencies) instead of --packages-select.
    build_args: extra colcon flags from the config (the Jetson's low-RAM ones)."""
    names = []
    for n in re.split(r"[\s,]+", str(packages or "").strip()):
        if not n:
            continue
        if not PKG_RE.fullmatch(n):
            raise OptionError(f"'{n}' is not a package name (letters, digits and _)")
        if n not in names:
            names.append(n)
    args = str(build_args or "").split()
    if names:
        args += ["--packages-up-to" if deps else "--packages-select"] + names
    label = "pixi run build" + (f" ({' '.join(names)})" if names else "")
    return {"id": "build", "label": label, "where": "container", "ros": True,
            "cmd": " ".join(["build"] + args)}


def ground_defaults(mode, values):
    """Without a ground container the gamepad defaults to the browser."""
    out = dict(values or {})
    if "gamepad" in mode["options"] and "gamepad" not in out:
        out["gamepad"] = "browser"
    return out


def catalog(ground=True):
    """What the page needs to draw the modes."""
    out = []
    for m in MODES:
        m = dict(m, values=defaults(m))
        if not ground:
            m["values"] = validate(m, ground_defaults(m, {})) if not m.get("disabled") else m["values"]
            if m["id"] == "sim-ground":
                m.update(disabled=True, todo=f"This mode {NO_GROUND_MSG}.")
        out.append(m)
    return {"options": OPTIONS, "modes": out, "ground": ground}
