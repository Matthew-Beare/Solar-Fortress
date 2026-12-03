"""Solar Fortress: ONE authoritative MultiPlus control writer.

This is a COMPLETE replacement of the existing src/solar_fortress.py from the
GitHub main version inspected 2026-11-08. Local Pi changes must be reconciled
before replacing a deployed file. --apply controls hardware writes.
"""
import argparse
import json
import stat
import os
import signal
import sys
import time

from controller import GridMode, Decision, SolarFortressController
from victron_hardware import VictronHardware
from maintenance_policy import Mode, Phase
from maintenance_runtime import MaintenanceRuntime
from storm_runtime import Runtime, boot

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(PROJECT_ROOT, 'config', 'controller.json')
MAX_CHARGE_CURRENT = 30.0
_stop_requested = False

def request_stop(signum, frame):
    global _stop_requested
    _stop_requested = True

def stopping():
    return _stop_requested


def boot_trial_approved(token):
    if not token:return True
    try:
        path='/run/solar-fortress-boot-approval.json'
        info=os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or stat.S_IMODE(info.st_mode)!=0o600:return False
        with open(path,'r') as f:v=json.load(f)
        return v=={'boot':boot(),'pid':os.getpid(),'token':token}
    except (OSError,ValueError,TypeError):return False


def new_controller():
    return SolarFortressController.from_config_file(CONFIG_PATH)


def wait_with_spinner(seconds, waiting_since):
    frames = ('|', '/', '-', '\\')
    end_time = time.monotonic() + seconds
    frame = 0
    last_logged_second = -1
    while not stopping() and time.monotonic() < end_time:
        elapsed = int(time.monotonic() - waiting_since)
        symbol = frames[frame % len(frames)]
        if sys.stdout.isatty():
            print(f'\rWAITING FOR VICTRON {elapsed:4d}s {symbol}',end='',flush=True)
            time.sleep(0.15)
        else:
            if elapsed % 5 == 0 and elapsed != last_logged_second:
                print(f'WAITING FOR VICTRON {elapsed}s {symbol}', flush=True)
                last_logged_second = elapsed
            time.sleep(0.25)
        frame += 1


def wait_for_hardware(retry_seconds=5,stable_reads=5):
    waiting_since = time.monotonic()
    while not stopping():
        try:
            hardware = VictronHardware()
            snapshot = None
            battery = None
            for attempt in range(1,stable_reads+1):
                if stopping():return None
                snapshot=hardware.read_snapshot()
                battery=hardware.battery_status()
                print(f'VICTRON STARTUP CHECK {attempt}/{stable_reads} OK',flush=True)
                if attempt<stable_reads:
                    time.sleep(1)
            if sys.stdout.isatty():
                print('\r' + (' '*70) + '\r',end='',flush=True)
            print(f'VICTRON READY | SOC {snapshot.soc:.1f}% | Mode '
                  f'{snapshot.operating_mode.value.upper()} | Battery {battery["flow"]}',
                  flush=True)
            return hardware
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            print(f'WAITING FOR VICTRON | {type(exc).__name__}: {exc}',flush=True)
            wait_with_spinner(retry_seconds,waiting_since)


def apply_mode(hardware,mode):
    if mode == GridMode.BATTERY_FIRST:
        hardware.set_battery_first()
    elif mode == GridMode.PASS_THROUGH:
        hardware.set_pass_through()
    elif mode == GridMode.GRID_CHARGING:
        hardware.set_charging(MAX_CHARGE_CURRENT)
    else:
        raise RuntimeError(f'Unsupported mode: {mode}')


def resolve_decision(controller, snapshot, result):
    """One decision, one writer; normal controller runs only outside maintenance."""
    if result is None or (result.phase == Phase.IDLE and result.requested_mode is None):
        return controller.evaluate(snapshot)
    if result.requested_mode is None:
        # Crucial: never let normal 35% control override an active request.
        return Decision(snapshot.operating_mode,
                        'MAINTENANCE HOLD / INCOMPLETE TELEMETRY: NO MODE CHANGE')
    return Decision(GridMode(result.requested_mode.value),result.reason)


