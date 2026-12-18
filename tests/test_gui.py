"""Smoke tests for gui.py with simulated hardware.

Needs a display (skipped automatically on a headless machine). Settings.INI
is copied to a temp dir so the real file is never modified.
"""

import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import tkinter

import gui
from hardware import SimulatedHardware, PIN_UP, PIN_DOWN

SETTINGS = """[DEFAULT]
set_angle = 55.9
stop_offset = 1
offset_0 = 68.0
offset_1 = 700.0
offset_2 = 438.0
offset_3 = 1138.0
max_angle = 120
"""


class GuiTests(unittest.TestCase):
    # One Tk root for the whole class: gui.py creates widgets on the default
    # root, and repeatedly creating/destroying Tk() makes Tcl print errors.
    @classmethod
    def setUpClass(cls):
        try:
            cls.window = tkinter.Tk()
        except tkinter.TclError:
            raise unittest.SkipTest("no display available for tkinter")
        cls.window.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls.window.destroy()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = os.path.join(self.tmp, "Settings.INI")
        with open(self.cfg, "w") as f:
            f.write(SETTINGS)
        self._orig_config = gui.CONFIG
        gui.CONFIG = self.cfg
        self.hw = SimulatedHardware()
        self.gui = gui.GUI(self.window, hardware=self.hw)

    def tearDown(self):
        g = self.gui
        g.running = False
        g.run_bending = False
        self.window.after_cancel(g._after_id)
        for t in threading.enumerate():
            if t is not threading.current_thread() and t.daemon:
                t.join(timeout=2)
        g.hw.close()
        for child in self.window.winfo_children():
            child.destroy()
        gui.CONFIG = self._orig_config
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pump(self):
        self.gui.process_ui_queue()
        self.window.update()

    def text(self, item):
        return self.gui.canvas.itemcget(item, "text")

    def type_keys(self, keys):
        for k in keys:
            self.gui.add_digit(k)

    # ------------------------------------------------------------------
    def test_startup_loads_settings(self):
        self.assertEqual(self.gui.fl_set_angle, 55.9)
        self.assertEqual(self.gui.stop_offset, 68.0)
        self.assertEqual(self.text(self.gui.set_angle), "55.9°")
        self.assertEqual(self.text(self.gui.current_length), "68.0")

    def test_enter_new_angle_is_saved(self):
        self.type_keys(["9", "0", "Enter"])
        self.assertEqual(self.gui.fl_set_angle, 90.0)
        with open(self.cfg) as f:
            self.assertIn("set_angle = 90", f.read())

    def test_enter_with_empty_input_does_not_crash(self):
        self.gui.add_digit("Enter")
        self.assertEqual(self.gui.fl_set_angle, 55.9)

    def test_angle_above_max_rejected(self):
        self.type_keys(["1", "5", "0", "Enter"])
        self.assertEqual(self.gui.fl_set_angle, 55.9)
        self.assertEqual(self.text(self.gui.set_angle), "Error")

    def test_clear_key(self):
        self.type_keys(["4", "5", "C"])
        self.assertEqual(self.gui.str_angle, "")
        self.assertEqual(str(self.gui.button_7["state"]), "disabled")

    def test_five_c_opens_settings(self):
        self.type_keys(["C"] * 5)
        self.assertIsNotNone(self.gui.sett_class)
        self.gui.close_settings()
        self.assertIsNone(self.gui.sett_class)
        self.type_keys(["C"] * 5)       # can be opened again
        self.assertIsNotNone(self.gui.sett_class)
        self.gui.close_settings()

    def test_select_stop_button(self):
        self.gui.change_stop_offset(3)
        self.assertEqual(self.gui.stop_offset, 438.0)
        self.assertEqual(str(self.gui.button_4["bg"]), "red")
        self.assertEqual(str(self.gui.button_6["bg"]), "white")

    def test_length_encoder_updates_display(self):
        self.gui.get_length(2000)      # 2000 counts / 20 = 100 mm
        self.pump()
        self.assertAlmostEqual(self.gui.fl_current_length, 100.0)
        self.assertEqual(self.text(self.gui.current_length), "168.0")

    def test_small_length_jitter_ignored(self):
        self.gui.get_length(2000)
        self.gui.get_length(2001)      # +0.05 mm
        self.assertAlmostEqual(self.gui.fl_current_length, 100.0)

    def test_manual_stop_position_sets_offset(self):
        self.gui.get_length(2000)
        self.gui.change_edit_angle(False)
        self.type_keys(["5", "0", "0", "Enter"])
        self.pump()
        self.assertAlmostEqual(self.gui.stop_offset, 400.0)
        self.assertEqual(self.text(self.gui.current_length), "500.0")

    def test_negative_angle_shown_as_zero(self):
        self.gui.get_angle(-25)
        self.pump()
        self.assertEqual(self.text(self.gui.current_angle), "0.0°")

    def test_start_and_stop_bending(self):
        self.gui.start_bending()
        self.pump()
        self.assertTrue(self.gui.run_bending)
        self.assertEqual(str(self.gui.button_1["state"]), "normal")
        self.assertEqual(str(self.gui.button_2["state"]), "disabled")
        time.sleep(0.05)
        self.assertEqual(self.hw.pins[PIN_UP], 1)

        self.gui.stop_bending()
        time.sleep(0.05)
        self.pump()
        self.assertFalse(self.gui.run_bending)
        self.assertEqual(self.hw.pins, {PIN_UP: 0, PIN_DOWN: 0})
        self.assertEqual(str(self.gui.button_2["state"]), "normal")

    def test_bend_stalls_without_encoder(self):
        # simulator never moves -> controller must give up and release relays
        self.gui.start_bending()
        deadline = time.time() + 3
        while self.gui.run_bending and time.time() < deadline:
            time.sleep(0.05)
        self.pump()
        self.assertFalse(self.gui.run_bending)
        self.assertEqual(self.hw.pins, {PIN_UP: 0, PIN_DOWN: 0})


if __name__ == "__main__":
    unittest.main()
