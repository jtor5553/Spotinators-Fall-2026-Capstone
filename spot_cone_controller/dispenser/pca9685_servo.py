"""PCA9685 hobby-servo driver on the Jetson 40-pin I2C header (bus 7 by default)."""

from core.exceptions import MotorNotConfigured


class NullServo:
    """No-op when the catch servo is disabled."""

    enabled = False
    position = None

    def initialize(self):
        self.position = None

    def hold(self):
        self.position = "hold"

    def release(self):
        self.position = "release"

    def stop(self):
        self.position = None

    def shutdown(self):
        self.stop()


class MockServo:
    """Records hold/release commands for tests."""

    enabled = True

    def __init__(self):
        self.position = None
        self.commands = []

    def initialize(self):
        self.hold()

    def hold(self):
        self.position = "hold"
        self.commands.append("hold")

    def release(self):
        self.position = "release"
        self.commands.append("release")

    def stop(self):
        self.position = None
        self.commands.append("stop")

    def shutdown(self):
        self.stop()


class PCA9685Servo:
    """One PCA9685 channel used as a stack catch / release finger."""

    enabled = True

    MODE1 = 0x00
    MODE2 = 0x01
    PRESCALE = 0xFE
    LED0_ON_L = 0x06
    RESTART = 0x80
    SLEEP = 0x10
    AI = 0x20
    ALLCALL = 0x01

    def __init__(
        self,
        bus=7,
        address=0x40,
        channel=0,
        freq_hz=50,
        hold_pulse_us=1500,
        release_pulse_us=1100,
    ):
        self.bus_id = int(bus)
        self.address = int(address)
        self.channel = int(channel)
        self.freq_hz = float(freq_hz)
        self.hold_pulse_us = int(hold_pulse_us)
        self.release_pulse_us = int(release_pulse_us)
        self.position = None
        self._bus = None

    def initialize(self):
        try:
            from smbus2 import SMBus
        except ImportError as exc:
            raise MotorNotConfigured(
                "smbus2 is not installed. Install it in the Jetson venv to drive the PCA9685."
            ) from exc
        try:
            self._bus = SMBus(self.bus_id)
            self._write(self.MODE2, 0x04)
            old = self._read(self.MODE1)
            self._write(self.MODE1, (old & ~self.RESTART) | self.SLEEP)
            self._write(self.PRESCALE, self._prescale_for(self.freq_hz))
            self._write(self.MODE1, self.ALLCALL | self.AI)
            # Oscillator needs a short wake delay before RESTART.
            import time

            time.sleep(0.005)
            self._write(self.MODE1, self.ALLCALL | self.AI | self.RESTART)
            self.hold()
        except OSError as exc:
            self.shutdown()
            raise MotorNotConfigured(
                f"PCA9685 not reachable on I2C bus {self.bus_id} addr 0x{self.address:02x}: {exc}"
            ) from exc

    def hold(self):
        self._set_pulse(self.hold_pulse_us)
        self.position = "hold"

    def release(self):
        self._set_pulse(self.release_pulse_us)
        self.position = "release"

    def stop(self):
        if self._bus is None:
            self.position = None
            return
        try:
            self._set_pwm(0, 0)
        except OSError:
            pass
        self.position = None

    def shutdown(self):
        try:
            self.stop()
        finally:
            if self._bus is not None:
                try:
                    self._bus.close()
                except OSError:
                    pass
                self._bus = None

    def _set_pulse(self, pulse_us):
        if self._bus is None:
            raise MotorNotConfigured("PCA9685 servo is not initialized.")
        period_us = 1_000_000.0 / self.freq_hz
        ticks = int(round(float(pulse_us) / period_us * 4096.0))
        ticks = max(0, min(4095, ticks))
        self._set_pwm(0, ticks)

    def _set_pwm(self, on, off):
        base = self.LED0_ON_L + 4 * self.channel
        self._bus.write_i2c_block_data(
            self.address,
            base,
            [on & 0xFF, (on >> 8) & 0x0F, off & 0xFF, (off >> 8) & 0x0F],
        )

    def _prescale_for(self, freq_hz):
        raw = round(25_000_000.0 / (4096.0 * float(freq_hz))) - 1
        return max(3, min(255, int(raw)))

    def _write(self, reg, value):
        self._bus.write_byte_data(self.address, reg, value & 0xFF)

    def _read(self, reg):
        return self._bus.read_byte_data(self.address, reg)


def build_servo(settings, mock=False):
    """Build the catch servo from dispenser config.servo."""
    servo_cfg = settings.get("servo") or {}
    if not servo_cfg.get("enabled", False):
        return NullServo()
    if mock or settings.get("mock", False):
        return MockServo()
    return PCA9685Servo(
        bus=servo_cfg.get("bus", 7),
        address=int(servo_cfg.get("address", 0x40)),
        channel=int(servo_cfg.get("channel", 0)),
        freq_hz=servo_cfg.get("freq_hz", 50),
        hold_pulse_us=servo_cfg.get("hold_pulse_us", 1500),
        release_pulse_us=servo_cfg.get("release_pulse_us", 1100),
    )
