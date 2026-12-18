"""Hardware- and GUI-independent logic of the bend control.

Everything in here can be imported and unit-tested on any PC: no tkinter,
no pigpio. ``gui.py`` uses these functions and the :class:`BendController`
so that the safety-relevant parts (input validation, the bend sequence,
timeouts) are covered by ``tests/``.
"""

import configparser
import math
import time
from dataclasses import dataclass
from typing import Callable, Sequence

# --------------------------------------------------------------------------
# Encoder scaling
# --------------------------------------------------------------------------
ANGLE_DIVISOR = 10.0          # encoder counts per degree
DEFAULT_LENGTH_DIVISOR = 20.0  # encoder counts per mm (override in Settings.INI)
LENGTH_DISPLAY_THRESHOLD = 0.1  # mm; smaller changes are not redrawn

MAX_INPUT_LENGTH = 6           # characters accepted from the keypad


def counts_to_angle(counts: float, divisor: float = ANGLE_DIVISOR) -> float:
    """Convert raw angle-encoder counts to degrees."""
    return counts / divisor


def counts_to_length(counts: float, divisor: float = DEFAULT_LENGTH_DIVISOR) -> float:
    """Convert raw length-encoder counts to millimetres."""
    if divisor == 0:
        raise ValueError("length divisor must not be 0")
    return counts / divisor


def length_changed(old: float, new: float,
                   threshold: float = LENGTH_DISPLAY_THRESHOLD) -> bool:
    """True if the length moved far enough to be worth redrawing.

    The small epsilon keeps e.g. 10.0 -> 10.1 (0.0999999... in floating
    point) from being treated as "no change".
    """
    return abs(new - old) >= threshold - 1e-9


# --------------------------------------------------------------------------
# Formatting for the display
# --------------------------------------------------------------------------
def format_angle(angle: float) -> str:
    """Angle text for the 'Ist' field. Negative values are shown as 0.0°."""
    return f"{max(angle, 0.0):.1f}°"


def format_length(length: float, stop_offset: float) -> str:
    """Stop position text: encoder length plus the selected stop offset."""
    return f"{length + stop_offset:.1f}"


# --------------------------------------------------------------------------
# Keypad input
# --------------------------------------------------------------------------
def append_digit(buffer: str, key: str, max_len: int = MAX_INPUT_LENGTH) -> str:
    """Return ``buffer`` with ``key`` appended, ignoring keys that would make
    the number invalid (second decimal point, too many characters)."""
    if len(key) != 1 or not (key.isdigit() or key == "."):
        raise ValueError(f"unsupported key: {key!r}")
    if key == "." and "." in buffer:
        return buffer
    if len(buffer) >= max_len:
        return buffer
    return buffer + key


def parse_number(text: str) -> float:
    """Parse keypad text into a finite, non-negative float.

    Replaces the former ``eval()`` call, which executed whatever string was
    stored in Settings.INI.
    """
    text = str(text).strip()
    if not text:
        raise ValueError("empty input")
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"not a finite number: {text!r}")
    if value < 0:
        raise ValueError(f"negative value: {text!r}")
    return value


def parse_angle(text: str, max_angle: float) -> float:
    """Parse a target angle and check it against the machine limit."""
    value = parse_number(text)
    if value > max_angle:
        raise ValueError(f"angle {value} exceeds max_angle {max_angle}")
    return value


def compute_stop_offset(entered_position: float, current_length: float) -> float:
    """Offset that makes the display show ``entered_position`` at the current
    encoder length (used when the operator types in the measured stop)."""
    return entered_position - current_length


def stop_offset_for(index: int, offsets: Sequence[float]) -> float:
    """Offset for stop button ``index`` (1-based, as stored in Settings.INI)."""
    index = int(index)
    if not 1 <= index <= len(offsets):
        raise ValueError(f"stop index {index} out of range 1..{len(offsets)}")
    return offsets[index - 1]


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------
@dataclass
class Settings:
    offsets: tuple
    max_angle: float
    set_angle: float
    stop_index: int
    length_divisor: float


