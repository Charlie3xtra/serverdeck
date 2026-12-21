#!/usr/bin/env python3
import fcntl
import json
import os
from pathlib import Path
import select
import signal
import socket
import struct
import sys
import threading
import time
import http.server
import ipaddress
from PIL import Image, ImageDraw, ImageFont
from health import collect

RUNTIME = Path('/run/serverdeck')
STOP = threading.Event()
STATE = {'screen': {'awake': False, 'remainingSec': 0, 'timeoutSec': 30}}
AWAKE_UNTIL = 0.0
LOCK = threading.Lock()
FONT = '/usr/share/fonts/noto/NotoSansCJK-Regular.ttc'


def render(status, width=1080, height=2340):
    image = Image.new('RGB', (width, height), '#000000')
    draw = ImageDraw.Draw(image)
    shift = int(time.time() // 5) % 7 - 3
    x = 64 + shift
    fonts = {n: ImageFont.truetype(FONT, n) for n in (28, 34, 42, 48, 60, 78)}
    def fit(value, size, max_width=940):
        value = str(value)
        while value and draw.textlength(value, font=fonts[size]) > max_width:
            value = value[:-2] + '…' if len(value) > 2 else ''
        return value
    def text(y, value, size=34, color='#b9c9c8'):
        draw.text((x, y), fit(value, size), font=fonts[size], fill=color)
    def amount(value, unit='GiB'):
        return f'{value:.1f} {unit}' if isinstance(value, (int, float)) else '—'
    def speed(value):
        if value is None: return '采样中'
        return f'{value / 1024**2:.1f} MiB/s' if value >= 1024**2 else f'{value / 1024:.1f} KiB/s'
    text(66, 'SERVERDECK  /  LIVE', 34, '#6be9bc')
    text(132, 'Mi 9 · 服务器', 78, '#edf7f3')
    wifi = status.get('wifi', {})
    text(250, ', '.join(wifi.get('addresses', [])) or '网络未连接', 48)
    freq = wifi.get('frequency') or 0
    text(324, f"{wifi.get('ssid') or '未连接'} · {'5 GHz' if freq > 4000 else '2.4 GHz'} · {wifi.get('signal', '—')} dBm")
    memory = status.get('memory', {})
    metrics = [('CPU', f"{status.get('cpuPercent', 0):.0f}%"),
               ('内存', f"{memory.get('usedPercent', 0):.0f}%"),
               ('温度', f"{status['temperatureC']:.0f}°" if status.get('temperatureC') is not None else '—')]
    for i, (label, value) in enumerate(metrics):
        left, y = x + i * 318, 404
        draw.rounded_rectangle((left, y, left + 294, y + 178), radius=26, fill='#091510')
        draw.text((left + 24, y + 16), label, font=fonts[34], fill='#7d9a8b')
        draw.text((left + 24, y + 65), value, font=fonts[60], fill='#e8f6ed')
    disks = status.get('storage') or [status.get('disk', {})]
    visible = disks[:1]
    if len(disks) > 1:
        visible.append(disks[1 + int(time.time() // 8) % (len(disks) - 1)])
    for i, disk in enumerate(visible):
        y = 618 + i * 110
        label = '系统存储' if disk.get('mount', '/') == '/' else disk.get('mount', '存储')
        text(y, f"{label}  {amount(disk.get('usedGiB'))} / {amount(disk.get('totalGiB'))} · 可用 {amount(disk.get('freeGiB'))}")
        draw.rounded_rectangle((x, y + 65, x + 944, y + 77), radius=6, fill='#14251e')
        used = max(0, min(100, disk.get('usedPercent') or 0))
        if used: draw.rounded_rectangle((x, y + 65, x + max(12, 944 * used / 100), y + 77), radius=6, fill='#eab56e' if used >= 85 else '#4e9e7b')
    text(860, f"内存 {amount(memory.get('usedMiB'), 'MiB')} / {amount(memory.get('totalMiB'), 'MiB')} · 可用 {amount(memory.get('availableMiB'), 'MiB')}")
    text(916, f"交换空间 {amount(memory.get('swapUsedMiB'), 'MiB')} / {amount(memory.get('swapTotalMiB'), 'MiB')}", 28, '#7d9a8b')
    interface = next((n for n in status.get('interfaces', []) if n.get('name') == 'wlan0'), {})
    text(994, f"↓ {speed(interface.get('rxBytesPerSec'))}    ↑ {speed(interface.get('txBytesPerSec'))}", 42, '#d2e9dd')
    text(1062, f"本次开机流量  收 {amount(interface.get('rxBytes', 0) / 1024**3)} · 发 {amount(interface.get('txBytes', 0) / 1024**3)}", 28, '#7d9a8b')
    cloud, clash, network = status.get('cloudflare', {}), status.get('clash', {}), status.get('network', {})
    rows = [
        ('CF Tunnel', f"{cloud.get('connections')} 条连接" if cloud.get('connections') is not None else cloud.get('state', '未知'), cloud.get('state') == 'active' and bool(cloud.get('connections'))),
        ('Clash / 代理', '连通' if network.get('proxy', {}).get('ok') else '未验证或不可达', clash.get('state') == 'active' and network.get('proxy', {}).get('ok')),
        ('网络出口', f"HTTP {network.get('system', {}).get('http', '—')} · {network.get('system', {}).get('ms', '—')} ms", network.get('system', {}).get('ok')),
        ('Antigravity', '最近检测成功' if status.get('antigravity', {}).get('accountProbe', {}).get('status') == 'ok' else '账号未验证', None)]
    for i, (label, value, ok) in enumerate(rows):
        y = 1150 + i * 82
        draw.ellipse((x, y + 18, x + 14, y + 32), fill='#6be9bc' if ok else '#eab56e' if ok is False else '#82958a')
        draw.text((x + 34, y), label, font=fonts[42], fill='#edf7f3')
        draw.text((x + 440, y + 5), fit(value, 34, 500), font=fonts[34], fill='#a1b5a9')
    backends = status.get('backends', [])
    pages = max(1, (len(backends) + 5) // 6)
    page = int(time.time() // 8) % pages
    text(1512, f'后端服务  {sum(bool(b.get("healthy")) for b in backends)} / {len(backends)}' + (f' · {page + 1}/{pages}' if pages > 1 else ''), 42, '#edf7f3')
    for i, entry in enumerate(backends[page * 6:(page + 1) * 6]):
        y = 1590 + i * 64
        draw.text((x, y), fit(entry.get('name', '?'), 34, 510), font=fonts[34], fill='#b9c9c8')
        value = entry.get('memoryMiB')
        detail = (f'{value:.0f} MiB · ' if isinstance(value, (int, float)) else '') + (str(entry.get('http')) if entry.get('http') else entry.get('state', '?'))
        draw.text((x + 550, y), fit(detail, 28, 400), font=fonts[28], fill='#6be9bc' if entry.get('healthy') else '#eab56e')
    battery = status.get('battery', {})
    charging = {'Charging': '充电中', 'Discharging': '放电中', 'Full': '已充满', 'Not charging': '未充电'}.get(battery.get('status'), '未知')
    text(2014, f"电量 {battery.get('percent', status.get('batteryPercent', '—'))}% · {charging} · 电池 {battery.get('temperatureC', '—')}°C")
    system = status.get('system', {})
    load = ' / '.join(str(v) for v in system.get('loadAverage', [])) or '—'
    text(2076, f"负载 {load} · {system.get('processCount', '—')} 个进程", 28, '#7d9a8b')
    up = status.get('uptime', 0)
    text(2132, f"运行 {int(up // 86400)}天 {int(up % 86400 // 3600)}时 · {system.get('kernel', '—')}", 28, '#7d9a8b')
    text(2202, time.strftime('%H:%M:%S') + ' · 30 秒自动熄屏', 42, '#e2eee5')
    text(2274, '电源键 · 显示 / 熄屏', 34, '#648373')
    return image


class Framebuffer:
    def __init__(self):
        self.fd = os.open('/dev/fb0', os.O_RDWR)
        info = bytearray(160)
        fcntl.ioctl(self.fd, 0x4600, info)
        self.width, self.height = struct.unpack_from('II', info)
        self.xoffset, self.yoffset, bpp = struct.unpack_from('III', info, 16)
        if bpp != 32:
            raise RuntimeError('Expected 32-bit framebuffer')
        red = struct.unpack_from('I', info, 32)[0]
        self.format = 'BGRX' if red == 16 else 'RGBX'
        self.stride = int(Path('/sys/class/graphics/fb0/stride').read_text())
        virtual_height = int(Path('/sys/class/graphics/fb0/virtual_size').read_text().split(',')[1])
        if self.xoffset != 0 or self.width * 4 > self.stride or self.yoffset + self.height > virtual_height:
            raise RuntimeError('Unsupported framebuffer geometry')
        self.backlight = next((x / 'brightness' for x in Path('/sys/class/backlight').glob('*')), None)
        self.brightness = 70
        self.tty = os.open('/dev/tty1', os.O_RDWR | os.O_NOCTTY)
        fcntl.ioctl(self.tty, 0x4b3a, 1)  # KD_GRAPHICS: console text cannot replace this screen.

    def draw(self, image):
        if image.size != (self.width, self.height):
            raise ValueError('Image size must match the framebuffer')
        raw = image.tobytes('raw', self.format)
        row = self.width * 4
        # fb_write also reports damage to DRM; a GEM mmap write does not.
        frame = bytearray(self.stride * self.height)
        for y in range(self.height):
            frame[y * self.stride:y * self.stride + row] = raw[y * row:(y + 1) * row]
        data = memoryview(frame)
        offset = self.yoffset * self.stride
        while data:
            count = os.pwrite(self.fd, data, offset)
            if count <= 0:
                raise OSError('Framebuffer write made no progress')
            offset += count
            data = data[count:]

    def blank(self, value):
        if value:
            self.draw(Image.new('RGB', (self.width, self.height)))
            self.set_brightness(0)
        try:
            fcntl.ioctl(self.fd, 0x4611, 4 if value else 0)
        except OSError:
            pass

    def set_brightness(self, value):
        try:
            if not self.backlight:
                return
            descriptor = os.open(self.backlight, os.O_WRONLY)
            try:
                os.write(descriptor, (str(value) + '\n').encode())
            finally:
                os.close(descriptor)
        except OSError as exc:
            # Some DRM backlights reject writes while the panel is powered down.
            print(f'backlight update: {exc}', flush=True)


def toggle(action='toggle'):
    global AWAKE_UNTIL
    with LOCK:
        on = AWAKE_UNTIL > time.monotonic()
        AWAKE_UNTIL = time.monotonic() + 30 if action == 'on' or action == 'toggle' and not on else 0


def control():
    path = RUNTIME / 'control.sock'
    path.unlink(missing_ok=True)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    os.chown(path, 0, 10000)
    os.chmod(path, 0o660)
    listener.listen(4)
    listener.settimeout(1)
    while not STOP.is_set():
        try:
            peer, _ = listener.accept()
        except socket.timeout:
            continue
        with peer:
            peer.settimeout(2)
            try:
                data = json.loads(peer.recv(1024))
                action = data.get('screen')
                if action not in ('on', 'off', 'toggle'):
                    raise ValueError('Unknown action')
                toggle(action)
                peer.sendall(b'{"ok":true}\n')
            except (ValueError, OSError):
                pass
    listener.close()


def discovery():
    class Handler(http.server.BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(2)
        def do_GET(self):
            if self.path != '/.well-known/serverdeck' or not ipaddress.ip_address(self.client_address[0]).is_private:
                self.send_error(404)
                return
            # Public LAN discovery metadata only. All control and status use SSH.
            payload = json.dumps({'service': 'serverdeck', 'version': 1, 'name': socket.gethostname(),
                                  'model': 'Xiaomi Mi 9', 'sshPort': 22}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        def log_message(self, *_):
            pass
    server = http.server.ThreadingHTTPServer(('0.0.0.0', 5970), Handler)
    server.timeout = 1
    while not STOP.is_set():
        server.handle_request()
    server.server_close()


def sample():
    while not STOP.is_set():
        start = time.monotonic()
        try:
            state = collect()
            with LOCK:
                state['screen'] = {'awake': AWAKE_UNTIL > time.monotonic(),
                                   'remainingSec': max(0, round(AWAKE_UNTIL - time.monotonic())), 'timeoutSec': 30}
                STATE.clear()
                STATE.update(state)
            temp = RUNTIME / 'status.tmp'
            temp.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
            os.chmod(temp, 0o644)
            temp.replace(RUNTIME / 'status.json')
        except Exception as exc:
            print(f'health sampling failed: {type(exc).__name__}: {exc}', flush=True)
        STOP.wait(max(1, 5 - (time.monotonic() - start)))


def main():
    if len(sys.argv) == 3 and sys.argv[1] == '--preview':
        render(collect()).save(sys.argv[2])
        return
    RUNTIME.mkdir(mode=0o755, exist_ok=True)
    framebuffer = Framebuffer()
    framebuffer.blank(True)
    power = os.open('/dev/input/event0', os.O_RDONLY | os.O_NONBLOCK)
    fcntl.ioctl(power, 0x40044590, 1)
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: STOP.set())
    threading.Thread(target=control, daemon=True).start()
    threading.Thread(target=discovery, daemon=True).start()
    threading.Thread(target=sample, daemon=True).start()
    was_awake = False
    last_frame = 0
    event_size = struct.calcsize('llHHI')
    try:
        while not STOP.is_set():
            ready, _, _ = select.select([power], [], [], .2)
            if ready:
                events = os.read(power, event_size * 32)
                for offset in range(0, len(events) - event_size + 1, event_size):
                    _, _, kind, code, value = struct.unpack_from('llHHI', events, offset)
                    if kind == 1 and code == 116 and value == 1:
                        toggle()
            now = time.monotonic()
            with LOCK:
                awake = AWAKE_UNTIL > now
                status = dict(STATE)
            if awake and not was_awake:
                # Power the panel first, then replace stale pixels while dark.
                framebuffer.blank(False)
            if awake and (not was_awake or now - last_frame >= 3):
                framebuffer.draw(render(status, framebuffer.width, framebuffer.height))
                last_frame = now
                if not was_awake:
                    framebuffer.set_brightness(framebuffer.brightness)
            if not awake and was_awake:
                framebuffer.blank(True)
            was_awake = awake
    finally:
        framebuffer.blank(True)
        fcntl.ioctl(power, 0x40044590, 0)
        os.close(power)


if __name__ == '__main__':
    main()
