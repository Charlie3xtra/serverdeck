import concurrent.futures
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time
import urllib.request
from metrics import collect_resources

UID = 10000
USER = 'user'
_cpu = None
_inventory = (0, [])
_network = (0, {})
EXCLUDED = {22, 53, 67, 631, 1053, 5353, 5355, 5900, 5905, 5970, 7890, 7891, 9090, 20241}
LABELS = {'new-api': 'New API', 'soul-garden': 'Soul Garden',
          'own-message-receiver': '消息接收', 'cf-speedtest': 'CF Speedtest',
          'collection-forms': '收藏表单', 'collection-pilot-web': 'Collection Pilot'}


def command(args, timeout=5, uid=None):
    try:
        identity = {'user': uid, 'group': uid} if uid is not None else {}
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                           **identity,
                           env={**os.environ, 'LC_ALL': 'C', 'SYSTEMD_COLORS': '0'})
        return p.stdout.strip() if p.returncode == 0 else ''
    except (OSError, subprocess.TimeoutExpired):
        return ''


def userctl(*args):
    return command(['env', f'XDG_RUNTIME_DIR=/run/user/{UID}',
                             f'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{UID}/bus',
                             'systemctl', '--user', *args], uid=UID if os.geteuid() == 0 else None)


def properties(unit, user=False):
    keys = ['Id', 'ActiveState', 'SubState', 'MainPID', 'MemoryCurrent', 'NRestarts']
    args = ['show', unit, '--no-pager', *sum((['-p', x] for x in keys), [])]
    value = userctl(*args) if user else command(['systemctl', *args])
    return dict(line.split('=', 1) for line in value.splitlines() if '=' in line)


def probe(url, proxy=None, interface=None):
    args = ['curl', '-4', '-s', '-o', '/dev/null', '--max-time', '4', '-w', '%{http_code} %{time_total}', url]
    args += ['--proxy', proxy] if proxy else ['--noproxy', '*']
    if interface:
        args += ['--interface', interface]
    start = time.monotonic()
    out = command(args, timeout=5).split()
    code = int(out[0]) if out and out[0].isdigit() else 0
    return {'ok': 200 <= code < 400 or code in (401, 403), 'http': code,
            'ms': round((time.monotonic() - start) * 1000), 'endpoint': url}


def inventory():
    global _inventory
    now = time.monotonic()
    if now - _inventory[0] < 20:
        return _inventory[1]
    sockets = command(['ss', '-H', '-lntp'])
    entries = {}
    for line in sockets.splitlines():
        match = re.search(r'pid=(\d+)', line)
        cols = line.split()
        if not match or len(cols) < 4:
            continue
        try:
            port = int(cols[3].rsplit(':', 1)[1])
            pid = int(match[1])
            if port in EXCLUDED or port < 1024:
                continue
            name = Path(f'/proc/{pid}/comm').read_text().strip()
            if name in ('agy', 'cloudflared', 'mihomo', 'Xvnc', 'wayvnc'):
                continue
            groups = Path(f'/proc/{pid}/cgroup').read_text()
            units = re.findall(r'/([^/\n]+\.service)', groups)
            unit = units[-1] if units else ''
            if unit.startswith(('user@', 'session-')):
                unit = ''
            user = '/user.slice/' in groups
            key = ('user:' if user else 'system:') + (unit or f'pid-{pid}')
            entry = entries.setdefault(key, {'id': key, 'unit': unit, 'user': user, 'pid': pid,
                                           'name': LABELS.get(unit.removesuffix('.service'), unit.removesuffix('.service') or name),
                                           'ports': [], 'state': 'running'})
            if port not in entry['ports']:
                entry['ports'].append(port)
        except (OSError, ValueError, IndexError):
            continue
    # Keep configured backends visible when they are stopped and no longer listen.
    for unit, user in [('new-api.service', False), ('soul-garden.service', False),
                       ('own-message-receiver.service', False), ('cf-speedtest.service', True),
                       ('collection-forms.service', True)]:
        key = ('user:' if user else 'system:') + unit
        if key not in entries:
            props = properties(unit, user)
            entries[key] = {'id': key, 'unit': unit, 'user': user, 'pid': int(props.get('MainPID', 0) or 0),
                            'name': LABELS.get(unit.removesuffix('.service'), unit), 'ports': [],
                            'state': props.get('ActiveState', 'unknown')}
    result = []
    for entry in entries.values():
        if entry['unit']:
            props = properties(entry['unit'], entry['user'])
            entry['state'] = props.get('ActiveState', 'unknown')
            value = props.get('MemoryCurrent', '')
            entry['memoryMiB'] = round(int(value) / 1024**2, 1) if value.isdigit() else None
            value = props.get('NRestarts', '')
            entry['restarts'] = int(value) if value.isdigit() else None
        entry['ports'].sort()
        if entry['ports']:
            port = next((p for p in entry['ports'] if p in (3000, 3001, 8787, 8443, 8989)), entry['ports'][0])
            # Authenticated HTTPS listeners still prove application responsiveness.
            if port == 8443:
                response = command(['curl', '-ks', '-o', '/dev/null', '--max-time', '2', '-w', '%{http_code}', f'https://127.0.0.1:{port}/'], 3)
                entry['http'] = int(response) if response.isdigit() else 0
            else:
                entry['http'] = probe(f'http://127.0.0.1:{port}/')['http']
            entry['healthy'] = entry['state'] in ('active', 'running') and (200 <= entry['http'] < 400 or entry['http'] in (401, 403))
        else:
            entry['http'] = None
            entry['healthy'] = entry['state'] == 'active'
        result.append(entry)
    _inventory = (now, sorted(result, key=lambda x: x['name'].lower()))
    return _inventory[1]


