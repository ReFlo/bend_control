import configparser
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bend_logic as logic
from bend_logic import BendController, BendResult


class ConversionTests(unittest.TestCase):
    def test_counts_to_angle(self):
        self.assertAlmostEqual(logic.counts_to_angle(905), 90.5)
        self.assertAlmostEqual(logic.counts_to_angle(-30), -3.0)

    def test_counts_to_length(self):
        self.assertAlmostEqual(logic.counts_to_length(2000, 20), 100.0)
        self.assertAlmostEqual(logic.counts_to_length(2000, 100), 20.0)

    def test_counts_to_length_zero_divisor(self):
        with self.assertRaises(ValueError):
            logic.counts_to_length(1, 0)

    def test_length_changed_threshold(self):
        self.assertFalse(logic.length_changed(10.0, 10.05))
        self.assertTrue(logic.length_changed(10.0, 10.1))
        self.assertTrue(logic.length_changed(10.0, 9.8))


class FormattingTests(unittest.TestCase):
    def test_format_angle_clamps_negative(self):
        self.assertEqual(logic.format_angle(-2.3), "0.0°")
        self.assertEqual(logic.format_angle(45.26), "45.3°")

    def test_format_length_adds_offset(self):
        self.assertEqual(logic.format_length(12.34, 68.0), "80.3")


class KeypadTests(unittest.TestCase):
    def test_append_digits(self):
        buf = ""
        for k in "12.5":
            buf = logic.append_digit(buf, k)
        self.assertEqual(buf, "12.5")

    def test_second_decimal_point_ignored(self):
        self.assertEqual(logic.append_digit("1.2", "."), "1.2")

    def test_max_length(self):
        self.assertEqual(logic.append_digit("123456", "7"), "123456")

    def test_invalid_key_rejected(self):
        for key in ("a", "", "12", "-"):
            with self.assertRaises(ValueError):
                logic.append_digit("", key)


