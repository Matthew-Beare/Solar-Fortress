"""Read-only Venus OS telemetry adapter for the single existing controller.

Only this module persists the scheduler state. It NEVER writes to Victron D-Bus.
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass
from maintenance_policy import MaintenancePolicy, Mode, Phase, Reading, State

STATE_FILE = '/data/solar-fortress/state/full_charge_maintenance.json'


@dataclass(frozen=True)
class RuntimeResult:
    phase: Phase
    requested_mode: Mode | None
    reason: str
    pv_w: float | None
    mppt_count: int


class MaintenanceRuntime:
    def __init__(self, state_path=STATE_FILE, sample_seconds=5.0):
        self.state_path = state_path
        try:
            with open(state_path, 'r', encoding='utf-8') as f:
                saved = json.load(f)
            state = State.from_dict(saved)
        except FileNotFoundError:
            state = State()
        self.policy = MaintenancePolicy(state=state)
        self.interval = float(sample_seconds)
        self.last_sample_mono = None
        self.last_save_mono = None
        self.latest = RuntimeResult(self.policy.s.phase, None, 'Awaiting first sample', None, 0)

    @staticmethod
    def read_pv(hardware):
        try:
            names = sorted(s for s in hardware.bus.list_names()
                           if s.startswith('com.victronenergy.solarcharger.'))
            if len(names) != 4:
                return None, len(names)
            watts = []
            for service in names:
                try:
                    raw = float(hardware._read(service, '/Yield/Power'))
                    if not math.isfinite(raw) or raw < 0 or raw > 10000:
                        return None, len(watts)
                    watts.append(raw)
                except Exception:
                    return None, len(watts)
            return sum(watts), len(watts)
        except Exception:
            return None, 0

    @staticmethod
    def read_full_age(hardware):
        try:
            value = float(hardware._read(hardware.battery_service,
                                         '/History/TimeSinceLastFullCharge'))
            return value if math.isfinite(value) and value >= 0 else None
        except Exception:
            return None

    def persist(self):
        folder = os.path.dirname(os.path.abspath(self.state_path))
        os.makedirs(folder, exist_ok=True)
        temporary = self.state_path + '.tmp'
        with open(temporary, 'w', encoding='utf-8') as f:
            json.dump(self.policy.s.to_dict(), f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, self.state_path)

    def poll(self, hardware, snapshot, battery, monotonic_now=None, wall_now=None):
        mono = time.monotonic() if monotonic_now is None else monotonic_now
        now = time.time() if wall_now is None else wall_now
        if self.last_sample_mono is not None and mono - self.last_sample_mono < self.interval:
            return self.latest
        self.last_sample_mono = mono
        prev_phase = self.policy.s.phase
        pv, count = self.read_pv(hardware)
        age = self.read_full_age(hardware)
        try:
            battery_w = float(battery.get('power'))
            if not math.isfinite(battery_w):
                battery_w = None
        except (ValueError, TypeError, AttributeError):
            battery_w = None
        d = self.policy.tick(Reading(
            now=now, mode=Mode(snapshot.operating_mode.value), soc=snapshot.soc,
            ac_available=snapshot.ac_available, seconds_since_full=age,
            pv_w=pv, mppt_count=count, battery_w=battery_w))
        self.latest = RuntimeResult(d.phase, d.requested_mode, d.reason, pv, count)
        if (d.phase != prev_phase or self.last_save_mono is None
                or mono - self.last_save_mono >= 60):
            self.persist()
            self.last_save_mono = mono
        return self.latest

    def close(self):
        self.persist()
