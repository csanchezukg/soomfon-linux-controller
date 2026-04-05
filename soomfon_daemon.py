#!/usr/bin/env python3
"""
Soomfon Stream Controller SE — Linux daemon
VID=1500, PID=3001

Button 1: Google Chrome
Button 2: Terminal (Ptyxis)
Physical buttons: media controls (play/pause, prev, next)
Knobs: volume
"""

import io, os, struct, subprocess, sys, threading, time, traceback

import usb.core, usb.util
import gi
gi.require_version('Rsvg', '2.0')
from gi.repository import Rsvg
import cairo
from PIL import Image, ImageDraw, ImageFont

# ── USB constants ────────────────────────────────────────────────────────────────
VID       = 0x1500
PID       = 0x3001
IFACE     = 0
EP_OUT    = 0x03
EP_IN     = 0x82
PKT       = 1024       # OUT endpoint MaxPacketSize
IN_PKT    = 512        # IN  endpoint MaxPacketSize
IMG_SIZE  = 64
KEEPALIVE = 4          # seconds between CONNECT packets

# ── Button codes ─────────────────────────────────────────────────────────────────
# LCD display buttons
DISPLAY = {0x01, 0x02, 0x03, 0x04, 0x05, 0x06}
B1, B2, B3, B4, B5, B6 = 0x01, 0x02, 0x03, 0x04, 0x05, 0x06

# Physical side buttons
BTN_PLAY   = 0x25   # left
BTN_PREV   = 0x30   # center
BTN_NEXT   = 0x31   # right

# Knobs
KNOB_TOP_PRESS  = 0x35
KNOB_BL_PRESS   = 0x33
KNOB_BR_PRESS   = 0x34
KNOB_TOP_CW     = 0x51;  KNOB_TOP_CCW  = 0x50
KNOB_BL_CW      = 0x91;  KNOB_BL_CCW  = 0x90
KNOB_BR_CW      = 0x61;  KNOB_BR_CCW  = 0x60

# ── Protocol helpers ──────────────────────────────────────────────────────────────

def crt(cmd: str, *args: int) -> bytes:
    """
    Build a 1024-byte CRT command packet.
    Layout: "CRT" \x00\x00 <cmd> \x00\x00 [args...] [zeros...]
    """
    buf = bytearray(PKT)
    buf[0:3] = b'CRT'
    cmd_b = cmd.encode()
    buf[5:5 + len(cmd_b)] = cmd_b
    off = 5 + len(cmd_b) + 2        # skip two null bytes after command
    for i, a in enumerate(args):
        buf[off + i] = a
    return bytes(buf)

def _connect() -> bytes:
    return crt('CONNECT')

# ── Image helpers ─────────────────────────────────────────────────────────────────

def _to_jpeg(img: Image.Image) -> bytes:
    img = img.convert('RGB').resize((IMG_SIZE, IMG_SIZE), Image.LANCZOS)
    img = img.rotate(-90)
    buf = io.BytesIO()
    img.save(buf, 'JPEG', quality=100)
    return buf.getvalue()

def _svg_icon(svg_path: str, bg=(20, 20, 20), pad=10) -> Image.Image:
    handle = Rsvg.Handle.new_from_file(svg_path)
    handle.set_stylesheet(b'* { color: white; fill: white; }')
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, IMG_SIZE, IMG_SIZE)
    ctx = cairo.Context(surface)
    ctx.set_source_rgb(*[c / 255 for c in bg])
    ctx.paint()
    vp = Rsvg.Rectangle()
    vp.x = vp.y = pad
    vp.width = vp.height = IMG_SIZE - 2 * pad
    handle.render_document(ctx, vp)
    return Image.frombuffer(
        'RGBA', (IMG_SIZE, IMG_SIZE),
        bytes(surface.get_data()), 'raw', 'BGRA', 0, 1
    ).convert('RGB')

def _png_on_bg(png_path: str, bg=(255, 255, 255)) -> Image.Image:
    icon = Image.open(png_path).convert('RGBA').resize(
        (IMG_SIZE - 8, IMG_SIZE - 8), Image.LANCZOS)
    out = Image.new('RGB', (IMG_SIZE, IMG_SIZE), bg)
    out.paste(icon, (4, 4), mask=icon.split()[3])
    return out

