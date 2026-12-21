#!/usr/bin/env python3
import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import secrets
from desktop_config import prepare_desktop, register_shortcuts

DISPLAY = ':20'
PORT = 5905


def run_desktop(width, height, session_id):
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')) / 'serverdeck-desktop'
    runtime.mkdir(mode=0o700, exist_ok=True)
    authority = runtime / 'Xauthority'
    authority.touch(mode=0o600)
    subprocess.run(['xauth', '-f', str(authority), 'add', DISPLAY, '.', secrets.token_hex(16)], check=True, stdout=subprocess.DEVNULL)
    env = {**os.environ, 'DISPLAY': DISPLAY, 'XAUTHORITY': str(authority),
           'GDK_BACKEND': 'x11', 'QT_QPA_PLATFORM': 'xcb', 'XDG_SESSION_TYPE': 'x11',
           'XDG_CURRENT_DESKTOP': 'XFCE', 'DESKTOP_SESSION': 'serverdeck-xfce',
           'LANG': 'zh_CN.UTF-8', 'LC_MESSAGES': 'zh_CN.UTF-8',
           'XDG_MENU_PREFIX': 'xfce-', 'GIO_USE_VOLUME_MONITOR': 'unix', 'GTK_USE_PORTAL': '0'}
    env.pop('WAYLAND_DISPLAY', None)
    shortcuts = prepare_desktop(env, runtime, width, height)
    # dbus-run-session starts before we select the private display/config.
    # Activated Xfce/Thunar helpers must inherit this session, never :0.
    subprocess.run(['dbus-update-activation-environment',
                    'DISPLAY', 'XAUTHORITY', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME',
                    'XDG_CURRENT_DESKTOP', 'XDG_MENU_PREFIX', 'DESKTOP_SESSION',
                    'GDK_BACKEND', 'QT_QPA_PLATFORM', 'GTK_THEME', 'GTK_USE_PORTAL',
                    'GIO_USE_VOLUME_MONITOR', 'LANG', 'LC_MESSAGES', 'WAYLAND_DISPLAY='],
                   env=env, check=True)
    register_shortcuts(shortcuts, env)
    children = []
    stop = False
    def end(*_):
        nonlocal stop
        stop = True
    signal.signal(signal.SIGTERM, end)
    signal.signal(signal.SIGINT, end)
    try:
        vnc = subprocess.Popen(['Xvnc', DISPLAY, '-geometry', f'{width}x{height}', '-depth', '24',
                                '-rfbport', str(PORT), '-localhost', 'yes', '-SecurityTypes', 'None',
                                '-auth', str(authority), '-nolisten', 'tcp', '-once',
                                '-MaxDisconnectionTime', '30', '-desktop', 'ServerDeck · Mi 9'], env=env)
        children.append(vnc)
        for _ in range(60):
            if vnc.poll() is not None:
                raise RuntimeError('Xvnc failed to start')
            if Path('/tmp/.X11-unix/X20').exists():
                break
            time.sleep(.1)
        for command in (['xfsettingsd', '--no-daemon'], ['xfwm4', '--compositor=off'],
                        ['xfdesktop'], ['xfce4-panel', '--disable-wm-check']):
            children.append(subprocess.Popen(command, env=env))
        (runtime / 'session.json').write_text(json.dumps({'width': width, 'height': height, 'port': PORT, 'pid': os.getpid(), 'sessionId': session_id}))
        while not stop and vnc.poll() is None:
            time.sleep(.3)
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
        authority.unlink(missing_ok=True)
        (runtime / 'session.json').unlink(missing_ok=True)


def ctl(*args):
    return subprocess.run(['systemctl', '--user', *args], capture_output=True, text=True)