def load_settings(config: configparser.ConfigParser) -> Settings:
    """Read the values the GUI needs from an already loaded config.

    Missing or invalid optional values fall back to safe defaults instead of
    crashing the GUI at start-up.
    """
    d = config["DEFAULT"]
    offsets = tuple(float(d[f"offset_{i}"]) for i in range(4))
    max_angle = float(d["max_angle"])

    try:
        set_angle = parse_angle(d.get("set_angle", "0"), max_angle)
    except ValueError:
        set_angle = 0.0

    try:
        stop_index = int(float(d.get("stop_offset", "1")))
        stop_offset_for(stop_index, offsets)
    except ValueError:
        stop_index = 1

    try:
        length_divisor = float(d.get("length_divisor", DEFAULT_LENGTH_DIVISOR))
        if length_divisor == 0:
            raise ValueError
    except ValueError:
        length_divisor = DEFAULT_LENGTH_DIVISOR

    return Settings(offsets, max_angle, set_angle, stop_index, length_divisor)


# --------------------------------------------------------------------------
# Bend sequence
# --------------------------------------------------------------------------
class BendResult:
    DONE = "done"          # reached target and returned home
    STOPPED = "stopped"    # operator pressed stop
    STALL = "stall"        # angle encoder did not move after start
    TIMEOUT = "timeout"    # a movement took longer than max_move_time


class BendController:
    """Runs one bend: move up to the target angle, dwell, move back home.

    All hardware access goes through the injected callables so the sequence
    can be tested without a Raspberry Pi:

    * ``write_pin(pin, level)`` drives a relay
    * ``read_angle()`` returns the current angle in degrees
    * ``clock()`` / ``sleep(s)`` default to ``time.monotonic`` / ``time.sleep``

    Both relays are always switched off when :meth:`run` returns, also on an
    exception.
    """

    def __init__(self, write_pin: Callable[[int, int], None],
                 read_angle: Callable[[], float],
                 pin_up: int, pin_down: int, *,
                 tolerance: float = 0.9,
                 home_angle: float = 1.0,
                 dwell: float = 1.0,
                 stall_timeout: float = 1.0,
                 stall_min_angle: float = 5.0,
                 max_move_time: float = 30.0,
                 poll_interval: float = 0.001,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.write_pin = write_pin
        self.read_angle = read_angle
        self.pin_up = pin_up
        self.pin_down = pin_down
        self.tolerance = tolerance
        self.home_angle = home_angle
        self.dwell = dwell
        self.stall_timeout = stall_timeout
        self.stall_min_angle = stall_min_angle
        self.max_move_time = max_move_time
        self.poll_interval = poll_interval
        self.clock = clock
        self.sleep = sleep

    def all_off(self) -> None:
        self.write_pin(self.pin_up, 0)
        self.write_pin(self.pin_down, 0)

    def run(self, set_angle: float, keep_running: Callable[[], bool]) -> str:
        try:
            result = self._move_up(set_angle, keep_running)
            if result is not None:
                return result
            self.sleep(self.dwell)
            if not keep_running():
                return BendResult.STOPPED
            result = self._move_down(keep_running)
            return result if result is not None else BendResult.DONE
        finally:
            self.all_off()

    # -- phases -----------------------------------------------------------
    def _move_up(self, set_angle, keep_running):
        target = set_angle - self.tolerance
        start = self.clock()
        self.write_pin(self.pin_up, 1)
        try:
            while self.read_angle() < target:
                if not keep_running():
                    return BendResult.STOPPED
                elapsed = self.clock() - start
                if elapsed > self.stall_timeout and self.read_angle() < self.stall_min_angle:
                    return BendResult.STALL
                if elapsed > self.max_move_time:
                    return BendResult.TIMEOUT
                self.sleep(self.poll_interval)
        finally:
            self.write_pin(self.pin_up, 0)
        return None

    def _move_down(self, keep_running):
        start = self.clock()
        self.write_pin(self.pin_down, 1)
        try:
            while self.read_angle() > self.home_angle:
                if not keep_running():
                    return BendResult.STOPPED
                if self.clock() - start > self.max_move_time:
                    return BendResult.TIMEOUT
                self.sleep(self.poll_interval)
        finally:
            self.write_pin(self.pin_down, 0)
        return None
