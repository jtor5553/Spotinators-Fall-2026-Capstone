import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def make_controller(tmp_path, dispenser_enabled=True):
    from core.app_controller import AppController
    from core.config import load_config

    config = load_config()
    config["system"]["mock_mode"] = True
    config["controller"]["mock"] = True
    config["dispenser"]["enabled"] = dispenser_enabled
    config["dispenser"]["mock"] = True
    # Keep a finite stack in unit tests (lab config may use unlimited).
    config["dispenser"]["cone_capacity"] = 4
    # Unit tests must not claim the Jetson DIR/PWM lines from config.yaml.
    config["dispenser"]["dir_pin"] = None
    config["dispenser"]["pwm_pin"] = None
    config["dispenser"]["dir_line"] = None
    # Keep PCA9685 hardware out of unit tests unless a test opts in.
    servo = dict(config["dispenser"].get("servo") or {})
    servo["enabled"] = False
    config["dispenser"]["servo"] = servo
    config["logging"]["to_console"] = False
    config["logging"]["directory"] = str(tmp_path)
    config["_paths"]["operator"] = str(Path(tmp_path) / "operator.yaml")
    config["spot"]["hostname"] = ""
    config["spot"]["username"] = ""
    config["saved_password"] = ""
    return AppController(config, verbose=False)
