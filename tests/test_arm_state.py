"""The dashboard's Teleop · Arm line: arm_joy_teleop log lines -> selected joint state."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from billee_dash.commander import Output, arm_jog_update, arm_teleop_update  # noqa: E402

PFX = "[arm_joy_teleop.py-1] \x1b[0m[INFO] [1795333349.687107859] [arm_joy_teleop]: "


class TestArmState(unittest.TestCase):
    def test_lines(self):
        arm = {}
        arm_teleop_update(arm, PFX + "selected [4/6] joint_arm_4 (roboclaw) pos +0.000 rad, limits [-6.28, 6.28]")
        self.assertEqual((arm["joint"], arm["index"], arm["count"], arm["driver"], arm["pos"]),
                         ("joint_arm_4", 4, 6, "roboclaw", "+0.000"))
        arm_teleop_update(arm, PFX + "jogging joint_arm_4 from +0.000 rad")
        self.assertTrue(arm["jogging"])
        arm_teleop_update(arm, PFX + "joint_arm_4 stopped at +0.120 rad")
        self.assertEqual((arm["jogging"], arm["pos"]), (False, "+0.120"))
        arm_teleop_update(arm, PFX + "solenoid ON")
        self.assertTrue(arm["solenoid"])
        arm_teleop_update(arm, PFX + "drive deadman held: arm locked out until LT is released")
        self.assertTrue(arm["locked"])
        arm_teleop_update(arm, PFX + "selected [1/6] joint_arm_1 (pxx) pos ? rad, limits [-6.28, 6.28]")
        self.assertEqual((arm["joint"], arm["pos"]), ("joint_arm_1", "?"))

    def test_sync_modes(self):
        arm = {}
        arm_teleop_update(arm, PFX + "sync ON pitch: joint_arm_4 + joint_arm_5 move together, same direction: the end joint goes up / down; A: roll")
        self.assertEqual(arm["sync"], "pitch")
        arm_teleop_update(arm, PFX + "selected [S/6] joint_arm_4+joint_arm_5 (pitch) pos +0.000/+0.000 rad, synced: joint_arm_4 x+1, joint_arm_5 x+1")
        self.assertEqual((arm["joint"], arm["sync"], arm["pos"], arm["index"]),
                         ("joint_arm_4+joint_arm_5", "pitch", "+0.000/+0.000", None))
        arm_teleop_update(arm, PFX + "jogging joint_arm_4+joint_arm_5 from +0.000/+0.000 rad")
        self.assertTrue(arm["jogging"])
        arm_teleop_update(arm, PFX + "selected [S/6] joint_arm_4+joint_arm_5 (roll) pos +1.000/+1.000 rad, synced: joint_arm_4 x+1, joint_arm_5 x-1")
        self.assertEqual(arm["sync"], "roll")
        arm_teleop_update(arm, PFX + "sync off")
        self.assertFalse(arm["sync"])
        arm_teleop_update(arm, PFX + "selected [1/6] joint_arm_1 (pxx) pos +0.000 rad, limits [-6.28, 6.28]")
        self.assertEqual((arm["sync"], arm["index"]), (False, 1))

    def test_only_the_arm_teleop_counts(self):
        out = Output()
        out.add("rover", "mode-rover", "selected [2/6] joint_arm_2 (pxx) pos +1.000 rad")
        self.assertEqual(out.arm, {})
        out.add("rover", "mode-arm-jog", "selected [2/6] joint_arm_2 (pxx) pos +1.000 rad")
        self.assertEqual(out.arm["joint"], "joint_arm_2")

    def test_lines_with_counts(self):
        # arm_joy_teleop appends the encoder counts after the rad position
        arm = {}
        arm_teleop_update(arm, PFX + "selected [2/6] joint_arm_2 (pxx) pos +0.512 rad (+4213760 counts), limits [-3.3, 0.17]")
        self.assertEqual((arm["joint"], arm["pos"]), ("joint_arm_2", "+0.512"))
        arm_teleop_update(arm, PFX + "jogging joint_arm_2 from +0.512 rad (+4213760 counts)")
        self.assertTrue(arm["jogging"])
        arm_teleop_update(arm, PFX + "joint_arm_2 stopped at +0.600 rad (+4938000 counts)")
        self.assertEqual((arm["jogging"], arm["pos"]), (False, "+0.600"))
        arm_teleop_update(arm, PFX + "selected [S/6] joint_arm_4+joint_arm_5 (pitch) pos +0.100/+0.100 rad (+9/+9 counts), synced: joint_arm_4 x+1, joint_arm_5 x+1")
        self.assertEqual((arm["sync"], arm["pos"]), ("pitch", "+0.100/+0.100"))

    def test_arm_jog_state_line(self):
        arm = {}
        line = ('[arm_joy_teleop.py-1] arm_jog {"jogging":true,"mode":"single","joints":'
                '[{"joint":"joint_arm_2","driver":"pxx","rad":0.512,"deg":29.34,"counts":4213760}]}')
        self.assertTrue(arm_jog_update(arm, line))
        self.assertEqual(arm["enc"], [{"joint": "joint_arm_2", "driver": "pxx", "rad": 0.512,
                                       "deg": 29.34, "counts": 4213760}])
        self.assertTrue(arm["jogging"])
        self.assertFalse(arm_jog_update(arm, "arm_jog {not json"))
        self.assertFalse(arm_jog_update(arm, PFX + "jogging joint_arm_2 from +0.512 rad"))

    def test_arm_jog_lines_are_state_not_output(self):
        out = Output()
        out.add("rover", "mode-arm-jog", '[arm_joy_teleop.py-1] arm_jog {"jogging":false,"joints":'
                '[{"joint":"joint_arm_4","driver":"roboclaw","rad":null,"deg":null,"counts":null}]}')
        self.assertEqual(out.seq, 0)
        self.assertEqual(out.arm["enc"][0]["joint"], "joint_arm_4")
        out.add("rover", "mode-rover", 'arm_jog {"joints":[]}')  # another process: just output
        self.assertEqual(out.seq, 1)
        self.assertEqual(out.arm["enc"][0]["joint"], "joint_arm_4")  # unchanged


if __name__ == "__main__":
    unittest.main()