def network():
    global _network
    now = time.monotonic()
    if now - _network[0] < 30:
        return _network[1]
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        direct = pool.submit(probe, 'https://www.baidu.com/')
        proxy = pool.submit(probe, 'https://www.gstatic.com/generate_204', 'socks5h://127.0.0.1:7891')
        result = {'system': direct.result(), 'proxy': proxy.result()}
    result['checkedAt'] = time.time()
    _network = (now, result)
    return result


def collect():
    global _cpu
    values = list(map(int, Path('/proc/stat').read_text().splitlines()[0].split()[1:]))
    idle, total = values[3] + values[4], sum(values[:8])
    percent = 0 if _cpu is None or total == _cpu[1] else 100 * (1 - (idle - _cpu[0]) / (total - _cpu[1]))
    _cpu = idle, total
    memory = {}
    for line in Path('/proc/meminfo').read_text().splitlines():
        key, value = line.split(':', 1)
        memory[key] = int(value.split()[0])
    total_mem, available = memory['MemTotal'], memory['MemAvailable']
    temperature = []
    for zone in Path('/sys/class/thermal').glob('thermal_zone*'):
        try:
            if 'cpu' in (zone / 'type').read_text():
                temperature.append(int((zone / 'temp').read_text()) / 1000)
        except OSError:
            pass
    link = command(['iw', 'dev', 'wlan0', 'link'])
    ssid = re.search(r'SSID: (.+)', link)
    freq = re.search(r'freq: ([\d.]+)', link)
    signal = re.search(r'signal: (-?\d+)', link)
    ips = command(['ip', '-j', 'addr', 'show'])
    try:
        ip_devices = json.loads(ips)
        addresses = [x['local'] for dev in ip_devices if dev.get('ifname') == 'wlan0' for x in dev.get('addr_info', []) if x.get('family') == 'inet']
    except (ValueError, KeyError):
        addresses, ip_devices = [], []
    battery = Path('/sys/class/power_supply/qcom-battery/capacity')
    cloud = properties('cloudflared.service', True)
    clash = properties('mihomo.service')
    metrics = command(['curl', '-s', '--noproxy', '*', '--max-time', '2', 'http://127.0.0.1:20241/metrics'], 3)
    connections = re.findall(r'^cloudflared_tunnel_ha_connections(?:\{[^\n]*?\})? ([\d.]+)', metrics, re.M)
    agy = []
    for path in Path('/proc').glob('[0-9]*/comm'):
        try:
            if path.read_text().strip() == 'agy':
                agy.append(int(path.parent.name))
        except OSError:
            pass
    resources = collect_resources()
    for interface in resources['interfaces']:
        interface['addresses'] = [x['local'] for dev in ip_devices if dev.get('ifname') == interface['name'] for x in dev.get('addr_info', [])]
    try:
        account_probe = json.loads(Path('/home/user/.local/state/serverdeck/antigravity.json').read_text())
    except (OSError, ValueError):
        account_probe = {'status': 'not-tested'}
    return {'version': 1, 'timestamp': time.time(), 'hostname': socket.gethostname(), 'model': 'Xiaomi Mi 9',
            'uptime': float(Path('/proc/uptime').read_text().split()[0]),
            'cpuPercent': round(max(0, min(100, percent)), 1), 'temperatureC': round(max(temperature), 1) if temperature else None,
            'memory': {'totalMiB': round(total_mem / 1024), 'availableMiB': round(available / 1024),
                       'usedMiB': round((total_mem - available) / 1024),
                       'cachedMiB': round(memory.get('Cached', 0) / 1024),
                       'swapTotalMiB': round(memory.get('SwapTotal', 0) / 1024),
                       'swapUsedMiB': round((memory.get('SwapTotal', 0) - memory.get('SwapFree', 0)) / 1024),
                       'usedPercent': round(100 * (1 - available / total_mem), 1)},
            **resources,
            'batteryPercent': int(battery.read_text()) if battery.exists() else None,
            'wifi': {'ssid': ssid[1] if ssid else None, 'frequency': float(freq[1]) if freq else None,
                     'signal': int(signal[1]) if signal else None, 'addresses': addresses,
                     'rxLinkMbps': float(re.search(r'rx bitrate:\s*([\d.]+)', link)[1]) if re.search(r'rx bitrate:\s*([\d.]+)', link) else None,
                     'txLinkMbps': float(re.search(r'tx bitrate:\s*([\d.]+)', link)[1]) if re.search(r'tx bitrate:\s*([\d.]+)', link) else None},
            'backends': inventory(), 'network': network(),
            'cloudflare': {'state': cloud.get('ActiveState', 'unknown'),
                           'connections': int(sum(map(float, connections))) if connections else None},
            'clash': {'state': clash.get('ActiveState', 'unknown'), 'restarts': int(clash.get('NRestarts', 0) or 0)},
            'antigravity': {'processes': len(agy), 'accountProbe': account_probe,
                            'note': '账号检测为一次真实调用；显示最近检测时间'}}
