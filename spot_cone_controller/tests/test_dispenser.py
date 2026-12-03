from core.state import DispenserState
from dispenser.dispenser import Dispenser, HoldToDrop
from dispenser.mock_motor import MockMotor
from dispenser.pca9685_servo import MockServo
from dispenser.sensors import LimitSwitches
from tests.conftest import make_controller


def _dispenser(timeout, duration, immediate=False, servo=None, servo_cfg=None):
    motor = MockMotor()
    config = {
        "cone_capacity": 4,
        "motor_timeout_sec": timeout,
        "drop_duration_sec": duration,
        "reverse_duration_sec": 0.5,
        "home_duration_sec": 1.0,
    }
    if servo_cfg is not None:
        config["servo"] = servo_cfg
    dispenser = Dispenser(
        motor,
        LimitSwitches(False, None, None),
        config,
        enabled=True,
        immediate=immediate,
        servo=servo if servo is not None else MockServo(),
    )
    dispenser.initialize()
    return dispenser, motor


def test_hold_requires_half_second_and_one_cone_per_press():
    hold = HoldToDrop(0.5)
    assert hold.update(True, 0.0) is False
    assert hold.update(True, 0.49) is False
    assert hold.update(True, 0.5) is True
    assert hold.update(True, 5.0) is False
    assert hold.update(False, 5.1) is False
    assert hold.update(True, 5.2) is False
    assert hold.update(True, 5.7) is True


def test_successful_drop_decrements_once():
    dispenser, motor = _dispenser(3.0, 1.5, immediate=True)
    assert dispenser.drop_cone() == "done"
    assert dispenser.cones_remaining == 3
    assert motor.running is False


def test_unlimited_capacity_never_blocks_drop():
    motor = MockMotor()
    dispenser = Dispenser(
        motor,
        LimitSwitches(False, None, None),
        {
            "cone_capacity": 0,
            "motor_timeout_sec": 3.0,
            "drop_duration_sec": 1.0,
            "reverse_duration_sec": 0.5,
            "home_duration_sec": 1.0,
        },
        enabled=True,
        immediate=True,
        servo=MockServo(),
    )
    dispenser.initialize()
    assert dispenser.unlimited is True
    for _ in range(6):
        assert dispenser.drop_cone() == "done"
    assert dispenser.cones_remaining is None
    assert motor.running is False


def test_failed_drop_does_not_decrement():
    dispenser, _motor = _dispenser(3.0, 1.5, immediate=True)
    dispenser.cones_remaining = 0
    assert dispenser.drop_cone() is None
    assert dispenser.cones_remaining == 0


def test_motor_timeout_counts_as_failure():
    dispenser, motor = _dispenser(0.2, 5.0, immediate=False)
    assert dispenser.drop_cone() == "started"
    assert dispenser.poll(dispenser._started + 0.2) == "timeout"
    assert dispenser.state == DispenserState.FAULT
    assert motor.running is False
    assert dispenser.cones_remaining == 4


def test_limit_switches_are_optional():
    switches = LimitSwitches(False, None, None)
    assert switches.home_switch_active() is False
    assert switches.end_switch_active() is False
    dispenser, motor = _dispenser(3.0, 1.0, immediate=True)
    dispenser.switches = LimitSwitches(True, None, None)
    dispenser.initialize()
    assert dispenser.state == DispenserState.FAULT
    assert motor.running is False


def test_gui_path_drops_while_robot_is_not_driving(tmp_path):
    app = make_controller(tmp_path)
    app.startup()
    # Hold threshold is cone_hold_sec (0.25s in defaults); fire without waiting on tick.
    app.set_gui_drop_hold(True, 1.0)
    app.set_gui_drop_hold(True, 1.2)
    assert app.dispenser.cones_remaining == 4
    ok, message = app.set_gui_drop_hold(True, 1.25)
    assert ok is True
    assert "Cone" in message
    assert app.dispenser.cones_remaining == 3


def test_gui_hold_fires_drop_without_control_loop_tick(tmp_path):
    app = make_controller(tmp_path)
    app.startup()
    assert app.set_gui_drop_hold(True, 10.0)[0] is True
    assert app.dispenser.cones_remaining == 4
    ok, message = app.set_gui_drop_hold(True, 10.25)
    assert ok is True
    assert app.dispenser.cones_remaining == 3
    assert "Cone" in message


def test_servo_and_motor_start_together_on_drop():
    """With no release lead, catch servo and Cytron gear are active at the same time."""
    servo = MockServo()
    dispenser, motor = _dispenser(
        3.0,
        1.0,
        immediate=False,
        servo=servo,
        servo_cfg={
            "enabled": True,
            "release_lead_sec": 0.0,
            "hold_after_motor_sec": 0.2,
        },
    )
    assert servo.position == "hold"
    assert dispenser.drop_cone() == "started"
    assert servo.position == "release"
    assert motor.running is True
    assert motor.commands == ["forward"]
    assert servo.commands[:2] == ["hold", "release"]

    t0 = dispenser._started
    assert dispenser.poll(t0 + 0.25) is None
    assert motor.running is True
    assert servo.position == "release"

    # Motor duration ends: gear stops, servo stays open during the after-motor delay.
    assert dispenser.poll(t0 + 1.0) is None
    assert motor.running is False
    assert servo.position == "release"

    assert dispenser.poll(t0 + 1.2) == "complete"
    assert motor.running is False
    assert servo.position == "hold"
    assert dispenser.cones_remaining == 3
    assert servo.commands[:3] == ["hold", "release", "hold"]


def test_servo_returns_only_after_motor_stops():
    servo = MockServo()
    dispenser, motor = _dispenser(
        3.0,
        1.0,
        immediate=False,
        servo=servo,
        servo_cfg={
            "enabled": True,
            "release_lead_sec": 0.1,
            "hold_after_motor_sec": 0.3,
        },
    )
    assert servo.position == "hold"
    assert dispenser.drop_cone() == "started"
    assert servo.position == "release"
    assert motor.running is False

    t0 = dispenser._started
    assert dispenser.poll(t0 + 0.05) is None
    assert motor.running is False
    assert servo.position == "release"

    assert dispenser.poll(t0 + 0.12) is None
    assert motor.running is True
    assert servo.position == "release"

    # Still feeding: servo must stay open.
    assert dispenser.poll(t0 + 0.8) is None
    assert motor.running is True
    assert servo.position == "release"

    # Motor stop, then delayed servo hold.
    assert dispenser.poll(t0 + 1.0) is None
    assert motor.running is False
    assert servo.position == "release"

    assert dispenser.poll(t0 + 1.2) is None
    assert motor.running is False
    assert servo.position == "release"

    assert dispenser.poll(t0 + 1.3) == "complete"
    assert motor.running is False
    assert servo.position == "hold"
    assert dispenser.cones_remaining == 3
    assert servo.commands[:3] == ["hold", "release", "hold"]
