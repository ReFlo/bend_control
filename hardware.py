"""Raspberry Pi I/O behind one small interface.

On the Pi :class:`PigpioHardware` drives the relays and reads the encoders.
On a development PC (no ``pigpio`` installed, or ``BEND_SIMULATE=1``)
:class:`SimulatedHardware` is used instead, so the GUI starts without
commenting code in and out.
"""

import os

PIN_UP = 20
PIN_DOWN = 21
PIN_REMOTE_START = 23
PIN_REMOTE_STOP = 24

ANGLE_ENCODER = dict(clk_gpio=15, dt_gpio=18, sw_gpio=14)
LENGTH_ENCODER = dict(clk_gpio=13, dt_gpio=19, sw_gpio=26)


class SimulatedHardware:
    """Stand-in for the Pi: records relay writes, never moves."""

    simulated = True

    def __init__(self):
        self.pins = {PIN_UP: 0, PIN_DOWN: 0}
        self.angle_counter = 0
        self.length_counter = 0

    def setup(self, on_angle, on_length, on_remote_start, on_remote_stop):
        self.on_angle = on_angle
        self.on_length = on_length

    def write(self, pin, level):
        self.pins[pin] = level

    def reset_angle_counter(self):
        self.angle_counter = 0

    def reset_length_counter(self):
        self.length_counter = 0

    def close(self):
        self.write(PIN_UP, 0)
        self.write(PIN_DOWN, 0)


class PigpioHardware:
    simulated = False

    def __init__(self):
        import pigpio
        from pigpio_encoder.rotary import Rotary

        self._pigpio = pigpio
        self._Rotary = Rotary
        self.pi = pigpio.pi()
        if not self.pi.connected:
            raise RuntimeError("pigpio daemon not reachable - is pigpiod running?")

    def setup(self, on_angle, on_length, on_remote_start, on_remote_stop):
        pigpio = self._pigpio
        self.enc = self._Rotary(**ANGLE_ENCODER)
        self.enc.setup_rotary(rotary_callback=on_angle, min=-3000, max=16000, debounce=1)
        self.len_enc = self._Rotary(**LENGTH_ENCODER)
        self.len_enc.setup_rotary(rotary_callback=on_length, max=300000, debounce=1)

        for pin in (PIN_UP, PIN_DOWN):
            self.pi.set_mode(pin, pigpio.OUTPUT)
            self.pi.write(pin, 0)

        self.pi.set_glitch_filter(PIN_REMOTE_START, 300)
        self.pi.set_glitch_filter(PIN_REMOTE_STOP, 100)
        for pin, cb in ((PIN_REMOTE_START, on_remote_start),
                        (PIN_REMOTE_STOP, on_remote_stop)):
            self.pi.set_mode(pin, pigpio.INPUT)
            self.pi.set_pull_up_down(pin, pigpio.PUD_UP)
            self.pi.callback(pin, pigpio.FALLING_EDGE, cb)

    def write(self, pin, level):
        self.pi.write(pin, level)

    def reset_angle_counter(self):
        self.enc.counter = 0

    def reset_length_counter(self):
        self.len_enc.counter = 0

    def close(self):
        try:
            self.pi.write(PIN_UP, 0)
            self.pi.write(PIN_DOWN, 0)
        finally:
            self.pi.stop()


def create_hardware(simulate=None):
    """Return the Pi backend, or the simulator on a PC / with BEND_SIMULATE=1.

    A missing pigpio *library* falls back to simulation; a Pi whose pigpio
    daemon is not running raises, so the machine never silently runs blind.
    """
    if simulate is None:
        simulate = os.environ.get("BEND_SIMULATE", "") == "1"
    if not simulate:
        try:
            return PigpioHardware()
        except ImportError as exc:
            print(f"pigpio not available ({exc}); running in simulation mode")
    return SimulatedHardware()
