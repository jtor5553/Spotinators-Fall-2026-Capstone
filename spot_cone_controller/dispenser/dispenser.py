"""Cone dispenser. The GUI calls this object and never touches GPIO."""

import time

from core.exceptions import SensorError
from core.state import DispenserState
from dispenser.mock_motor import MockMotor
from dispenser.motor_driver import CytronMDD10A, NullMotor
from dispenser.pca9685_servo import build_servo
from dispenser.sensors import LimitSwitches


class HoldToDrop:
    """Accepts one action after the input has been held, then waits for release."""

    def __init__(self, hold_sec):
        self.hold_sec = float(hold_sec)
        self.started = None
        self.fired = False
        self.elapsed = 0.0
        self._marks = set()

    def update(self, pressed, now, verbose=False, label="X"):
        if not pressed:
            self.started = None
            self.fired = False
            self.elapsed = 0.0
            self._marks.clear()
            return False
        if self.fired:
            self.elapsed = self.hold_sec
            return False
        if self.started is None:
            self.started = now
            if verbose:
                print(f"{label} pressed...")
        self.elapsed = now - self.started
        if verbose:
            for mark in (0.1, 0.2, 0.3, 0.4, 0.5):
                if self.elapsed + 1e-9 >= mark and mark not in self._marks and mark <= self.hold_sec + 1e-9:
                    self._marks.add(mark)
                    print(f"{int(mark * 1000)} ms")
        if self.elapsed >= self.hold_sec:
            self.fired = True
            return True
        return False

    @property
    def progress(self):
        if self.hold_sec <= 0:
            return 0.0
        return max(0.0, min(1.0, self.elapsed / self.hold_sec))


def _cone_capacity(config):
    """Return a positive capacity, or None for unlimited drops."""
    raw = config.get("cone_capacity", 4)
    if raw is None:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 4
    if value <= 0:
        return None
    return value


