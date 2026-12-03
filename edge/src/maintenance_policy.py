"""Deterministic Solar Fortress full-charge scheduler.

Read-only decisions. MultiPlus hardware writes belong ONLY to the existing
solar_fortress.py process, after the decision is independently read back.

Day 10: grid powers house (PASS_THROUGH), MPPTs can charge the battery.
Day 14: grid charger ON, day or night, regardless of PV production/count.
After a *new verified* SmartShunt full event: a fixed 60-minute maintenance
window from that verified event (not 60 accumulating solar/AC minutes), then
normal battery-first operation resumes. Grid loss, darkness, discharge, and
controller restarts do not extend or reset the wall-clock window.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from enum import Enum
import math

SECONDS_DAY = 86400.0


class Mode(str, Enum):
    BATTERY_FIRST = 'battery_first'
    PASS_THROUGH = 'pass_through'
    GRID_CHARGING = 'grid_charging'


class Phase(str, Enum):
    IDLE = 'idle'
    REQUESTED = 'requested'
    HOLD = 'hold'


@dataclass(frozen=True)
class Settings:
    start_day: float = 10.0
    grid_start_day: float = 14.0
    hold_seconds: float = 3600.0
    hold_soc_minimum: float = 99.0
    full_soc_minimum: float = 100.0
    emergency_soc: float = 20.0
    maximum_poll_gap_seconds: float = 10.0
    max_full_age_for_detection_s: float = 3600.0
    expected_mppt_count: int = 4

    def __post_init__(self):
        for k, v in asdict(self).items():
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError('Invalid setting: ' + k)
        if not (0 < self.start_day < self.grid_start_day
                and self.hold_seconds > 0
                and 0 < self.emergency_soc < self.hold_soc_minimum <= self.full_soc_minimum <= 100
                and 0 < self.maximum_poll_gap_seconds <= 60
                and 0 < self.max_full_age_for_detection_s <= SECONDS_DAY):
            raise ValueError('Invalid settings ordering')
        if (not isinstance(self.expected_mppt_count, int)
                or self.expected_mppt_count < 1):
            raise ValueError('Invalid MPPT count')


@dataclass(frozen=True)
class Reading:
    now: float                   # UTC timestamp from Pi's system clock
    mode: Mode                   # actual, read back from VE.Bus
    soc: float                   # actual SmartShunt SOC
    ac_available: bool
    seconds_since_full: float | None  # SmartShunt last full, None != 0
    pv_w: float | None = None    # four real MPPTs combined or None
    battery_w: float | None = None
    mppt_count: int = 0
    fault: bool = False
    telemetry_fresh: bool = True


@dataclass
class State:
    phase: Phase = Phase.IDLE
    requested_at: float | None = None
    deadline_at: float | None = None
    last_full_event_at: float = 0.0
    hold_grid_allowed: bool = False
    hold_elapsed: float = 0.0
    hold_last_verified_at: float | None = None
    last_tick_at: float | None = None
    last_actual_mode: Mode | None = None

    def to_dict(self):
        d = asdict(self)
        d['phase'] = self.phase.value
        d['last_actual_mode'] = (self.last_actual_mode.value
                                 if self.last_actual_mode is not None else None)
        return d

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or set(data) - set(cls.__dataclass_fields__):
            raise ValueError('Bad saved state schema; refusing to replace it')
        d = dict(data)
        d['phase'] = Phase(d.get('phase', Phase.IDLE.value))
        if d.get('last_actual_mode') is not None:
            d['last_actual_mode'] = Mode(d['last_actual_mode'])
        for name in ('requested_at', 'deadline_at', 'last_full_event_at', 'hold_elapsed'):
            value = d.get(name)
            if value is not None and (not number(value) or value < 0):
                raise ValueError('Invalid saved ' + name)
        if not isinstance(d.get('hold_grid_allowed', False), bool):
            raise ValueError('Invalid saved charging permission')
        s = cls(**d)
        if s.phase != Phase.IDLE and (s.requested_at is None or s.deadline_at is None):
            raise ValueError('Active request missing times')
        if s.phase != Phase.IDLE and s.deadline_at < s.requested_at - 30 * SECONDS_DAY:
            raise ValueError('Impossible deadline')
        # Keep the verified full event timestamp through a restart. The remaining
        # maintenance window is based on wall time since that event, not CPU
        # uptime, charging availability, or persisted five-second tick counts.
        s.last_tick_at = None
        s.last_actual_mode = None
        s.hold_last_verified_at = None
        if s.phase == Phase.HOLD and (not number(s.last_full_event_at) or s.last_full_event_at <= 0):
            raise ValueError('Active hold lacks verified full-charge timestamp')
        return s


@dataclass(frozen=True)
class Decision:
    requested_mode: Mode | None
    phase: Phase
    reason: str
    maintenance_active: bool


def number(x):
    return (isinstance(x, (int, float)) and not isinstance(x, bool)
            and math.isfinite(x))


class MaintenancePolicy:
    def __init__(self, config: Settings | None = None, state: State | None = None):
        self.cfg = config or Settings()
        self.s = state if state is not None else State()

    def _result(self, mode, reason):
        return Decision(mode, self.s.phase, reason, self.s.phase != Phase.IDLE)

    def _reset_hold(self):
        self.s.hold_last_verified_at = None
        self.s.hold_elapsed = 0.0

    def _finish(self):
        s = self.s
        s.phase = Phase.IDLE
        s.requested_at = None
        s.deadline_at = None
        s.hold_grid_allowed = False
        self._reset_hold()
        return self._result(Mode.BATTERY_FIRST, 'Verified SmartShunt full + 60 elapsed minutes; resume battery-first')

    def tick(self, r: Reading) -> Decision:
        p, s = self.cfg, self.s
        if (not number(r.now) or r.now <= 0 or not number(r.soc)
                or not 0 <= r.soc <= 100 or not isinstance(r.mode, Mode)
                or not isinstance(r.ac_available, bool)
                or not isinstance(r.fault, bool) or not isinstance(r.telemetry_fresh, bool)
                or not isinstance(r.mppt_count, int) or isinstance(r.mppt_count, bool)
                or r.mppt_count < 0):
            raise ValueError('Invalid required telemetry')
        if (r.seconds_since_full is not None
                and (not number(r.seconds_since_full) or r.seconds_since_full < 0)):
            raise ValueError('Invalid full-charge history')
        if (r.pv_w is not None and (not number(r.pv_w) or not 0 <= r.pv_w <= 10000)):
            raise ValueError('Invalid PV reading')
        if (r.battery_w is not None and (not number(r.battery_w)
                                      or abs(r.battery_w) > 30000)):
            raise ValueError('Invalid SmartShunt power')

        # Diagnostic-only tracking. The maintenance window must NEVER restart
        # when the AC breaker opens, the PV goes dark, or the operating mode
        # changes while a verified full event is still within its one-hour window.
        s.last_tick_at = r.now
        s.last_actual_mode = r.mode

        # Critical battery protection is independent of the day-10/14 policy.
        if r.telemetry_fresh and not r.fault and r.ac_available and r.soc <= p.emergency_soc:
            return self._result(Mode.GRID_CHARGING, 'Emergency SOC <=20%; charging safety priority')

        if r.fault or not r.telemetry_fresh:
            # Fault is not permission to keep driving grid charger.
            if s.phase != Phase.IDLE and r.mode == Mode.GRID_CHARGING and r.ac_available:
                return self._result(Mode.PASS_THROUGH, 'Stop maintenance charge: bad/stale safety telemetry')
            return self._result(None, 'No maintenance write: telemetry invalid or fault')
        # Expire an already-verified full-charge window BEFORE the AC-availability
        # gate. Otherwise a switched-off grid breaker can strand the controller
        # in pass-through forever, even after the 60-minute window has elapsed.
        if s.phase == Phase.HOLD:
            if not number(s.last_full_event_at) or s.last_full_event_at <= 0:
                raise ValueError('Hold state missing verified full-charge timestamp')
            age = r.now - s.last_full_event_at
            if age < -30:
                # Severe Pi clock rollback: do not promote a fabricated future
                # deadline to completed or extend a new hold automatically.
                return self._result(None, 'Pi clock before verified full event; time untrusted')
            s.hold_elapsed = min(p.hold_seconds, max(0.0, age))
            if age >= p.hold_seconds:
                return self._finish()
            if not r.ac_available:
                return self._result(None, 'AC unavailable during fixed full-charge hold')
            desired = (Mode.GRID_CHARGING if s.hold_grid_allowed
                       else Mode.PASS_THROUGH)
            return self._result(desired, 'Verified full: one-hour wall-clock top-off opportunity')

        if not r.ac_available:
            return self._result(None, 'Grid unavailable: no pass-through/AC-charge request')

        if s.phase == Phase.IDLE:
            if r.seconds_since_full is None:
                return self._result(None, 'Unknown last-full-charge age: normal controller')
            if r.seconds_since_full < p.start_day * SECONDS_DAY:
                return self._result(None, 'Under 10 days since verified full: normal controller')
            s.phase = Phase.REQUESTED
            s.requested_at = r.now
            s.deadline_at = r.now + p.grid_start_day * SECONDS_DAY - r.seconds_since_full
            s.hold_grid_allowed = False
            self._reset_hold()

        # Only a NEW SmartShunt full event following the maintenance request
        # starts the one-hour window. A displayed SOC of 100% alone is not proof.
        if s.phase == Phase.REQUESTED:
            if (r.seconds_since_full is not None
                    and r.seconds_since_full <= p.max_full_age_for_detection_s
                    and r.soc >= p.full_soc_minimum):
                full_at = r.now - r.seconds_since_full
                if (full_at > s.requested_at + 1
                        and full_at > s.last_full_event_at + 30):
                    s.last_full_event_at = full_at
                    s.phase = Phase.HOLD
                    # Day-14 grid charging may continue for the fixed window.
                    # Earlier full events use passive pass-through/solar only.
                    s.hold_grid_allowed = full_at >= s.deadline_at
                    s.hold_elapsed = max(0.0, r.now - full_at)
                    if s.hold_elapsed >= p.hold_seconds:
                        return self._finish()
                    desired = (Mode.GRID_CHARGING if s.hold_grid_allowed
                               else Mode.PASS_THROUGH)
                    return self._result(desired, 'SmartShunt full confirmed; fixed one-hour hold started')

        # Unknown full-age must not authorize an unbounded grid charge.
        if r.seconds_since_full is None:
            if r.mode == Mode.GRID_CHARGING:
                return self._result(Mode.PASS_THROUGH, 'Full-age sensor missing: stop maintenance charger')
            return self._result(Mode.PASS_THROUGH, 'Full-age sensor missing: retain day-10 pass-through')

        if r.seconds_since_full >= p.grid_start_day * SECONDS_DAY:
            # HARD DEADLINE: No sunset, no zero-PV gate, no MPPT requirement.
            return self._result(Mode.GRID_CHARGING, 'DAY 14 HARD DEADLINE: 30A AC charger, solar day or night')
        return self._result(Mode.PASS_THROUGH, 'DAY 10: AC loads on grid; reserve all solar for battery')