def _text_image(text: str, bg=(20, 20, 20), fg=(255, 255, 255)) -> Image.Image:
    img = Image.new('RGB', (IMG_SIZE, IMG_SIZE), bg)
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype(
            '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', 13)
    except Exception:
        font = ImageFont.load_default()
    words = text.split()
    lines, cur = [], ''
    for w in words:
        test = (cur + ' ' + w).strip()
        if draw.textbbox((0, 0), test, font=font)[2] <= IMG_SIZE - 8 and cur:
            cur = test
        elif not cur:
            cur = w
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    total = sum(draw.textbbox((0, 0), l, font=font)[3] for l in lines) + 3 * max(0, len(lines) - 1)
    y = (IMG_SIZE - total) // 2
    for l in lines:
        bb = draw.textbbox((0, 0), l, font=font)
        draw.text(((IMG_SIZE - (bb[2] - bb[0])) // 2, y), l, font=font, fill=fg)
        y += bb[3] - bb[1] + 3
    return img

# ── Media control ─────────────────────────────────────────────────────────────────

def _mpris(method: str):
    try:
        r = subprocess.run(
            ['dbus-send', '--session', '--print-reply',
             '--dest=org.freedesktop.DBus', '/org/freedesktop/DBus',
             'org.freedesktop.DBus.ListNames'],
            capture_output=True, text=True, timeout=2)
        players = [l.strip().strip('"')
                   for l in r.stdout.splitlines()
                   if 'org.mpris.MediaPlayer2.' in l]
        if not players:
            return
        subprocess.Popen(
            ['dbus-send', '--session', '--print-reply',
             f'--dest={players[0]}', '/org/mpris/MediaPlayer2',
             f'org.mpris.MediaPlayer2.Player.{method}'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        print(f'[media] {e}')

def vol(delta: int):
    sign = '+' if delta > 0 else '-'
    subprocess.Popen(['pactl', 'set-sink-volume', '@DEFAULT_SINK@',
                      f'{sign}{abs(delta)}%'],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def vol_mute():
    subprocess.Popen(['pactl', 'set-sink-mute', '@DEFAULT_SINK@', 'toggle'],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

# ── Button config ─────────────────────────────────────────────────────────────────

BUTTON_CONFIGS = {
    B1: {
        'label':  'Chrome',
        'image':  lambda: _png_on_bg(
            '/usr/share/icons/hicolor/64x64/apps/google-chrome.png',
            bg=(255, 255, 255)),
        'action': lambda: subprocess.Popen(
            ['google-chrome'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
    },
    B2: {
        'label':  'Terminal',
        'image':  lambda: _png_on_bg(
            '/usr/share/icons/Yaru/48x48@2x/apps/gnome-terminal.png',
            bg=(30, 30, 30)),
        'action': lambda: subprocess.Popen(
            ['ptyxis', '--new-window'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
    },
    B3: {
        'label':  'Telegram',
        'image':  lambda: _png_on_bg(
            '/var/lib/flatpak/exports/share/icons/hicolor/64x64/apps/org.telegram.desktop.png',
            bg=(36, 161, 222)),
        'action': lambda: subprocess.Popen(
            ['flatpak', 'run', 'org.telegram.desktop'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
    },
    B4: {
        'label':  'Settings',
        'image':  lambda: _png_on_bg(
            '/usr/share/icons/Yaru/48x48@2x/apps/gnome-control-center.png',
            bg=(20, 20, 20)),
        'action': lambda: subprocess.Popen(
            ['gnome-control-center'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
    },
    B5: {
        'label':  'Screenshot',
        'image':  lambda: _png_on_bg(
            '/usr/share/icons/Yaru/48x48@2x/apps/screenshot-app.png',
            bg=(20, 20, 20)),
        'action': lambda: subprocess.Popen(
            ['gdbus', 'call', '--session',
             '--dest', 'org.gnome.Shell',
             '--object-path', '/org/gnome/Shell',
             '--method', 'org.gnome.Shell.Eval',
             'Main.screenshotUI.open()'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
    },
    B6: {
        'label':  'Lock',
        'image':  lambda: _png_on_bg(
            '/usr/share/icons/Yaru/48x48@2x/categories/system-lock-screen.png',
            bg=(20, 20, 20)),
        'action': lambda: subprocess.Popen(
            ['loginctl', 'lock-session'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
    },
}

PHYSICAL_CONFIGS = {
    BTN_PLAY:      {'label': 'Play/Pause', 'action': lambda: _mpris('PlayPause')},
    BTN_PREV:      {'label': 'Previous',   'action': lambda: _mpris('Previous')},
    BTN_NEXT:      {'label': 'Next',       'action': lambda: _mpris('Next')},
    KNOB_TOP_PRESS:{'label': 'Mute',       'action': vol_mute},
    KNOB_BL_PRESS: {'label': 'Mute',       'action': vol_mute},
    KNOB_BR_PRESS: {'label': 'Mute',       'action': vol_mute},
    KNOB_TOP_CW:   {'label': 'Vol +',      'action': lambda: vol(+5)},
    KNOB_TOP_CCW:  {'label': 'Vol -',      'action': lambda: vol(-5)},
    KNOB_BL_CW:    {'label': 'Vol +',      'action': lambda: vol(+5)},
    KNOB_BL_CCW:   {'label': 'Vol -',      'action': lambda: vol(-5)},
    KNOB_BR_CW:    {'label': 'Vol +',      'action': lambda: vol(+5)},
    KNOB_BR_CCW:   {'label': 'Vol -',      'action': lambda: vol(-5)},
}

# ── Device class ──────────────────────────────────────────────────────────────────

class SoomfonDevice:
    def __init__(self):
        self._dev  = None
        self._lock = threading.Lock()

    def open(self):
        dev = usb.core.find(idVendor=VID, idProduct=PID)
        if dev is None:
            raise FileNotFoundError('Soomfon device not found — is it plugged in?')

        if dev.is_kernel_driver_active(IFACE):
            dev.detach_kernel_driver(IFACE)

        usb.util.claim_interface(dev, IFACE)
        self._dev = dev

    def close(self):
        if self._dev is None:
            return
        try:
            self._send(crt('CLE', 0x00, 0xFF))
            self._send(crt('STP'))
            usb.util.release_interface(self._dev, IFACE)
            self._dev.attach_kernel_driver(IFACE)
        except Exception:
            pass

    def _send(self, data: bytes):
        with self._lock:
            self._dev.write(EP_OUT, data, timeout=2000)
            time.sleep(0.001)

    def init(self):
        self._send(crt('DIS'))
        time.sleep(0.05)
        self._send(_connect())
        time.sleep(0.05)
        self._send(crt('LIG', 80))
        time.sleep(0.05)
        self._send(crt('CLE', 0x00, 0xFF))
        self._send(crt('STP'))
        time.sleep(0.1)

    def keepalive(self):
        self._send(_connect())

    def set_brightness(self, pct: int):
        self._send(crt('LIG', max(0, min(100, pct))))

    def clear(self, button: int = None):
        idx = 0xFF if button is None else button
        self._send(crt('CLE', 0x00, idx))
        self._send(crt('STP'))

    def set_image(self, button: int, img: Image.Image):
        jpeg = _to_jpeg(img)

        # Step 1: BAT header (no JPEG data inside — zeros after byte 12)
        bat = bytearray(PKT)
        bat[0:3] = b'CRT'
        bat[5:8] = b'BAT'
        bat[10]  = (len(jpeg) >> 8) & 0xFF
        bat[11]  = len(jpeg) & 0xFF
        bat[12]  = button
        self._send(bytes(bat))

        # Step 2: JPEG data in 1024-byte zero-padded chunks
        for i in range(0, len(jpeg), PKT):
            chunk = bytearray(PKT)
            piece = jpeg[i:i + PKT]
            chunk[:len(piece)] = piece
            self._send(bytes(chunk))

        # Step 3: commit
        self._send(crt('STP'))

    def read_event(self, timeout_ms: int = 500) -> dict | None:
        try:
            data = self._dev.read(EP_IN, IN_PKT, timeout=timeout_ms)
        except usb.core.USBTimeoutError:
            return None
        except Exception:
            return None

        if len(data) <= 9 or all(b == 0 for b in data):
            return None

        code  = data[9]
        state = data[10] if len(data) > 10 else 1
        return {'code': code, 'state': state, 'raw': bytes(data)}

# ── Main ──────────────────────────────────────────────────────────────────────────

def setup_buttons(dev: SoomfonDevice):
    for btn_id, cfg in BUTTON_CONFIGS.items():
        try:
            img = cfg['image']()
            dev.set_image(btn_id, img)
            print(f'  Button {btn_id}: {cfg["label"]} ✓')
        except Exception as e:
            print(f'  Button {btn_id}: image failed ({e}), using text')
            dev.set_image(btn_id, _text_image(cfg['label']))

def run():
    print('Soomfon Stream Controller SE — starting')

    dev = SoomfonDevice()
    try:
        dev.open()
    except PermissionError:
        print('Permission denied. Fix with:')
        print('  sudo /usr/bin/udevadm control --reload-rules')
        print('  sudo /usr/bin/udevadm trigger')
        print('Then replug the device and retry.')
        sys.exit(1)
    except FileNotFoundError as e:
        print(f'Error: {e}')
        sys.exit(1)

    dev.init()
    print('Initialised. Setting up buttons...')
    setup_buttons(dev)

    print()
    print('Running — Ctrl-C to stop')
    print('  LCD 1: Chrome   LCD 2: Terminal')
    print('  Physical: Play/Pause | Prev | Next')
    print('  Knobs: volume')
    print()

    stop      = threading.Event()
    last_ka   = time.time()

    def keepalive_loop():
        while not stop.is_set():
            time.sleep(1)
            if time.time() - last_ka > KEEPALIVE:
                dev.keepalive()

    threading.Thread(target=keepalive_loop, daemon=True).start()

    try:
        while True:
            ev = dev.read_event()
            if ev is None:
                continue

            code  = ev['code']
            state = ev['state']
            ts    = time.strftime('%H:%M:%S')

            # only act on press, not release
            if state == 0:
                continue

            if code in BUTTON_CONFIGS:
                cfg = BUTTON_CONFIGS[code]
                print(f'[{ts}] Button {code} → {cfg["label"]}')
                try:
                    cfg['action']()
                except Exception as e:
                    print(f'         error: {e}')

            elif code in PHYSICAL_CONFIGS:
                cfg = PHYSICAL_CONFIGS[code]
                print(f'[{ts}] 0x{code:02x} → {cfg["label"]}')
                try:
                    cfg['action']()
                except Exception as e:
                    print(f'         error: {e}')

            else:
                print(f'[{ts}] unknown 0x{code:02x} state={state}')

    except KeyboardInterrupt:
        print('\nShutting down...')
    finally:
        stop.set()
        dev.close()

if __name__ == '__main__':
    run()