class Dispenser:
    def __init__(self, motor, switches, config, enabled, immediate, verbose=False, servo=None):
        self.motor = motor
        self.servo = servo if servo is not None else build_servo({"servo": {"enabled": False}})
        self.switches = switches
        self.config = config
        self.enabled = enabled
        self.immediate = immediate
        self.verbose = verbose
        self.state = DispenserState.UNKNOWN
        capacity = _cone_capacity(config)
        self.unlimited = capacity is None
        self.capacity = 0 if self.unlimited else capacity
        self.cones_remaining = None if self.unlimited else capacity
        self.last_error = ""
        self._operation = None
        self._started = 0.0
        self._motor_started = False
        self._motor_stopped = False
        self._motor_stopped_at = 0.0
        self._drop_direction = "forward"

    def initialize(self):
        self.motor.stop()
        if not self.enabled:
            self.state = DispenserState.DISABLED
            self.last_error = ""
            return
        if self.switches.enabled and (self.switches.home_pin is None or self.switches.end_pin is None):
            self.state = DispenserState.FAULT
            self.last_error = "Limit switches are enabled but pins are not configured."
            return
        try:
            self.motor.initialize()
            self.servo.initialize()
        except Exception as exc:
            self.motor.stop()
            try:
                self.servo.stop()
            except Exception:
                pass
            self.state = DispenserState.FAULT
            self.last_error = str(exc)
            return
        self.state = DispenserState.READY
        self.last_error = ""

    def status(self):
        return {
            "state": self.state.value,
            "cones_remaining": self.cones_remaining,
            "capacity": self.capacity,
            "unlimited": self.unlimited,
            "enabled": self.enabled,
            "error": self.last_error,
            "motor_running": bool(self.motor.running),
            "servo_enabled": bool(getattr(self.servo, "enabled", False)),
            "servo_position": getattr(self.servo, "position", None),
        }

    def drop_cone(self):
        if not self._ready("drop"):
            return None
        if not self.unlimited and self.cones_remaining is not None and self.cones_remaining <= 0:
            self.last_error = "No cones remaining."
            return None
        return self._start_drop()

    def reverse(self):
        if not self._ready("reverse"):
            return None
        return self._start_motor_only("reverse", "reverse", DispenserState.REVERSING)

    def home(self):
        if not self._ready("home"):
            return None
        return self._start_motor_only("home", "reverse", DispenserState.HOMING)

    def stop(self):
        self.motor.stop()
        try:
            if getattr(self.servo, "enabled", False):
                self.servo.hold()
            else:
                self.servo.stop()
        except Exception:
            pass
        self._operation = None
        self._motor_started = False
        self._motor_stopped = False
        self._motor_stopped_at = 0.0
        if self.state in (DispenserState.DROPPING, DispenserState.REVERSING, DispenserState.HOMING):
            if self.enabled:
                self.state = DispenserState.READY
        return True

    def adjust(self, delta):
        if self.unlimited:
            return False
        if self.state in (DispenserState.DROPPING, DispenserState.HOMING, DispenserState.REVERSING):
            return False
        updated = int(self.cones_remaining or 0) + int(delta)
        self.cones_remaining = max(0, min(self.capacity, updated))
        return True

    def reset_count(self):
        if self.unlimited:
            return False
        if self.state in (DispenserState.DROPPING, DispenserState.HOMING, DispenserState.REVERSING):
            return False
        self.cones_remaining = self.capacity
        return True

    def poll(self, now):
        if self._operation is None:
            return None
        if self._operation == "drop":
            return self._poll_drop(now)
        return self._poll_motor_only(now)

    def note_external_timeout(self):
        if self.state == DispenserState.FAULT and self.last_error:
            return
        self.motor.stop()
        try:
            if getattr(self.servo, "enabled", False):
                self.servo.hold()
        except Exception:
            pass
        self.state = DispenserState.FAULT
        self.last_error = "Motor command exceeded its time limit."
        self._operation = None
        self._motor_started = False
        self._motor_stopped = False
        self._motor_stopped_at = 0.0

    def _ready(self, action):
        if not self.enabled or self.state == DispenserState.DISABLED:
            self.last_error = "Dispenser is disabled."
            return False
        if self.state == DispenserState.FAULT:
            self.last_error = self.last_error or "Dispenser is faulted."
            return False
        if self.state != DispenserState.READY:
            self.last_error = f"Dispenser is {self.state.value}, so {action} was ignored."
            return False
        return True

    def _start_drop(self):
        """Open catch servo, spin gear, then return servo to hold after the motor stops."""
        self._operation = "drop"
        self._started = time.monotonic()
        self._motor_started = False
        self._motor_stopped = False
        self._motor_stopped_at = 0.0
        self._drop_direction = "forward"
        self.state = DispenserState.DROPPING
        self.last_error = ""
        try:
            self.servo.release()
        except Exception as exc:
            self.motor.stop()
            self.state = DispenserState.FAULT
            self.last_error = str(exc)
            self._operation = None
            return None
        if self.verbose:
            print("DROP ACCEPTED")
            print("Catch servo release + gear feed")
        if self.immediate:
            try:
                self.motor.run(self._drop_direction)
                self._motor_started = True
                self.motor.stop()
                self._motor_stopped = True
                self._motor_stopped_at = time.monotonic()
            except Exception as exc:
                self.motor.stop()
                self.state = DispenserState.FAULT
                self.last_error = str(exc)
                self._operation = None
                return None
            return "done" if self._finish(success=True) else None
        # Start gear immediately unless a release lead is configured.
        if self._release_lead_sec() <= 0:
            if not self._ensure_motor_running():
                return None
        return "started"

    def _start_motor_only(self, operation, direction, state):
        try:
            self.motor.run(direction)
        except Exception as exc:
            self.motor.stop()
            self.state = DispenserState.FAULT
            self.last_error = str(exc)
            return None
        self._operation = operation
        self._started = time.monotonic()
        self._motor_started = True
        self._motor_stopped = False
        self._motor_stopped_at = 0.0
        self.state = state
        self.last_error = ""
        if self.immediate:
            return "done" if self._finish(success=True) else None
        return "started"

    def _poll_drop(self, now):
        elapsed = now - self._started
        try:
            if elapsed + 1e-9 >= self._release_lead_sec() and not self._motor_started:
                if not self._ensure_motor_running():
                    return None
            if self._switch_finished() and not self._motor_stopped:
                self._stop_motor_for_catch(now)
            if (
                not self._motor_stopped
                and self._motor_started
                and elapsed + 1e-9 >= self._duration_for("drop")
            ):
                self._stop_motor_for_catch(now)
            if self._motor_stopped:
                wait = self._hold_after_motor_sec()
                if now - self._motor_stopped_at + 1e-9 >= wait:
                    kind = self._finish(success=True)
                    if kind == "drop":
                        return "complete"
                    if kind:
                        return "cycle"
                    return "fault"
                return None
        except SensorError as exc:
            self.motor.stop()
            self.state = DispenserState.FAULT
            self.last_error = str(exc)
            self._operation = None
            return "fault"
        except Exception as exc:
            self.motor.stop()
            self.state = DispenserState.FAULT
            self.last_error = str(exc)
            self._operation = None
            return "fault"

        timeout = float(self.config.get("motor_timeout_sec", 3.0))
        if elapsed + 1e-4 >= timeout:
            self.motor.stop()
            try:
                self.servo.hold()
            except Exception:
                pass
            self.state = DispenserState.FAULT
            self.last_error = "Motor command exceeded its time limit."
            self._operation = None
            self._motor_started = False
            self._motor_stopped = False
            self._motor_stopped_at = 0.0
            return "timeout"
        return None

    def _poll_motor_only(self, now):
        try:
            if self._switch_finished():
                return self._finish(success=True)
        except SensorError as exc:
            self.motor.stop()
            self.state = DispenserState.FAULT
            self.last_error = str(exc)
            self._operation = None
            return "fault"
        timeout = float(self.config.get("motor_timeout_sec", 3.0))
        elapsed = now - self._started
        if elapsed + 1e-4 >= timeout:
            self.motor.stop()
            self.state = DispenserState.FAULT
            self.last_error = "Motor command exceeded its time limit."
            self._operation = None
            return "timeout"
        if elapsed >= self._duration_for(self._operation):
            kind = self._finish(success=True)
            if kind == "drop":
                return "complete"
            if kind:
                return "cycle"
            return "fault"
        return None

    def _ensure_motor_running(self):
        try:
            self.motor.run(self._drop_direction)
            self._motor_started = True
            return True
        except Exception as exc:
            self.motor.stop()
            try:
                self.servo.hold()
            except Exception:
                pass
            self.state = DispenserState.FAULT
            self.last_error = str(exc)
            self._operation = None
            self._motor_started = False
            self._motor_stopped = False
            self._motor_stopped_at = 0.0
            return False

    def _stop_motor_for_catch(self, now):
        """Stop the gear first; servo stays open until hold_after_motor_sec elapses."""
        self.motor.stop()
        self._motor_stopped = True
        self._motor_stopped_at = now
        if self.verbose:
            print("Gear stopped; waiting to return catch servo")

    def _finish(self, success):
        self.motor.stop()
        try:
            if getattr(self.servo, "enabled", False):
                self.servo.hold()
                if self.verbose and self._operation == "drop":
                    print("Catch servo hold (after motor stop)")
            else:
                self.servo.stop()
        except Exception as exc:
            self.state = DispenserState.FAULT
            self.last_error = str(exc)
            self._operation = None
            self._motor_started = False
            self._motor_stopped = False
            self._motor_stopped_at = 0.0
            return False
        operation = self._operation
        self._operation = None
        self._motor_started = False
        self._motor_stopped = False
        self._motor_stopped_at = 0.0
        if not success or self.motor.running:
            self.state = DispenserState.FAULT
            self.last_error = "Motor did not stop."
            return False
        if operation == "drop":
            if not self.unlimited and self.cones_remaining is not None:
                self.cones_remaining = max(0, self.cones_remaining - 1)
            if self.verbose:
                print("Cone dropped.")
                if self.unlimited:
                    print("Cones remaining: unlimited")
                else:
                    print(f"Cones remaining: {self.cones_remaining}")
        self.state = DispenserState.READY
        self.last_error = ""
        return operation

    def _duration_for(self, operation):
        if operation == "drop":
            return float(self.config.get("drop_duration_sec", 1.5))
        if operation == "home":
            return float(self.config.get("home_duration_sec", 1.5))
        return float(self.config.get("reverse_duration_sec", 0.5))

    def _release_lead_sec(self):
        servo_cfg = self.config.get("servo") or {}
        return max(0.0, float(servo_cfg.get("release_lead_sec", 0.0)))

    def _hold_after_motor_sec(self):
        """Delay after the gear stops before returning the catch servo to hold."""
        servo_cfg = self.config.get("servo") or {}
        # Prefer the new name; keep catch_delay_sec as a compatible alias.
        if "hold_after_motor_sec" in servo_cfg:
            delay = float(servo_cfg.get("hold_after_motor_sec", 0.2))
        else:
            delay = float(servo_cfg.get("catch_delay_sec", 0.2))
        return max(0.0, delay)

    def _switch_finished(self):
        if not self.switches.enabled or self.immediate:
            return False
        if self._operation == "drop":
            return self.switches.end_switch_active()
        if self._operation in ("home", "reverse"):
            return self.switches.home_switch_active()
        return False


def build_dispenser(config, verbose=False):
    settings = config["dispenser"]
    switches = LimitSwitches(
        enabled=bool(settings.get("limit_switches_enabled", False)),
        home_pin=settings.get("home_switch_pin"),
        end_pin=settings.get("end_switch_pin"),
    )
    if not settings.get("enabled", False):
        motor = NullMotor()
        servo = build_servo(settings, mock=True)
        enabled = False
        immediate = True
    elif settings.get("mock", True):
        motor = MockMotor()
        servo = build_servo(settings, mock=True)
        enabled = True
        immediate = True
    else:
        motor = CytronMDD10A(
            settings.get("dir_pin"),
            settings.get("pwm_pin"),
            duty_percent=settings.get("motor_duty_percent", 60),
            frequency=settings.get("motor_pwm_hz", 20000),
            dir_line=settings.get("dir_line"),
        )
        servo = build_servo(settings, mock=False)
        enabled = True
        immediate = False
    return Dispenser(motor, switches, settings, enabled, immediate, verbose=verbose, servo=servo)
