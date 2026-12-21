#!/usr/bin/env python3
"""Charge guard for the Mi 9 postmarketOS PM8150B USB-suspend driver."""
import json
import subprocess
import sys
import time
from pathlib import Path

SUPPLY = Path('/sys/class/power_supply')
BATTERY = SUPPLY / 'qcom-battery'
CHARGER = SUPPLY / 'pm8150b-charger'
RUNTIME = Path('/run/serverdeck-battery')
HOLD = RUNTIME / 'hold'
WIFI_PM = Path('/sys/class/net/wlan0/device/power/control')
ORIGINAL_WIFI_PM = RUNTIME / 'wifi-runtime-original'
STOP_AT = 80
RESUME_AT = 70
HOT = 420
COLD = 50
COOL = 380
WARM = 80


def read(path):
    return path.read_text().strip()


def set_input(enabled):
    if not (CHARGER / 'of_node/compatible').read_bytes().startswith(b'qcom,pm8150b-charger\0'):
        raise RuntimeError('Unsupported charger driver')
    if (CHARGER / 'device/driver').resolve().name != 'qcom-smbx-charger':
        raise RuntimeError('Unexpected charger driver')
    # In this kernel's downstream SMBx driver, 0 suspends USBIN and 1 resumes it.
    (CHARGER / 'status').write_text('1\n' if enabled else '0\n')


def choose_hold(capacity, temperature, online, current):
    thermal = temperature <= COLD or temperature >= HOT
    if current.startswith('temperature') and not WARM <= temperature <= COOL:
        thermal = True
    capacity_hold = capacity >= STOP_AT or (
        current in ('capacity', 'temperature+capacity') and capacity > RESUME_AT
    )
    if thermal and (online or current):
        return 'temperature+capacity' if capacity_hold else 'temperature'
    if (online or current) and capacity_hold:
        return 'capacity'
    return ''


def keep_wifi_awake():
    if not WIFI_PM.exists():
        return 'unavailable'
    if not ORIGINAL_WIFI_PM.exists():
        ORIGINAL_WIFI_PM.write_text(read(WIFI_PM))
    if read(WIFI_PM) != 'on':
        WIFI_PM.write_text('on\n')
    args = ['/usr/sbin/iw', 'dev', 'wlan0']
    current = subprocess.check_output(args + ['get', 'power_save'], text=True, timeout=3).strip()
    if current != 'Power save: off':
        subprocess.run(args + ['set', 'power_save', 'off'], check=True, timeout=3)
        current = subprocess.check_output(args + ['get', 'power_save'], text=True, timeout=3).strip()
    return current


def update():
    capacity = int(read(BATTERY / 'capacity'))
    temperature = int(read(BATTERY / 'temp'))
    if read(BATTERY / 'present') != '1' or not (0 <= capacity <= 100 and -300 < temperature < 1000):
        raise ValueError('Battery telemetry unavailable or out of range')
    online = read(CHARGER / 'online') == '1'
    current = read(HOLD) if HOLD.exists() else ''
    desired = choose_hold(capacity, temperature, online, current)
    if desired:
        if desired != current or online:
            HOLD.write_text(desired)
            set_input(False)
            if desired != current:
                print(f'USB input paused: {desired}, battery {capacity}%, {temperature / 10} C', flush=True)
    elif current:
        set_input(True)
        HOLD.unlink()
        print(f'USB input restored at {capacity}%, {temperature / 10} C', flush=True)
    try:
        wifi = keep_wifi_awake()
    except (OSError, subprocess.SubprocessError) as exc:
        wifi = f'error: {exc}'
    try:
        current_ua = int(read(BATTERY / 'current_now'))
    except (OSError, ValueError):
        current_ua = None
    result = {'capacity': capacity, 'temperatureC': temperature / 10,
              'batteryStatus': read(BATTERY / 'status'), 'batteryCurrentUA': current_ua,
              'usbInputOnline': read(CHARGER / 'online') == '1',
              'hold': desired or None, 'bypassSupported': False,
              'chargeStopPercent': STOP_AT, 'chargeResumePercent': RESUME_AT, 'wifi': wifi,
              'updatedAt': time.time()}
    tmp = RUNTIME / 'status.tmp'
    tmp.write_text(json.dumps(result) + '\n')
    tmp.replace(RUNTIME / 'status.json')


def restore():
    try:
        if HOLD.exists():
            set_input(True)
            HOLD.unlink()
    finally:
        if ORIGINAL_WIFI_PM.exists() and WIFI_PM.exists():
            WIFI_PM.write_text(read(ORIGINAL_WIFI_PM) + '\n')
            ORIGINAL_WIFI_PM.unlink()


if __name__ == '__main__':
    if sys.argv[1:] == ['--restore']:
        restore()
    else:
        while True:
            update()
            time.sleep(10)