class ParseTests(unittest.TestCase):
    def test_parse_angle_ok(self):
        self.assertEqual(logic.parse_angle("90", 120), 90.0)
        self.assertEqual(logic.parse_angle(" 55.9 ", 120), 55.9)
        self.assertEqual(logic.parse_angle("120", 120), 120.0)

    def test_parse_angle_rejects_bad_input(self):
        for text in ("", "   ", ".", "abc", "-5", "nan", "inf", "121", "1e9"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    logic.parse_angle(text, 120)

    def test_parse_angle_does_not_eval(self):
        # the old code used eval(); make sure expressions are not executed
        with self.assertRaises(ValueError):
            logic.parse_angle("__import__('os').getcwd()", 120)
        with self.assertRaises(ValueError):
            logic.parse_angle("40+40", 120)

    def test_compute_stop_offset(self):
        self.assertAlmostEqual(logic.compute_stop_offset(500.0, 120.5), 379.5)

    def test_stop_offset_for(self):
        offsets = (68.0, 700.0, 438.0, 1138.0)
        self.assertEqual(logic.stop_offset_for(1, offsets), 68.0)
        self.assertEqual(logic.stop_offset_for(4.0, offsets), 1138.0)
        for bad in (0, 5, -1):
            with self.assertRaises(ValueError):
                logic.stop_offset_for(bad, offsets)


def make_config(**overrides):
    cfg = configparser.ConfigParser()
    values = dict(set_angle="55.9", stop_offset="1.0", offset_0="68.0",
                  offset_1="700.0", offset_2="438.0", offset_3="1138.0",
                  max_angle="120")
    values.update(overrides)
    cfg.read_dict({"DEFAULT": values})
    return cfg


class SettingsTests(unittest.TestCase):
    def test_load_defaults(self):
        s = logic.load_settings(make_config())
        self.assertEqual(s.offsets, (68.0, 700.0, 438.0, 1138.0))
        self.assertEqual(s.max_angle, 120.0)
        self.assertEqual(s.set_angle, 55.9)
        self.assertEqual(s.stop_index, 1)
        self.assertEqual(s.length_divisor, logic.DEFAULT_LENGTH_DIVISOR)

    def test_length_divisor_from_config(self):
        self.assertEqual(logic.load_settings(make_config(length_divisor="100")).length_divisor, 100.0)

    def test_invalid_values_fall_back(self):
        s = logic.load_settings(make_config(set_angle="999", stop_offset="7",
                                            length_divisor="0"))
        self.assertEqual(s.set_angle, 0.0)
        self.assertEqual(s.stop_index, 1)
        self.assertEqual(s.length_divisor, logic.DEFAULT_LENGTH_DIVISOR)

    def test_missing_required_value_raises(self):
        cfg = make_config()
        cfg.remove_option("DEFAULT", "max_angle")
        with self.assertRaises(KeyError):
            logic.load_settings(cfg)


# --------------------------------------------------------------------------
# Bend sequence with a simulated machine
# --------------------------------------------------------------------------
class FakeMachine:
    """Relays + angle encoder. Every sleep() advances simulated time and moves
    the bending beam according to which relay is on."""

    def __init__(self, speed=50.0, stuck=False):
        self.t = 0.0
        self.angle = 0.0
        self.pins = {20: 0, 21: 0}
        self.speed = speed      # degrees per second
        self.stuck = stuck      # encoder never changes
        self.log = []
        self.on_sleep = None

    def write(self, pin, level):
        self.pins[pin] = level
        self.log.append((round(self.t, 4), pin, level))

    def read_angle(self):
        return self.angle

    def clock(self):
        return self.t

    def sleep(self, dt):
        self.t += dt
        if not self.stuck:
            if self.pins[20]:
                self.angle += self.speed * dt
            if self.pins[21]:
                self.angle -= self.speed * dt
        if self.on_sleep:
            self.on_sleep(self)

    def controller(self, **kw):
        kw.setdefault("poll_interval", 0.01)
        return BendController(self.write, self.read_angle, 20, 21,
                              clock=self.clock, sleep=self.sleep, **kw)


class BendControllerTests(unittest.TestCase):
    def assertAllOff(self, m):
        self.assertEqual(m.pins, {20: 0, 21: 0})

    def test_full_cycle(self):
        m = FakeMachine()
        result = m.controller().run(90.0, lambda: True)
        self.assertEqual(result, BendResult.DONE)
        self.assertAllOff(m)
        self.assertLessEqual(m.angle, 1.0)
        # never both relays on at the same time
        state = {20: 0, 21: 0}
        for _, pin, level in m.log:
            state[pin] = level
            self.assertFalse(state[20] and state[21])

    def test_reaches_target_within_tolerance(self):
        m = FakeMachine()
        peak = []
        m.on_sleep = lambda mm: peak.append(mm.angle)
        m.controller().run(45.0, lambda: True)
        self.assertGreaterEqual(max(peak), 45.0 - 0.9)
        self.assertLess(max(peak), 45.0 + 1.0)

    def test_stop_during_up_movement(self):
        m = FakeMachine()
        running = [True]
        def stop_at_20_deg(mm):
            if mm.angle >= 20:
                running[0] = False
        m.on_sleep = stop_at_20_deg
        result = m.controller().run(90.0, lambda: running[0])
        self.assertEqual(result, BendResult.STOPPED)
        self.assertAllOff(m)
        self.assertLess(m.angle, 25)          # did not continue up
        self.assertNotIn((21, 1), [(p, l) for _, p, l in m.log])  # never went down

    def test_stop_during_dwell(self):
        m = FakeMachine()
        running = [True]
        ctrl = m.controller()
        orig_sleep = ctrl.sleep
        def sleep(dt):
            orig_sleep(dt)
            if dt == ctrl.dwell:
                running[0] = False
        ctrl.sleep = sleep
        self.assertEqual(ctrl.run(30.0, lambda: running[0]), BendResult.STOPPED)
        self.assertAllOff(m)

    def test_stall_detection_when_encoder_dead(self):
        m = FakeMachine(stuck=True)
        result = m.controller().run(90.0, lambda: True)
        self.assertEqual(result, BendResult.STALL)
        self.assertAllOff(m)
        self.assertLess(m.t, 1.5)  # gave up shortly after stall_timeout

    def test_timeout_when_too_slow(self):
        m = FakeMachine(speed=1.0)   # 1°/s, 90° would take 90 s
        result = m.controller(max_move_time=10.0, stall_min_angle=0.5).run(90.0, lambda: True)
        self.assertEqual(result, BendResult.TIMEOUT)
        self.assertAllOff(m)

    def test_timeout_on_down_movement(self):
        m = FakeMachine()
        ctrl = m.controller(max_move_time=5.0)
        # beam gets stuck on the way down
        def block_down(mm):
            if mm.pins[21]:
                mm.angle += mm.speed * 0.01
        m.on_sleep = block_down
        self.assertEqual(ctrl.run(30.0, lambda: True), BendResult.TIMEOUT)
        self.assertAllOff(m)

    def test_target_already_reached(self):
        m = FakeMachine()
        m.angle = 0.5
        self.assertEqual(m.controller().run(1.0, lambda: True), BendResult.DONE)
        self.assertAllOff(m)

    def test_relays_off_on_exception(self):
        m = FakeMachine()
        calls = [0]
        def failing_read():
            calls[0] += 1
            if calls[0] > 3:
                raise RuntimeError("encoder error")
            return m.angle
        ctrl = BendController(m.write, failing_read, 20, 21,
                              clock=m.clock, sleep=m.sleep, poll_interval=0.01)
        with self.assertRaises(RuntimeError):
            ctrl.run(90.0, lambda: True)
        self.assertAllOff(m)


if __name__ == "__main__":
    unittest.main()
