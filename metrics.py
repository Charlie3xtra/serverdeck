"""Low-cost local resource metrics. No active throughput tests or disk writes."""
import os
from pathlib import Path
import platform
import socket
import time

_traffic = {}


def read(path, default=None):
    try:
        return Path(path).read_text().strip()
    except (OSError, UnicodeError):
        return default


def number(path, scale=1):
    try:
        return round(float(read(path)) / scale, 2)
    except (TypeError, ValueError):
        return None


def filesystem(mount, stat=None):
    st = stat or os.statvfs(mount)
    unit = st.f_frsize or st.f_bsize
    total = st.f_blocks * unit
    used = (st.f_blocks - st.f_bfree) * unit
    available = st.f_bavail * unit
    return {'mount': mount, 'totalGiB': round(total / 1024**3, 2),
            'usedGiB': round(used / 1024**3, 2), 'freeGiB': round(available / 1024**3, 2),
            'reservedGiB': round(max(0, st.f_bfree - st.f_bavail) * unit / 1024**3, 2),
            'usedPercent': round(100 * used / (used + available), 1) if used + available else 0,
            'readOnly': bool(st.f_flag & getattr(os, 'ST_RDONLY', 1)),
            'inodesUsedPercent': round(100 * (st.f_files - st.f_ffree) / st.f_files, 1) if st.f_files else None}


def storage():
    mounts = ['/']
    types = {}
    for line in (read('/proc/self/mounts', '') or '').splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        mount = fields[1].replace('\\040', ' ').replace('\\011', '\t').replace('\\134', '\\')
        types[mount] = fields[2]
        if fields[2] in {'ext4', 'ext3', 'ext2', 'f2fs', 'btrfs', 'xfs', 'vfat', 'exfat'}:
            mounts.append(mount)
    result, seen = [], set()
    for mount in dict.fromkeys(mounts):
        try:
            device = os.stat(mount).st_dev
            if device in seen:
                continue
            row = filesystem(mount)
            row['filesystem'] = types.get(mount, 'unknown')
            seen.add(device)
            result.append(row)
        except OSError:
            continue
    return result


def rate(name, rx, tx, now):
    previous = _traffic.get(name)
    _traffic[name] = now, rx, tx
    if previous is None or now <= previous[0] or rx < previous[1] or tx < previous[2]:
        return None, None
    elapsed = now - previous[0]
    return round((rx - previous[1]) / elapsed), round((tx - previous[2]) / elapsed)


def interfaces():
    result = []
    now = time.monotonic()
    names = set()
    for interface in Path('/sys/class/net').glob('*'):
        if interface.name == 'lo':
            continue
        name = interface.name
        names.add(name)
        rx = number(interface / 'statistics/rx_bytes')
        tx = number(interface / 'statistics/tx_bytes')
        if rx is None or tx is None:
            continue
        down, up = rate(name, int(rx), int(tx), now)
        result.append({'name': name, 'state': read(interface / 'operstate', 'unknown'),
                       'rxBytes': int(rx), 'txBytes': int(tx), 'rxBytesPerSec': down, 'txBytesPerSec': up,
                       'rxErrors': number(interface / 'statistics/rx_errors'),
                       'txErrors': number(interface / 'statistics/tx_errors')})
    for name in set(_traffic) - names:
        _traffic.pop(name, None)
    return sorted(result, key=lambda x: (x['name'] != 'wlan0', x['name']))


def battery():
    for path in Path('/sys/class/power_supply').glob('*'):
        if read(path / 'type') != 'Battery':
            continue
        current = number(path / 'current_now')
        voltage = number(path / 'voltage_now')
        return {'percent': number(path / 'capacity'), 'status': read(path / 'status', 'Unknown'),
                'temperatureC': number(path / 'temp', 10), 'voltageV': round(voltage / 1000000, 2) if voltage is not None else None,
                'powerW': round(abs(current * voltage) / 10**12, 2) if current is not None and voltage is not None else None,
                'health': read(path / 'health'), 'cycleCount': number(path / 'cycle_count')}
    return {}


def system():
    release = {}
    for line in (read('/etc/os-release', '') or '').splitlines():
        if '=' in line:
            key, value = line.split('=', 1)
            release[key] = value.strip('"')
    frequencies = [number(p, 1000) for p in Path('/sys/devices/system/cpu/cpufreq').glob('policy*/scaling_cur_freq')]
    frequencies = [f for f in frequencies if f is not None]
    return {'os': release.get('PRETTY_NAME', platform.system()), 'kernel': platform.release(),
            'architecture': platform.machine(), 'cpuCores': os.cpu_count(),
            'loadAverage': [round(n, 2) for n in os.getloadavg()],
            'cpuFrequencyMHz': round(sum(frequencies) / len(frequencies)) if frequencies else None,
            'processCount': sum(1 for p in Path('/proc').glob('[0-9]*') if p.is_dir())}


def gateway():
    routes = []
    for line in (read('/proc/net/route', '') or '').splitlines()[1:]:
        fields = line.split()
        try:
            if fields[1] == '00000000' and int(fields[3], 16) & 3 == 3:
                routes.append((int(fields[6]), fields[0], socket.inet_ntoa(bytes.fromhex(fields[2])[::-1])))
        except (ValueError, IndexError, OSError):
            continue
    if not routes:
        return {}
    _, interface, address = min(routes)
    return {'interface': interface, 'gateway': address}


def collect_resources():
    disks = storage()
    return {'disk': disks[0] if disks else {}, 'storage': disks,
            'interfaces': interfaces(), 'battery': battery(), 'system': system(), 'route': gateway()}