def main():
    global _stop_requested
    _stop_requested=False
    signal.signal(signal.SIGINT,request_stop)
    signal.signal(signal.SIGTERM,request_stop)
    parser=argparse.ArgumentParser()
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--interval',type=float,default=1.0)
    parser.add_argument('--status-every',type=float,default=300.0)
    args=parser.parse_args()
    if args.interval <= 0 or args.status_every <= 0:
        parser.error('Intervals must be positive')
    print('Solar Fortress starting',flush=True)
    print('CONTROL: '+('LIVE' if args.apply else 'DRY RUN'),flush=True)
    controller=new_controller()
    hardware=wait_for_hardware()
    if hardware is None or stopping():return
    # A dry run must not create or advance LIVE maintenance state.
    maintenance=(MaintenanceRuntime() if args.apply else
                 MaintenanceRuntime('/tmp/solar-fortress-day10-day14-dry-run.json'))
    storm=Runtime() if args.apply else None
    trial_token=os.environ.get('SOLAR_FORTRESS_BOOT_TRIAL_TOKEN') if args.apply else None
    trial_pending=bool(trial_token)
    previous_phase=Phase.IDLE
    last_requested_mode=None
    last_status_time=0.0
    try:
        while not stopping():
            try:
                snapshot=hardware.read_snapshot()
                battery=hardware.battery_status()
                maintenance_ok=True
                try:
                    outcome=maintenance.poll(hardware,snapshot,battery)
                    if outcome.phase != previous_phase:
                        # Existing normal SOC timers cannot survive a maintenance cycle.
                        controller=new_controller()
                        previous_phase=outcome.phase
                    decision=resolve_decision(controller,snapshot,outcome)
                except Exception as exc:
                    maintenance_ok=False
                    print(f'MAINTENANCE SENSOR / STATE ERROR | {type(exc).__name__}: {exc}',
                          flush=True)
                    # Do NOT keep a prior grid-charge permission on unknown PV.
                    if (maintenance.policy.s.phase != Phase.IDLE
                            and snapshot.operating_mode == GridMode.GRID_CHARGING
                            and snapshot.ac_available and snapshot.soc > 20):
                        decision=Decision(GridMode.PASS_THROUGH,
                                          'FAIL CLOSED: maintenance PV/DB error')
                    elif maintenance.policy.s.phase != Phase.IDLE:
                        # Normal 20% emergency charging remains available.
                        decision=(Decision(GridMode.GRID_CHARGING,'Critical SOC safety override')
                                  if snapshot.soc <= 20 and snapshot.ac_available
                                  else Decision(snapshot.operating_mode,'Maintenance error: no write'))
                    else:
                        decision=controller.evaluate(snapshot)
                if trial_pending:
                    if boot_trial_approved(trial_token):
                        trial_pending=False
                        print('Boot trial approved; normal electrical policy writes enabled',flush=True)
                    elif (not maintenance_ok or previous_phase!=Phase.IDLE or not snapshot.ac_available or snapshot.soc<=max(25,controller.grid_charge_soc)):
                        print('Boot trial interrupted: normal reserve/grid/maintenance policy takes priority',flush=True)
                        break
                if storm is not None:
                    try:
                        age=maintenance.read_full_age(hardware)
                        phase=maintenance.policy.s.phase.value
                        proposed,why,owner,enabled,plan=storm.evaluate(snapshot,decision.requested_mode.value,age,controller.grid_charge_soc,phase,maintenance_ok)
                        # Never change original control in shadow mode.
                        if enabled and owner in ("manual","storm","test"):
                            decision=Decision(GridMode(proposed),why)
                        elif enabled and owner=="safety":
                            # Preserve emergency and maintenance policy exactly.
                            pass
                        try:storm.report(snapshot,decision,proposed,why,owner,enabled,plan,age,phase)
                        except Exception:pass
                    except Exception as exc:
                        # Original local decision remains authoritative on any extension failure.
                        print("STORM POLICY ERROR:",type(exc).__name__,flush=True)
                now=time.monotonic()
                if now-last_status_time >= args.status_every:
                    print(f'SOC {snapshot.soc:.1f}% | '
                          f'AC {"AVAILABLE" if snapshot.ac_available else "UNAVAILABLE"} | '
                          f'Mode {snapshot.operating_mode.value.upper()} | '
                          f'Battery {battery["flow"]} | '
                          f'{battery["current"]:+.1f} A | '
                          f'{battery["power"]:+.0f} W | '
                          f'Requested {decision.requested_mode.value} | '
                          f'Maintenance {maintenance.policy.s.phase.value}',flush=True)
                    last_status_time=now
                if stopping():break
                if decision.requested_mode != snapshot.operating_mode:
                    if decision.requested_mode != last_requested_mode:
                        print(f'MODE CHANGE REQUEST: {snapshot.operating_mode.value} '
                              f'-> {decision.requested_mode.value}\nReason: {decision.reason}',
                              flush=True)
                    if args.apply and not trial_pending:
                        apply_mode(hardware,decision.requested_mode)
                        print(f'MODE CHANGE APPLIED: {decision.requested_mode.value}',flush=True)
                    elif decision.requested_mode != last_requested_mode:
                        print('BOOT TRIAL: no hardware change' if trial_pending else 'DRY RUN: no hardware change',flush=True)
                last_requested_mode=decision.requested_mode
                if stopping():break
                time.sleep(args.interval)
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                print(f'HARDWARE ERROR | {type(exc).__name__}: {exc}',flush=True)
                print('RESETTING QUALIFICATION TIMERS AND RECONNECTING',flush=True)
                controller=new_controller()
                last_requested_mode=None
                last_status_time=0.0
                hardware=wait_for_hardware()
                if hardware is None:break
    except KeyboardInterrupt:
        print('Solar Fortress stopped',flush=True)
    finally:
        maintenance.close()
        if stopping():print('Cooperative shutdown: maintenance state persisted',flush=True)


if __name__ == '__main__':
    main()
