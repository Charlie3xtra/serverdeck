"""Private, persistent defaults for the on-demand Xfce desktop only."""
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, tostring
import hashlib
import subprocess


def prepare_desktop(env, runtime, width, height):
    from PIL import Image, ImageDraw, ImageFont
    home = Path.home()
    config = home / '.config/serverdeck-desktop'
    env['XDG_CONFIG_HOME'] = str(config)
    env['XDG_CACHE_HOME'] = str(home / '.cache/serverdeck-desktop')
    env['GTK_THEME'] = 'Adwaita:dark'
    channels = config / 'xfce4/xfconf/xfce-perchannel-xml'
    channels.mkdir(parents=True, exist_ok=True)

    def channel(name, properties):
        target = channels / (name + '.xml')
        if target.exists():
            return
        root = Element('channel', {'name': name, 'version': '1.0'})
        for path, kind, value in properties:
            parent = root
            parts = path.strip('/').split('/')
            for part in parts[:-1]:
                found = next((p for p in parent if p.get('name') == part), None)
                parent = found if found is not None else SubElement(parent, 'property', {'name': part, 'type': 'empty'})
            prop = SubElement(parent, 'property', {'name': parts[-1], 'type': kind})
            if kind == 'array':
                for item in value:
                    SubElement(prop, 'value', {'type': 'int', 'value': str(item)})
            else:
                prop.set('value', str(value))
        target.write_bytes(tostring(root, encoding='utf-8', xml_declaration=True))

    channel('xfce4-panel', [
        ('/configver', 'int', 2), ('/panels', 'array', [1]),
        ('/panels/dark-mode', 'bool', 'true'),
        ('/panels/panel-1/position', 'string', 'p=10;x=0;y=0'),
        ('/panels/panel-1/position-locked', 'bool', 'true'),
        ('/panels/panel-1/size', 'uint', 42), ('/panels/panel-1/length', 'uint', 100),
        ('/panels/panel-1/plugin-ids', 'array', [1, 2, 3, 4, 5]),
        ('/plugins/plugin-1', 'string', 'applicationsmenu'),
        ('/plugins/plugin-1/show-button-title', 'bool', 'true'),
        ('/plugins/plugin-1/button-title', 'string', '应用程序'),
        ('/plugins/plugin-1/button-icon', 'string', 'org.xfce.panel.applicationsmenu'),
        ('/plugins/plugin-2', 'string', 'showdesktop'),
        ('/plugins/plugin-3', 'string', 'tasklist'),
        ('/plugins/plugin-3/expand', 'bool', 'true'),
        ('/plugins/plugin-4', 'string', 'separator'),
        ('/plugins/plugin-4/expand', 'bool', 'true'),
        ('/plugins/plugin-4/style', 'uint', 0),
        ('/plugins/plugin-5', 'string', 'clock'),
        ('/plugins/plugin-5/digital-format', 'string', '%a %H:%M'),
    ])
    channel('xsettings', [('/Net/ThemeName', 'string', 'Adwaita-dark'),
                         ('/Net/IconThemeName', 'string', 'Adwaita'),
                         ('/Gtk/FontName', 'string', 'Sans 10')])
    channel('xfwm4', [('/general/theme', 'string', 'Default'),
                      ('/general/use_compositing', 'bool', 'false'),
                      ('/general/workspace_count', 'int', 1)])

    wallpaper = runtime / 'wallpaper.png'
    image = Image.new('RGB', (width, height), '#101b21')
    draw = ImageDraw.Draw(image)
    for y in range(height):
        ratio = y / height
        draw.line((0, y, width, y), fill=(int(13 + ratio * 7), int(23 + ratio * 14), int(28 + ratio * 12)))
    font_path = next((p for p in ('/usr/share/fonts/dejavu/DejaVuSans.ttf',
                                  '/usr/share/fonts/ttf-dejavu/DejaVuSans.ttf',
                                  '/usr/share/fonts/noto/NotoSansCJK-Regular.ttc') if Path(p).exists()), '')
    try:
        title = ImageFont.truetype(font_path, max(28, width // 32))
        subtitle = ImageFont.truetype(font_path, max(14, width // 100))
    except OSError:
        title = subtitle = ImageFont.load_default()
    x, y = width * .38, height * .4
    draw.rounded_rectangle((x, y - 30, x + 48, y - 24), radius=3, fill='#72dfbc')
    draw.text((x, y), 'ServerDeck', font=title, fill='#dcece5')
    draw.text((x, y + max(50, width // 24)), 'Mi 9  /  Xfce workspace', font=subtitle, fill='#89a89e')
    image.save(wallpaper)
    # Xvnc's XRandR output is VNC-0. Both screen and monitor defaults cover
    # xfdesktop versions with either per-monitor or legacy property lookup.
    desktop_properties = [('/desktop-icons/style', 'int', 2),
                          ('/desktop-icons/file-icons/show-home', 'bool', 'true'),
                          ('/desktop-icons/file-icons/show-filesystem', 'bool', 'true'),
                          ('/desktop-icons/file-icons/show-removable', 'bool', 'false'),
                          ('/desktop-icons/file-icons/show-device-volumes', 'bool', 'false'),
                          ('/desktop-icons/file-icons/show-unknown-volumes', 'bool', 'false'),
                          ('/desktop-icons/file-icons/show-trash', 'bool', 'false')]
    for monitor in ('monitorVNC-0', 'monitor0'):
        base = '/backdrop/screen0/' + monitor + '/workspace0/'
        desktop_properties += [(base + 'last-image', 'string', str(wallpaper)),
                               (base + 'image-style', 'int', 5)]
    channel('xfce4-desktop', desktop_properties)

    desktop = home / 'ServerDeck Desktop'
    desktop.mkdir(exist_ok=True)
    # Keep existing personal Desktop and its shortcuts untouched.
    directories = config / 'user-dirs.dirs'
    if not directories.exists():
        directories.write_text('XDG_DESKTOP_DIR="$HOME/ServerDeck Desktop"\n')
    shortcuts = [
        ('Files', 'Files', '文件管理器', 'Thunar', 'system-file-manager'),
        ('Editor', 'Text editor', '文本编辑器', 'mousepad', 'accessories-text-editor'),
        ('Terminal', 'Terminal', '终端', 'xfce4-terminal', 'utilities-terminal'),
        ('Settings', 'Settings', '桌面设置', 'xfce4-settings-manager', 'org.xfce.settings.manager'),
        ('Disconnect', 'Close desktop', '关闭远程桌面', '/usr/local/bin/serverdeck desktop stop', 'system-log-out'),
    ]
    installed = []
    for filename, name, chinese, command, icon in shortcuts:
        target = desktop / (filename + '.desktop')
        content = ('[Desktop Entry]\nType=Application\nName=' + name + '\nName[zh_CN]=' + chinese +
                   '\nExec=' + command + '\nIcon=' + icon + '\nTerminal=false\n')
        if not target.exists():
            target.write_text(content)
            target.chmod(0o755)
        elif filename == 'Settings' and target.read_text() == content.replace('org.xfce.settings.manager', 'preferences-desktop'):
            target.write_text(content)
        installed.append((target, content))
    return installed


def register_shortcuts(shortcuts, env):
    # Register only the exact launchers authored above. Edited or foreign
    # launchers retain Xfce's usual confirmation behavior.
    for target, content in shortcuts:
        if target.read_text() == content:
            checksum = hashlib.sha256(content.encode()).hexdigest()
            subprocess.run(['gio', 'set', '-t', 'string', str(target),
                            'metadata::xfce-exe-checksum', checksum],
                           env=env, check=True, timeout=5)