def main():
    parser = argparse.ArgumentParser(prog='serverdeck')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('status')
    sub.add_parser('agy-probe')
    screen = sub.add_parser('screen')
    screen.add_argument('action', choices=['on', 'off', 'toggle'])
    desktop = sub.add_parser('desktop')
    desktop.add_argument('action', choices=['start', 'stop', 'status'])
    desktop.add_argument('--width', type=int, default=1600)
    desktop.add_argument('--height', type=int, default=900)
    desktop.add_argument('--session-id')
    runner = sub.add_parser('_run')
    runner.add_argument('--width', type=int, required=True)
    runner.add_argument('--height', type=int, required=True)
    runner.add_argument('--session-id', required=True)
    args = parser.parse_args()
    if args.command == 'status':
        state = json.loads(Path('/run/serverdeck/status.json').read_text())
        state['ageSec'] = round(time.time() - state['timestamp'], 1)
        print(json.dumps(state, ensure_ascii=False))
    elif args.command == 'agy-probe':
        if os.geteuid() == 0:
            raise RuntimeError('Run this probe as the configured user, not root')
        target = Path.home() / '.local/state/serverdeck/antigravity.json'
        target.parent.mkdir(parents=True, exist_ok=True)
        started = time.time()
        process = subprocess.Popen(['/usr/local/bin/agy', '-p', 'Reply exactly OK. Do not use tools.', '--output-format', 'json'],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            output, _ = process.communicate(timeout=50)
            response = json.loads(output)
            ok = process.returncode == 0 and response.get('status') == 'SUCCESS' and response.get('response', '').strip() == 'OK'
        except (subprocess.TimeoutExpired, ValueError):
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            ok = False
        result = {'status': 'ok' if ok else 'failed', 'checkedAt': time.time(), 'durationSec': round(time.time() - started, 2)}
        target.write_text(json.dumps(result))
        print(json.dumps(result))
    elif args.command == 'screen':
        with socket.socket(socket.AF_UNIX) as peer:
            peer.settimeout(3)
            peer.connect('/run/serverdeck/control.sock')
            peer.sendall(json.dumps({'screen': args.action}).encode())
            print(peer.recv(1024).decode().strip())
    elif args.command == '_run':
        run_desktop(args.width, args.height, args.session_id)
    else:
        os.environ.setdefault('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')
        os.environ.setdefault('DBUS_SESSION_BUS_ADDRESS', f"unix:path={os.environ['XDG_RUNTIME_DIR']}/bus")
        if args.action == 'stop':
            if args.session_id:
                info = Path(os.environ['XDG_RUNTIME_DIR']) / 'serverdeck-desktop/session.json'
                current = json.loads(info.read_text()) if info.exists() else {}
                if current.get('sessionId') != args.session_id:
                    print('{"ok":true,"active":false,"alreadyReleased":true}')
                    return
            ctl('stop', 'serverdeck-desktop.service')
            print('{"ok":true,"active":false}')
        elif args.action == 'status':
            print(json.dumps({'active': ctl('is-active', '--quiet', 'serverdeck-desktop.service').returncode == 0}))
        else:
            if not 800 <= args.width <= 3840 or not 600 <= args.height <= 2160:
                parser.error('Resolution must be between 800x600 and 3840x2160')
            lock_path = Path(os.environ['XDG_RUNTIME_DIR']) / 'serverdeck-desktop.lock'
            with lock_path.open('w') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if ctl('is-active', '--quiet', 'serverdeck-desktop.service').returncode == 0:
                    raise RuntimeError('已有桌面会话，请先关闭原客户端；异常中断的会话会在 30 秒内释放')
                else:
                    session_id = secrets.token_hex(16)
                    ctl('reset-failed', 'serverdeck-desktop.service')
                    result = subprocess.run(['systemd-run', '--user', '--unit=serverdeck-desktop', '--collect',
                                             '--property=KillMode=control-group', '--property=TimeoutStopSec=8',
                                             '--property=MemoryMax=768M',
                                             '/usr/bin/dbus-run-session', '--', '/usr/bin/python3', __file__, '_run',
                                             '--width', str(args.width), '--height', str(args.height), '--session-id', session_id], capture_output=True, text=True)
                    if result.returncode:
                        raise RuntimeError(result.stderr.strip())
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    # Don't connect to RFB here: -once would treat a probe as the viewer.
                    listening = subprocess.run(['ss', '-H', '-lnt'], capture_output=True, text=True).stdout
                    info = Path(os.environ['XDG_RUNTIME_DIR']) / 'serverdeck-desktop/session.json'
                    if f':{PORT} ' in listening and info.exists():
                        print(json.dumps({'ok': True, 'port': PORT, 'security': 'ssh-tunnel', 'width': args.width, 'height': args.height, 'sessionId': session_id}))
                        return
                    time.sleep(.2)
                ctl('stop', 'serverdeck-desktop.service')
                raise RuntimeError('Remote desktop did not start in time')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False))
        sys.exit(1)
