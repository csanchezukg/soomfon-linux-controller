# Soomfon Stream Controller SE — Linux Daemon

A Python daemon that drives the **Soomfon Stream Controller SE** (VID `0x1500`, PID `0x3001`) on Linux via raw USB, giving each LCD button a custom icon and wiring all physical controls to system actions.

## What it does

| Control | Action |
|---|---|
| LCD Button 1 | Launch Google Chrome |
| LCD Button 2 | Open Ptyxis terminal |
| LCD Button 3 | Launch Telegram |
| LCD Button 4 | Open GNOME Settings |
| LCD Button 5 | Open Screenshot UI |
| LCD Button 6 | Lock session |
| Physical Play/Pause | MPRIS media play/pause |
| Physical Prev / Next | MPRIS previous / next track |
| Any knob turn (CW/CCW) | Volume +5% / −5% |
| Any knob press | Toggle mute |

## How it works

### USB protocol
The device speaks a simple proprietary protocol over bulk endpoints. Every OUT packet is 1024 bytes starting with `CRT\x00\x00`, followed by a command string (`CONNECT`, `DIS`, `LIG`, `CLE`, `BAT`, `STP`).

- **`CONNECT`** — handshake / keepalive, sent every 4 seconds from a background thread to prevent the device from going idle.
- **`DIS`** — disable display.
- **`LIG <n>`** — set backlight brightness (0–100).
- **`CLE <0x00> <button|0xFF>`** — clear one button or all buttons.
- **`BAT` + JPEG chunks + `STP`** — upload a 64×64 JPEG image to a button. The `BAT` header encodes the JPEG byte length and target button index; the image data follows in 1024-byte zero-padded chunks.

### Button images
Images are rendered at 64×64 pixels, rotated −90° (the display is mounted sideways), then JPEG-encoded. Three helpers cover the three icon sources used:

- **`_png_on_bg`** — composites a PNG app icon onto a solid background.
- **`_svg_icon`** — renders an SVG via librsvg + cairo, forcing white fill.
- **`_text_image`** — word-wraps a label string with Pillow as a fallback.

### Input events
The daemon reads 512-byte packets from the IN endpoint. Byte 9 is the button/knob code; byte 10 is the state (1 = pressed, 0 = released). Only press events trigger actions.

### Media & audio
- **MPRIS** — queries the D-Bus session bus for any `org.mpris.MediaPlayer2.*` player and forwards play/pause/prev/next.
- **Volume** — calls `pactl set-sink-volume @DEFAULT_SINK@ ±5%`.
- **Mute** — calls `pactl set-sink-mute @DEFAULT_SINK@ toggle`.

## Requirements

```
python3
pyusb
pygobject   (gi, Rsvg 2.0)
pycairo
Pillow
```

A udev rule is needed so the device is accessible without root:

```
SUBSYSTEM=="usb", ATTRS{idVendor}=="1500", ATTRS{idProduct}=="3001", MODE="0666"
```

After adding the rule:

```bash
sudo udevadm control --reload-rules
sudo udevadm trigger
```

## Usage

```bash
python3 soomfon_daemon.py
```

Press **Ctrl-C** to stop cleanly. The daemon clears the display and releases the USB interface on exit.
