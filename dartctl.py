#!/usr/bin/env python3
"""dartctl - control a HyperX Pulsefire Dart from Linux.

A userspace implementation of the HyperX NGENUITY HID protocol, so the mouse
can be configured without the Windows-only vendor software.

The whole project is this one file. Layout:

    protocol layer   constants, Dart (HID framing, queries, writes), helpers
    macros           0xD5 / 0xD6 packet construction (experimental)
    translations     English / Japanese UI strings
    CLI              ``dartctl`` subcommands
    GUI              GTK4 control panel (imported lazily; needs PyGObject)

Usage:
    dartctl.py info
    dartctl.py led --color ff0000 --save
    dartctl.py gui --lang ja

Verified against 03f0:068e (wireless dongle). Also matches the Kingston units
(0951:16e1 / 0951:16e2) and the wired HP variant (03f0:088e).

Protocol notes: PROTOCOL.md in the source repository.
"""

from __future__ import annotations

import argparse
import json
import os
import select
import sys
import threading
import time
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

# GTK is imported on demand so the CLI works without PyGObject.
_Gtk = None
_Gdk = None
_GLib = None


def _load_gtk() -> None:
    """Import GTK4 on demand."""
    global _Gtk, _Gdk, _GLib
    if _Gtk is not None:
        return
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk, GLib, Gtk
    except (ImportError, ValueError) as exc:
        print(
            "dartctl gui needs GTK4 and PyGObject.\n"
            f"({exc})",
            file=sys.stderr,
        )
        raise SystemExit(3)
    _Gtk, _Gdk, _GLib = Gtk, Gdk, GLib


class _LazyNamespace:
    """Resolves attributes against a GTK module loaded on first use."""

    _module = "_Gtk"

    def __getattr__(self, name: str):
        _load_gtk()
        return getattr(globals()[type(self)._module], name)


class _GtkNamespace(_LazyNamespace):
    _module = "_Gtk"


class _GdkNamespace(_LazyNamespace):
    _module = "_Gdk"


class _GLibNamespace(_LazyNamespace):
    _module = "_GLib"


Gtk = _GtkNamespace()
Gdk = _GdkNamespace()
GLib = _GLibNamespace()


# --------------------------------------------------------------------------
# protocol layer
# --------------------------------------------------------------------------

import argparse
import os
import select
import sys
import time
from dataclasses import dataclass
from typing import Optional, Sequence

# --------------------------------------------------------------------------
# constants
# --------------------------------------------------------------------------

REPORT_SIZE = 64

VID_HP = 0x03F0
VID_KINGSTON = 0x0951
PIDS_WIRELESS = (0x068E, 0x16E1)
PIDS_WIRED = (0x088E, 0x16E2)

CMD_GET_CONNECTIVITY = 0x46
CMD_GET_HW_INFO = 0x50
CMD_GET_HEARTBEAT = 0x51
CMD_GET_LED = 0x52
CMD_GET_DPI = 0x53
CMD_GET_BUTTONS = 0x54
CMD_SET_POLLING = 0xD0
CMD_SET_LOW_POWER = 0xD1
CMD_SET_LED = 0xD2
CMD_SET_DPI = 0xD3
CMD_SET_BUTTON = 0xD4
CMD_SET_MACRO_ASSIGN = 0xD5
CMD_SET_MACRO_DATA = 0xD6
CMD_SAVE = 0xDE

# LED zone selectors, as sent in byte 1 of the 0xD2 packet.
LED_LOGO = 0x00
LED_SCROLL = 0x10
LED_BOTH = 0x20
ZONES = {"logo": LED_LOGO, "wheel": LED_SCROLL, "both": LED_BOTH}
EFFECTS = {
    "static": 0x00,
    "spectrum-alt": 0x10,
    "spectrum": 0x12,
    "breathing": 0x20,
    "reactive": 0x30,
}
DPI_SELECT = 0x00
DPI_ENABLE = 0x01
DPI_VALUE = 0x02
DPI_COLOR = 0x03

BTN_TYPES = {"mouse": 0x01, "keyboard": 0x02, "media": 0x03, "macro": 0x04, "dpi": 0x07}

BUTTON_NAMES = ["left", "right", "middle", "forward", "back", "dpi"]

MOUSE_CODES = {
    "left": 0x01, "right": 0x02, "middle": 0x03, "forward": 0x04, "back": 0x05,
}
MEDIA_CODES = {
    "play": 0x00, "playpause": 0x00, "stop": 0x01, "prev": 0x02,
    "previous": 0x02, "next": 0x03, "mute": 0x04,
    "voldown": 0x05, "volume-down": 0x05, "volup": 0x06, "volume-up": 0x06,
}
DPI_CODES = {"toggle": 0x08, "cycle-up": 0x01, "cycle-down": 0x02, "cycle": 0x03}

POLLING = {125: 0x00, 250: 0x01, 500: 0x02, 1000: 0x03}
SPEED_MIN, SPEED_MAX = 0x64, 0x00   # protocol is inverted: 0 = fastest


class DartError(RuntimeError):
    pass


class LinkDown(DartError):
    pass


# --------------------------------------------------------------------------
# device access
# --------------------------------------------------------------------------


def find_device_path() -> str:
    """Locate the vendor (usage page 0xFF00) control interface of the mouse."""
    best: Optional[str] = None
    for entry in sorted(os.listdir("/sys/class/hidraw")):
        uevent = f"/sys/class/hidraw/{entry}/device/uevent"
        try:
            with open(uevent) as fh:
                text = fh.read()
        except OSError:
            continue
        if "HyperX Pulsefire Dart" not in text:
            continue
        hid_id = next(
            (ln.split("=", 1)[1] for ln in text.splitlines() if ln.startswith("HID_ID=")),
            "",
        )
        try:
            _, vid_s, pid_s = hid_id.split(":")
            vid, pid = int(vid_s, 16), int(pid_s, 16)
        except ValueError:
            continue
        if vid not in (VID_HP, VID_KINGSTON):
            continue
        if pid not in PIDS_WIRELESS + PIDS_WIRED:
            continue
        # the control collection is the one whose descriptor starts 06 00 ff
        desc = f"/sys/class/hidraw/{entry}/device/report_descriptor"
        try:
            with open(desc, "rb") as fh:
                if fh.read(3) == b"\x06\x00\xff":
                    return f"/dev/{entry}"
        except OSError:
            pass
        best = best or f"/dev/{entry}"
    if best is None:
        raise DartError(
            "HyperX Pulsefire Dart not found. Is the dongle plugged in?"
        )
    return best


@dataclass
class HardwareInfo:
    product_id: int
    vendor_id: int
    firmware: str
    name: str


@dataclass
class Battery:
    percent: int
    charging: bool


@dataclass
class LedZone:
    effect: int
    speed: int
    brightness: int
    rgb: tuple[int, int, int]
    rgb2: tuple[int, int, int]


@dataclass
class DpiState:
    active: int
    enabled_mask: int
    values: list[Optional[int]]
    raw: bytes


class Dart:
    def __init__(self, path: Optional[str] = None, timeout: float = 1.0):
        self._path = path
        self._fd: Optional[int] = None
        self.timeout = timeout

    # -- lifecycle
    def __enter__(self) -> "Dart":
        self.open()
        return self

    def __exit__(self, *exc) -> bool:
        self.close()
        return False

    @property
    def path(self) -> str:
        if self._path is None:
            self._path = find_device_path()
        return self._path

    def open(self) -> None:
        if self._fd is None:
            self._fd = os.open(self.path, os.O_RDWR | os.O_NONBLOCK)

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    # -- low level
    def _read_available(self, timeout: float) -> list[bytes]:
        assert self._fd is not None
        out = []
        end = time.time() + timeout
        while True:
            remain = end - time.time()
            if remain <= 0:
                return out
            ready, _, _ = select.select([self._fd], [], [], remain)
            if not ready:
                return out
            try:
                data = os.read(self._fd, 4096)
            except (BlockingIOError, OSError):
                return out
            if data:
                out.append(data)

    def _write(self, payload: Sequence[int]) -> None:
        assert self._fd is not None
        body = bytes(payload)[:REPORT_SIZE].ljust(REPORT_SIZE, b"\x00")
        os.write(self._fd, body)

    def transfer(self, payload: Sequence[int], expect: int,
                 timeout: Optional[float] = None) -> Optional[bytes]:
        self.open()
        self._read_available(0.01)
        self._write(payload)
        deadline = time.time() + (timeout if timeout is not None else self.timeout)
        while True:
            remain = deadline - time.time()
            if remain <= 0:
                return None
            ready, _, _ = select.select([self._fd], [], [], remain)
            if not ready:
                return None
            try:
                data = os.read(self._fd, 4096)
            except (BlockingIOError, OSError):
                return None
            if data and data[0] == expect:
                return data

    @staticmethod
    def _link_up(rep: bytes) -> bool:
        # the dongle answers "<cmd> 00 02 ec .." while the mouse is asleep
        return rep[0x02:0x04] != b"\x02\xec"

    def query(self, cmd: int) -> bytes:
        for _ in range(3):
            rep = self.transfer([cmd], cmd)
            if rep is None:
                time.sleep(0.05)
                continue
            if not self._link_up(rep):
                # Sending a command usually wakes the mouse, and the dongle
                # then answers the *next* query normally.
                time.sleep(0.15)
                retry = self.transfer([cmd], cmd)
                if retry is not None and self._link_up(retry):
                    return retry
                raise LinkDown(
                    "the mouse is asleep (or off). Move the mouse and try again."
                )
            return rep
        raise DartError(f"no reply to command 0x{cmd:02x}")

    # -- state
    def connectivity(self) -> tuple[int, bool]:
        rep = self.transfer([CMD_GET_CONNECTIVITY], CMD_GET_CONNECTIVITY)
        if rep is None:
            raise DartError("no reply to connectivity query")
        return rep[3], rep[4] == 0x01

    def is_present(self) -> bool:
        try:
            return self.connectivity()[1]
        except DartError:
            return False

    def wait_ready(self, timeout: float = 5.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if self.is_present():
                return True
            time.sleep(0.25)
        return False

    def hw_info(self) -> HardwareInfo:
        r = self.query(CMD_GET_HW_INFO)
        return HardwareInfo(
            product_id=r[4] | (r[5] << 8),
            vendor_id=r[6] | (r[7] << 8),
            firmware=f"{r[0x0B]}.{r[0x0A]}.{r[0x09]}.{r[0x08]}",
            name=bytes(r[0x0C:0x21]).split(b"\x00")[0].decode("ascii", "replace"),
        )

    def battery(self) -> Battery:
        r = self.query(CMD_GET_HEARTBEAT)
        return Battery(percent=r[4], charging=r[5] == 0x01)

    def led_state(self) -> dict[str, LedZone]:
        r = self.query(CMD_GET_LED)

        def zone(base: int) -> LedZone:
            # 10-byte block: effect class, effect variant, speed, brightness,
            # primary RGB, secondary RGB. The byte pair encodes the same value
            # that is sent as a single (class << 4 | variant) byte.
            cls, variant = r[base + 0], r[base + 1]
            return LedZone(
                effect=(cls << 4) | variant,
                speed=r[base + 2],
                brightness=r[base + 3],
                rgb=(r[base + 4], r[base + 5], r[base + 6]),
                rgb2=(r[base + 7], r[base + 8], r[base + 9]),
            )

        return {"logo": zone(0x04), "wheel": zone(0x0E)}

    def dpi_state(self) -> DpiState:
        r = self.query(CMD_GET_DPI)
        mask = r[0x05]
        values: list[Optional[int]] = []
        # Measured behaviour: profile slot n is stored at 0x0C + 2n and the
        # enable bitmask uses *direct* bit order (bit 0 = profile 1), unlike the
        # reversed order claimed by the older public notes. A disabled profile
        # reads back as 0, so None is reported for clarity.
        for slot in range(5):
            if not (mask >> slot) & 1:
                values.append(None)
                continue
            off = 0x0C + slot * 2
            values.append((r[off] | (r[off + 1] << 8)) * 50)
        return DpiState(active=r[0x04], enabled_mask=mask, values=values, raw=r)

    def buttons_state(self) -> list[tuple[int, int, int]]:
        r = self.query(CMD_GET_BUTTONS)
        return [(r[0x04 + i * 3], r[0x05 + i * 3], r[0x06 + i * 3]) for i in range(6)]

    # -- writes
    def set_led_zone(
        self,
        zone: int,
        effect: int = 0x00,
        rgb: tuple[int, int, int] = (255, 255, 255),
        brightness: int = 100,
        speed: int = 0,
        rgb2: Optional[tuple[int, int, int]] = None,
    ) -> None:
        """Write one LED zone. ``zone`` must be LED_LOGO or LED_SCROLL."""
        if zone not in (LED_LOGO, LED_SCROLL):
            raise DartError(
                f"zone 0x{zone:02x} is not accepted by the firmware; "
                "use LED_LOGO (0x00) or LED_SCROLL (0x10)"
            )
        second = rgb2 if rgb2 is not None else rgb
        self._write([
            CMD_SET_LED, zone, effect, 0x08,
            rgb[0] & 0xFF, rgb[1] & 0xFF, rgb[2] & 0xFF,
            second[0] & 0xFF, second[1] & 0xFF, second[2] & 0xFF,
            max(0, min(100, brightness)),
            max(0, min(100, speed)),
        ])

    def set_led(
        self,
        zone: int = LED_BOTH,
        effect: int = 0x00,
        rgb: tuple[int, int, int] = (255, 255, 255),
        brightness: int = 100,
        speed: int = 0,
        rgb2: Optional[tuple[int, int, int]] = None,
    ) -> None:
        """Write one or both LED zones.

        The firmware ignores the "both" selector (0x20) on this model, so
        LED_BOTH is expanded into two single-zone writes. Single zones are
        verified to work.
        """
        zones = (LED_LOGO, LED_SCROLL) if zone == LED_BOTH else (zone,)
        for target in zones:
            self.set_led_zone(
                target, effect=effect, rgb=rgb, brightness=brightness,
                speed=speed, rgb2=rgb2,
            )

    def set_dpi_value(self, profile: int, dpi: int) -> None:
        scaled = max(50, min(16000, (dpi // 50) * 50)) // 50
        self._write([CMD_SET_DPI, DPI_VALUE, profile, 0x02,
                     scaled & 0xFF, (scaled >> 8) & 0xFF])

    def set_dpi_enabled(self, mask: int) -> None:
        self._write([CMD_SET_DPI, DPI_ENABLE, 0x00, 0x01, mask & 0x1F])

    def set_dpi_active(self, profile: int) -> None:
        self._write([CMD_SET_DPI, DPI_SELECT, 0x00, 0x01, profile & 0x1F])

    def set_dpi_color(self, profile: int, rgb: tuple[int, int, int]) -> None:
        self._write([CMD_SET_DPI, DPI_COLOR, profile & 0x1F, 0x03,
                     rgb[0] & 0xFF, rgb[1] & 0xFF, rgb[2] & 0xFF])

    def set_polling(self, hz: int) -> None:
        if hz not in POLLING:
            raise DartError(f"polling rate must be one of {sorted(POLLING)}")
        self._write([CMD_SET_POLLING, 0x00, 0x00, 0x01, POLLING[hz]])

    def set_low_power_warning(self, percent: int) -> None:
        self._write([CMD_SET_LOW_POWER, 0x00, 0x00, 0x01,
                     max(0, min(100, percent))])

    def set_button(self, button: int, kind: int, code: int) -> None:
        extra = 0x00 if kind == BTN_TYPES["macro"] else 0x04
        self._write([CMD_SET_BUTTON, button, kind, 0x02, code & 0xFF, extra])

    def save(self) -> None:
        self._write([CMD_SAVE, 0xFF])
        time.sleep(0.2)




# --------------------------------------------------------------------------
# formatting / conversion helpers
# --------------------------------------------------------------------------

SPEED_MIN = 0x64


def parse_color(text: str) -> tuple[int, int, int]:
    """Parse a 6-digit hex colour, with or without a leading '#'."""
    t = text.strip().lstrip("#")
    if len(t) != 6:
        raise ValueError("colour must be 6 hex digits, e.g. ff8800")
    try:
        return int(t[0:2], 16), int(t[2:4], 16), int(t[4:6], 16)
    except ValueError:
        raise ValueError("colour must be 6 hex digits, e.g. ff8800")


def effect_name(value: int) -> str:
    for name, code in EFFECTS.items():
        if code == value:
            return name
    return f"0x{value:02x}"


def ui_speed(protocol_value: int) -> int:
    """Protocol speed is inverted: 0x00 = fastest, 0x64 = slowest."""
    return int(round((SPEED_MIN - protocol_value) * 100 / SPEED_MIN))


def protocol_speed(ui: int) -> int:
    return int(round(SPEED_MIN - (max(0, min(100, ui)) * SPEED_MIN / 100)))


def fmt_rgb(rgb: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % rgb


def hexdump(data: bytes, width: int = 16) -> str:
    lines = []
    for i in range(0, len(data), width):
        chunk = data[i:i + width]
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{i:02x}: {chunk.hex(' '):<{width * 3}} {asc}")
    return "\n".join(lines)

# --------------------------------------------------------------------------
# macros (experimental)
# --------------------------------------------------------------------------

from dataclasses import dataclass
from typing import Iterable, Sequence


EVENT_KEYBOARD = 0x1A
EVENT_MOUSE = 0x25

MAX_EVENTS_PER_PACKET = 6
CONTINUATION = 0x86

REPEAT_SINGLE = 0x00
REPEAT_TOGGLE = 0x02
REPEAT_HOLD = 0x03

MODIFIERS = {
    "lctrl": 0x01, "lshift": 0x02, "lalt": 0x04, "lwin": 0x08,
    "rctrl": 0x10, "rshift": 0x20, "ralt": 0x40, "rwin": 0x80,
}

MOUSE_BUTTONS = {
    "left": 0x01, "right": 0x02, "middle": 0x03, "forward": 0x04, "back": 0x05,
}


class MacroError(ValueError):
    pass


@dataclass
class KeyEvent:
    """Press and release of a key with modifiers."""
    key: int
    modifiers: int = 0
    hold_ms: int = 0


@dataclass
class MouseEvent:
    """Press and release of a mouse button."""
    button: int
    hold_ms: int = 0


@dataclass
class Delay:
    ms: int


def _delay_units(ms: int) -> int:
    if ms < 0:
        raise MacroError("delay cannot be negative")
    units = int(round(ms / 2))
    if units > 0xFFFF:
        raise MacroError("delay exceeds the protocol maximum of 131070 ms")
    return units


def encode_keyboard(key: int, modifiers: int = 0, delay_units: int = 0) -> bytes:
    if not 0 <= key <= 0xFF:
        raise MacroError("key code must fit in one byte")
    row = bytearray(10)
    row[0] = EVENT_KEYBOARD
    row[1] = modifiers & 0xFF
    row[2] = key
    row[7] = 0x00
    row[8] = delay_units & 0xFF          # low byte first
    row[9] = (delay_units >> 8) & 0xFF
    return bytes(row)


def encode_mouse(button: int, delay_units: int = 0) -> bytes:
    if not 0 <= button <= 0xFF:
        raise MacroError("mouse button must fit in one byte")
    row = bytearray(10)
    row[0] = EVENT_MOUSE
    row[1] = button
    row[2] = 0x00
    row[8] = delay_units & 0xFF
    row[9] = (delay_units >> 8) & 0xFF
    return bytes(row)


def encode_delay(ms: int) -> bytes:
    row = bytearray(10)
    units = _delay_units(ms)
    row[0] = units & 0xFF
    row[1] = (units >> 8) & 0xFF
    return bytes(row)


def build_macro_packets(button: int, events: Sequence[Iterable],
                        repeat: int = REPEAT_SINGLE) -> list[bytes]:
    """Return the full 0xD6...0xD5 packet sequence for one button.

    ``events`` may contain KeyEvent, MouseEvent and Delay instances.
    """
    rows: list[bytes] = []
    pending_delay = 0

    for event in events:
        if isinstance(event, Delay):
            pending_delay += event.ms
            continue

        if pending_delay:
            rows.append(encode_delay(pending_delay))
            pending_delay = 0

        if isinstance(event, KeyEvent):
            units = _delay_units(event.hold_ms)
            rows.append(encode_keyboard(event.key, event.modifiers, units))
        elif isinstance(event, MouseEvent):
            units = _delay_units(event.hold_ms)
            rows.append(encode_mouse(event.button, units))
        else:
            raise MacroError(f"unsupported event type: {type(event).__name__}")

    if pending_delay:
        rows.append(encode_delay(pending_delay))

    if not rows:
        raise MacroError("a macro needs at least one event")
    if len(rows) > 0xFE:
        raise MacroError("macro has too many events")

    packets: list[bytes] = []
    chunks = [rows[i:i + MAX_EVENTS_PER_PACKET]
              for i in range(0, len(rows), MAX_EVENTS_PER_PACKET)]

    for index, chunk in enumerate(chunks):
        is_last = index == len(chunks) - 1
        payload = bytearray(REPORT_SIZE)
        payload[0] = CMD_SET_MACRO_DATA
        payload[1] = button
        payload[2] = index
        # The notes record 0x86 as the "more packets follow" marker and the
        # event count on the final packet.
        payload[3] = len(chunk) if is_last else CONTINUATION
        for slot, row in enumerate(chunk):
            payload[4 + slot * 10: 4 + slot * 10 + 10] = row
        packets.append(bytes(payload))

    assign = bytearray(REPORT_SIZE)
    assign[0] = CMD_SET_MACRO_ASSIGN
    assign[1] = button
    assign[2] = 0x00
    assign[3] = 0x05
    assign[4] = len(rows) & 0xFF
    assign[5] = 0x00
    assign[6] = repeat
    packets.append(bytes(assign))
    return packets


def parse_macro_header(packet: bytes) -> dict:
    """Decode a 0xD5 macro-assignment packet."""
    if packet[0] != CMD_SET_MACRO_ASSIGN:
        raise MacroError("not a macro assignment packet")
    return {
        "button": packet[1],
        "event_count": packet[4],
        "repeat": packet[6],
    }


def parse_macro_data(packet: bytes) -> list[dict]:
    """Decode the event rows of one 0xD6 packet."""
    if packet[0] != CMD_SET_MACRO_DATA:
        raise MacroError("not a macro data packet")
    count = packet[3]
    if count == CONTINUATION:
        count = MAX_EVENTS_PER_PACKET
    events = []
    for slot in range(min(count, MAX_EVENTS_PER_PACKET)):
        row = packet[4 + slot * 10: 14 + slot * 10]
        if not any(row):
            continue
        kind = row[0]
        delay = row[8] | (row[9] << 8)
        if kind == EVENT_KEYBOARD:
            events.append({"type": "key", "modifiers": row[1],
                           "key": row[2], "delay_ms": delay * 2})
        elif kind == EVENT_MOUSE:
            events.append({"type": "mouse", "button": row[1],
                           "delay_ms": delay * 2})
        else:
            events.append({"type": "delay", "delay_ms": (row[0] | (row[1] << 8)) * 2})
    return events

# --------------------------------------------------------------------------
# translations
# --------------------------------------------------------------------------

import json
import os
from typing import Optional

TRANSLATIONS: dict[str, dict[str, dict[str, str]]] = {
    # ------------------------------------------------------------------
    "en": {
        "plain": {
            "title": "Pulsefire Dart",
            "refresh": "Refresh",
            "tab_status": "Status",
            "tab_lighting": "Lighting",
            "tab_dpi": "DPI",
            "tab_buttons": "Buttons",
            "section_device": "Device",
            "name": "Name",
            "usb": "USB ID",
            "firmware": "Firmware",
            "battery": "Battery",
            "device": "Device",
            "section_battery": "Battery",
            "section_save": "Save",
            "save_button": "Write to on-board memory",
            "save_hint": "Without this, changes are lost when the mouse sleeps.",
            "logo": "Logo",
            "wheel": "Scroll wheel",
            "effect": "Effect",
            "colour": "Colour",
            "custom": "Custom",
            "brightness": "Brightness",
            "effect_speed": "Effect speed",
            "apply_both": "Apply logo settings to both zones",
            "section_dpi": "DPI profiles",
            "profile": "Profile {n}",
            "activate": "Activate",
            "section_polling": "Polling rate",
            "rate": "Rate",
            "apply": "Apply",
            "polling_note": (
                "The device accepts this but never reports the rate back, "
                "so the change cannot be verified."
            ),
            "section_buttons": "Button assignments",
            "buttons_warning": (
                "Changing a button writes it to on-board memory immediately. "
                "Only remap buttons you are willing to change."
            ),
            "unchanged": "unchanged",
            "button_left": "Left click",
            "button_right": "Right click",
            "button_middle": "Middle click",
            "button_forward": "Forward",
            "button_back": "Back",
            "button_dpi": "DPI button",
            "reading": "reading…",
            "error": "error",
            "wireless": "wireless",
            "wired": "wired",
            "asleep": (
                "The mouse is asleep. Move it or switch it on, then Refresh."
            ),
            "charging": "charging",
            "on_battery": "on battery",
            "saved": "Written to on-board memory",
            "applied_both": "Applied to both zones",
            "profile_active": "Profile {n} is now active",
            "polling_set": "Polling rate set to {hz} Hz",
            "remapped": "{button} remapped",
            "pick_function": "Pick a function first",
            "language": "Language",
            "effect_static": "Static",
            "effect_breathing": "Breathing",
            "effect_spectrum": "Spectrum cycle",
            "effect_spectrum_alt": "Spectrum (alt)",
            "effect_reactive": "Reactive",
            "colour_red": "Red",
            "colour_orange": "Orange",
            "colour_yellow": "Yellow",
            "colour_green": "Green",
            "colour_cyan": "Cyan",
            "colour_blue": "Blue",
            "colour_purple": "Purple",
            "colour_white": "White",
            "mouse": "mouse",
            "media": "media",
            "dpi": "dpi",
        },
    },
    # ------------------------------------------------------------------
    "ja": {
        "plain": {
            "title": "Pulsefire Dart 設定",
            "refresh": "再読み込み",
            "tab_status": "状態",
            "tab_lighting": "ライティング",
            "tab_dpi": "DPI",
            "tab_buttons": "ボタン",
            "section_device": "デバイス",
            "name": "名前",
            "usb": "USB ID",
            "firmware": "ファームウェア",
            "battery": "バッテリー",
            "device": "デバイス",
            "section_battery": "バッテリー",
            "section_save": "保存",
            "save_button": "マウスに書き込む",
            "save_hint": "これを実行しないと、マウスがスリープしたときに設定が失われます。",
            "logo": "ロゴ",
            "wheel": "スクロールホイール",
            "effect": "エフェクト",
            "colour": "色",
            "custom": "カスタム",
            "brightness": "明るさ",
            "effect_speed": "エフェクト速度",
            "apply_both": "ロゴの設定を両方のゾーンに適用",
            "section_dpi": "DPI プロファイル",
            "profile": "プロファイル {n}",
            "activate": "有効にする",
            "section_polling": "ポーリングレート",
            "rate": "レート",
            "apply": "適用",
            "polling_note": (
                "デバイスはこの設定を受け付けますが、現在値は返しません。"
                "そのため変更を検証できません。"
            ),
            "section_buttons": "ボタンの割り当て",
            "buttons_warning": (
                "ボタンを変更すると即座にオンボードメモリへ書き込まれます。"
                "変更してよいボタンだけ操作してください。"
            ),
            "unchanged": "変更しない",
            "button_left": "左クリック",
            "button_right": "右クリック",
            "button_middle": "中クリック",
            "button_forward": "進む",
            "button_back": "戻る",
            "button_dpi": "DPIボタン",
            "reading": "読み込み中…",
            "error": "エラー",
            "wireless": "無線",
            "wired": "有線",
            "asleep": "マウスがスリープしています。動かすか電源を入れてから再読み込みしてください。",
            "charging": "充電中",
            "on_battery": "バッテリー駆動",
            "saved": "オンボードメモリに書き込みました",
            "applied_both": "両方のゾーンに適用しました",
            "profile_active": "プロファイル {n} を有効にしました",
            "polling_set": "ポーリングレートを {hz} Hz に設定しました",
            "remapped": "{button} の割り当てを変更しました",
            "pick_function": "先に機能を選んでください",
            "language": "言語",
            "effect_static": "固定色",
            "effect_breathing": "呼吸",
            "effect_spectrum": "スペクトル巡回",
            "effect_spectrum_alt": "スペクトル(別)",
            "effect_reactive": "リアクティブ",
            "colour_red": "赤",
            "colour_orange": "オレンジ",
            "colour_yellow": "黄",
            "colour_green": "緑",
            "colour_cyan": "水色",
            "colour_blue": "青",
            "colour_purple": "紫",
            "colour_white": "白",
            "mouse": "マウス",
            "media": "メディア",
            "dpi": "DPI",
        },
    },
}

LANGUAGES = ["en", "ja"]

SETTINGS_PATH = os.path.expanduser("~/.config/dartgui/settings.json")


class Translator:
    """Resolves UI strings for a language."""

    def __init__(self, language: str = "en"):
        self.language = language if language in LANGUAGES else "en"
        self._listeners = []

    # -- lookup
    def get(self, key: str, **fmt) -> str:
        # 1. requested language
        text = TRANSLATIONS.get(self.language, {}).get("plain", {}).get(key)
        # 2. English as the last resort
        if text is None:
            text = TRANSLATIONS["en"]["plain"].get(key, key)
        return text.format(**fmt) if fmt else text

    __call__ = get

    # -- mutation
    def set_language(self, language: str) -> None:
        if language in LANGUAGES and language != self.language:
            self.language = language
            self._notify()

    # -- reactive rebuild
    def on_change(self, callback) -> None:
        self._listeners.append(callback)

    def _notify(self) -> None:
        for callback in self._listeners:
            callback()

    # -- persistence
    def load(self) -> None:
        try:
            with open(SETTINGS_PATH) as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        if data.get("language") in LANGUAGES:
            self.language = data["language"]

    def save(self) -> None:
        try:
            os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
            with open(SETTINGS_PATH, "w") as fh:
                json.dump({"language": self.language}, fh, indent=2)
        except OSError:
            pass




# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

import argparse
import sys
import time



def cmd_info(args, dev: Dart) -> int:
    mode, present = dev.connectivity()
    print(f"link      : {'wireless dongle' if mode == 1 else 'wired'}")
    print(f"mouse     : {'present' if present else 'asleep / absent'}")

    if present:
        info = dev.hw_info()
        print(f"name      : {info.name}")
        print(f"usb id    : {info.vendor_id:04x}:{info.product_id:04x}")
        print(f"firmware  : {info.firmware}")
        bat = dev.battery()
        charge = "charging" if bat.charging else "on battery"
        print(f"battery   : {bat.percent}% ({charge})")

        dpi = dev.dpi_state()
        print(f"dpi active: profile {dpi.active + 1}")
        print(f"dpi mask  : 0x{dpi.enabled_mask:02x} "
              f"({bin(dpi.enabled_mask & 0x1F)[2:].zfill(5)})")
        for slot, value in enumerate(dpi.values):
            mark = "*" if slot == dpi.active else " "
            shown = f"{value} dpi" if value is not None else "disabled"
            print(f"  {mark} profile {slot + 1}: {shown}")

        for zone, state in dev.led_state().items():
            print(f"led {zone:<6}: effect={effect_name(state.effect)} "
                  f"colour={fmt_rgb(state.rgb)} brightness={state.brightness} "
                  f"speed={ui_speed(state.speed)}")
    print(f"device    : {dev.path}")
    return 0


def cmd_led(args, dev: Dart) -> int:
    zone = ZONES[args.zone]
    effect = EFFECTS[args.effect]
    rgb = parse_color(args.color)
    dev.set_led(
        zone=zone,
        effect=effect,
        rgb=rgb,
        brightness=args.brightness,
        speed=protocol_speed(args.speed),
    )
    print(f"led: zone={args.zone} effect={args.effect} colour={fmt_rgb(rgb)} "
          f"brightness={args.brightness} speed={args.speed}")
    if args.save:
        dev.save()
        print("saved to on-board memory")
    return 0


def cmd_led_off(args, dev: Dart) -> int:
    dev.set_led(zone=ZONES[args.zone], effect=EFFECTS["static"], rgb=(0, 0, 0),
                brightness=0, speed=0)
    print(f"led: zone={args.zone} off")
    if args.save:
        dev.save()
        print("saved to on-board memory")
    return 0


def cmd_dpi(args, dev: Dart) -> int:
    if args.action == "list":
        state = dev.dpi_state()
        for slot, value in enumerate(state.values):
            mark = "*" if slot == state.active else " "
            shown = f"{value} dpi" if value is not None else "disabled"
            print(f"{mark} profile {slot + 1}: {shown}")
        return 0

    if args.action == "set":
        if args.profile is None or args.dpi is None:
            raise DartError("usage: dartctl dpi set <1-5> <dpi>")
        slot = args.profile - 1
        if not 0 <= slot <= 4:
            raise DartError("profile must be 1-5")
        state = dev.dpi_state()
        bit = 1 << (4 - slot) if slot < 4 else None
        if bit is not None and not state.enabled_mask & bit:
            print(f"note: profile {args.profile} is disabled; enabling it first")
            dev.set_dpi_enabled(state.enabled_mask | bit)
            time.sleep(0.1)
        dev.set_dpi_value(slot, args.dpi)
        print(f"dpi: profile {args.profile} -> {args.dpi}")
    elif args.action == "active":
        slot = (args.profile or 1) - 1
        dev.set_dpi_active(slot)
        print(f"dpi: active profile -> {args.profile}")
    elif args.action == "enable":
        dev.set_dpi_enabled(args.mask)
        print(f"dpi: enabled mask -> 0x{args.mask:02x}")
    elif args.action == "color":
        slot = (args.profile or 1) - 1
        rgb = parse_color(args.color or "ffffff")
        dev.set_dpi_color(slot, rgb)
        print(f"dpi: profile {args.profile} colour -> {fmt_rgb(rgb)}")

    if args.save:
        dev.save()
        print("saved to on-board memory")
    return 0


def cmd_buttons(args, dev: Dart) -> int:
    if args.action == "list":
        state = dev.buttons_state()
        for i, (kind, code, extra) in enumerate(state):
            name = BUTTON_NAMES[i] if i < len(BUTTON_NAMES) else f"#{i}"
            kind_name = next((k for k, v in BTN_TYPES.items() if v == kind), f"0x{kind:02x}")
            print(f"{name:<8} type={kind_name:<9} code=0x{code:02x} extra=0x{extra:02x}")
        return 0

    if args.button is None:
        raise DartError("usage: dartctl buttons set <button> <function>")
    if args.button not in BUTTON_NAMES:
        raise DartError(f"button must be one of {', '.join(BUTTON_NAMES)}")
    index = BUTTON_NAMES.index(args.button)

    func = args.function
    if func is None:
        raise DartError("usage: dartctl buttons set <button> <function>")

    if func in MOUSE_CODES:
        kind, code = BTN_TYPES["mouse"], MOUSE_CODES[func]
    elif func in MEDIA_CODES:
        kind, code = BTN_TYPES["media"], MEDIA_CODES[func]
    elif func in DPI_CODES:
        kind, code = BTN_TYPES["dpi"], DPI_CODES[func]
    elif func == "disabled":
        kind, code = BTN_TYPES["macro"], 0x00
    else:
        # keyboard usage id
        try:
            code = int(func, 0)
        except ValueError:
            raise DartError(
                f"unknown function '{func}'. Use one of {sorted(set(list(MOUSE_CODES) + list(MEDIA_CODES) + list(DPI_CODES)))}"
                " or a numeric HID keyboard usage id."
            )
        kind = BTN_TYPES["keyboard"]

    dev.set_button(index, kind, code)
    print(f"buttons: {args.button} -> {func} (type=0x{kind:02x} code=0x{code:02x})")
    if args.save:
        dev.save()
        print("saved to on-board memory")
    return 0


def cmd_polling(args, dev: Dart) -> int:
    dev.set_polling(args.hz)
    print(f"polling: {args.hz} Hz")
    if args.save:
        dev.save()
        print("saved to on-board memory")
    return 0


def cmd_macro(args, dev: Dart) -> int:
    macro_mod = sys.modules[__name__]

    if args.button not in BUTTON_NAMES:
        raise DartError(f"button must be one of {', '.join(BUTTON_NAMES)}")
    index = BUTTON_NAMES.index(args.button)

    repeat = {
        "single": macro_mod.REPEAT_SINGLE,
        "toggle": macro_mod.REPEAT_TOGGLE,
        "hold": macro_mod.REPEAT_HOLD,
    }[args.repeat]

    events = []
    for step in args.steps:
        kind, _, value = step.partition(":")
        if not value:
            raise DartError(f"bad step '{step}', expected type:value")
        if kind == "key":
            events.append(macro_mod.KeyEvent(int(value, 0), hold_ms=args.hold))
        elif kind == "mouse":
            name = value.lower()
            code = macro_mod.MOUSE_BUTTONS.get(name)
            if code is None:
                raise DartError(
                    f"unknown mouse button '{value}'; "
                    f"use {', '.join(macro_mod.MOUSE_BUTTONS)}"
                )
            events.append(macro_mod.MouseEvent(code, hold_ms=args.hold))
        elif kind == "delay":
            events.append(macro_mod.Delay(int(value)))
        else:
            raise DartError(f"unknown step type '{kind}'")

    if args.modifiers:
        mods = 0
        for name in args.modifiers.split(","):
            bit = macro_mod.MODIFIERS.get(name.strip().lower())
            if bit is None:
                raise DartError(
                    f"unknown modifier '{name}'; use {', '.join(macro_mod.MODIFIERS)}"
                )
            mods |= bit
        for event in events:
            if isinstance(event, macro_mod.KeyEvent):
                event.modifiers = mods

    packets = macro_mod.build_macro_packets(index, events, repeat)
    for packet in packets:
        dev._write(list(packet))
        time.sleep(0.05)

    print(f"macro: {args.button} <- {len(events)} step(s), repeat={args.repeat}")
    print("       (experimental: layout taken from public notes, "
          "not verified on this unit)")
    if args.save:
        dev.save()
        print("saved to on-board memory")
    return 0


def cmd_raw(args, dev: Dart) -> int:
    """Send an arbitrary hex packet - an escape hatch for further research."""
    try:
        payload = [int(b, 16) for b in args.hex.replace(",", " ").split()]
    except ValueError:
        raise DartError("--hex must be space or comma separated hex bytes")
    if not payload:
        raise DartError("empty packet")
    if len(payload) > 64:
        raise DartError("packet is limited to 64 bytes")
    dev._write(payload)
    print(f"sent {len(payload)} byte(s): {bytes(payload).hex(' ')}")
    if args.read:
        time.sleep(0.2)
        rep = dev.transfer(payload, payload[0])
        print("reply:", rep[:args.read].hex(" ") if rep else "none")
    return 0


def cmd_save(args, dev: Dart) -> int:
    dev.save()
    print("saved current configuration to on-board memory")
    return 0


def cmd_wake(args, dev: Dart) -> int:
    if dev.wait_ready(args.timeout):
        print("mouse is awake and reachable")
        return 0
    print("mouse did not respond; check that it is switched on", file=sys.stderr)
    return 1


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dartctl",
        description="Configure a HyperX Pulsefire Dart on Linux (NGENUITY protocol).",
    )
    p.add_argument("--device", help="hidraw path (default: auto-detect)")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("info", help="show device, battery, DPI and LED state")
    sp.set_defaults(func=cmd_info)

    sp = sub.add_parser("wake", help="wait until the mouse answers")
    sp.add_argument("--timeout", type=float, default=10.0)
    sp.set_defaults(func=cmd_wake)

    sp = sub.add_parser("led", help="set LED colour / effect")
    sp.add_argument("--zone", choices=sorted(ZONES), default="both")
    sp.add_argument("--effect", choices=sorted(EFFECTS), default="static")
    sp.add_argument("--color", default="ffffff", help="hex RGB, e.g. ff0000")
    sp.add_argument("--brightness", type=int, default=100, help="0-100")
    sp.add_argument("--speed", type=int, default=50, help="0-100 effect speed")
    sp.add_argument("--save", action="store_true")
    sp.set_defaults(func=cmd_led)

    sp = sub.add_parser("led-off", help="turn the LEDs off")
    sp.add_argument("--zone", choices=sorted(ZONES), default="both")
    sp.add_argument("--save", action="store_true")
    sp.set_defaults(func=cmd_led_off)

    sp = sub.add_parser("dpi", help="inspect or change DPI profiles")
    sp.add_argument("action", choices=["list", "set", "active", "enable", "color"])
    sp.add_argument("profile", nargs="?", type=int)
    sp.add_argument("dpi", nargs="?", type=int)
    sp.add_argument("--mask", type=lambda s: int(s, 0), default=0x0F)
    sp.add_argument("--color")
    sp.add_argument("--save", action="store_true")
    sp.set_defaults(func=cmd_dpi)

    sp = sub.add_parser("buttons", help="inspect or remap buttons")
    sp.add_argument("action", choices=["list", "set"])
    sp.add_argument("button", nargs="?", help=f"one of {', '.join(BUTTON_NAMES)}")
    sp.add_argument("function", nargs="?", help="mouse/media/dpi function or HID usage id")
    sp.add_argument("--save", action="store_true")
    sp.set_defaults(func=cmd_buttons)

    sp = sub.add_parser("polling", help="set the polling rate")
    sp.add_argument("hz", type=int, choices=sorted(POLLING))
    sp.add_argument("--save", action="store_true")
    sp.set_defaults(func=cmd_polling)

    sp = sub.add_parser("save", help="write the current settings to on-board memory")
    sp.set_defaults(func=cmd_save)

    sp = sub.add_parser("macro", help="assign a macro to a button (experimental)")
    sp.add_argument("button", help=f"one of {', '.join(BUTTON_NAMES)}")
    sp.add_argument("steps", nargs="+",
                    help="key:0x04  mouse:left  delay:250")
    sp.add_argument("--modifiers", help="comma separated, e.g. lctrl,lshift")
    sp.add_argument("--hold", type=int, default=0,
                    help="hold time per event in ms (default 0)")
    sp.add_argument("--repeat", choices=["single", "toggle", "hold"],
                    default="single")
    sp.add_argument("--save", action="store_true")
    sp.set_defaults(func=cmd_macro)

    sp = sub.add_parser("raw", help="send a raw hex packet (for research)")
    sp.add_argument("hex", help="e.g. 'd2 20 00 08 ff 00 00 ...'")
    sp.add_argument("--read", type=int, default=16,
                    help="bytes of the reply to print (0 = skip)")
    sp.set_defaults(func=cmd_raw)

    return p


def cli_main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        with Dart(args.device) as dev:
            if args.command != "wake" and not dev.is_present():
                raise LinkDown(
                    "the mouse is asleep (or switched off).\n"
                    "Move the mouse to wake it, then retry. "
                    "Use 'dartctl wake' to wait for it."
                )
            return args.func(args, dev)
    except LinkDown as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except DartError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except PermissionError:
        print(
            "error: permission denied on the hidraw device.\n"
            "Install a udev rule (see PROTOCOL.md section 6) or run as root.",
            file=sys.stderr,
        )
        return 3
    except KeyboardInterrupt:
        return 130




# --------------------------------------------------------------------------
# GUI (GTK4)
# --------------------------------------------------------------------------

_GUI_DEFINED = False


def _define_gui() -> None:
    """Define the GUI classes on first use. Requires GTK4."""
    global _GUI_DEFINED
    if _GUI_DEFINED:
        return
    _GUI_DEFINED = True



    APP_ID = "io.github.dartctl.DartGui"

    # Preset colours, keyed for translation.
    PRESETS = [
        ("colour_red", (255, 0, 0)),
        ("colour_orange", (255, 128, 0)),
        ("colour_yellow", (255, 255, 0)),
        ("colour_green", (0, 255, 0)),
        ("colour_cyan", (0, 255, 255)),
        ("colour_blue", (0, 0, 255)),
        ("colour_purple", (160, 0, 255)),
        ("colour_white", (255, 255, 255)),
    ]

    EFFECT_LABELS = [
        ("effect_static", EFFECTS["static"]),
        ("effect_breathing", EFFECTS["breathing"]),
        ("effect_spectrum", EFFECTS["spectrum"]),
        ("effect_spectrum_alt", EFFECTS["spectrum-alt"]),
        ("effect_reactive", EFFECTS["reactive"]),
    ]

    BUTTON_KEY_NAMES = {
        "left": "button_left",
        "right": "button_right",
        "middle": "button_middle",
        "forward": "button_forward",
        "back": "button_back",
        "dpi": "button_dpi",
    }


    class DartWorker:
        """Serialises device access off the GTK main loop."""

        def __init__(self):
            self._lock = threading.Lock()
            self._dev: Optional[Dart] = None
            self.last_error: Optional[str] = None

        @property
        def dev(self) -> Dart:
            if self._dev is None:
                self._dev = Dart()
                self._dev.open()
            return self._dev

        def run(self, fn, on_done=None):
            def target():
                error = None
                result = None
                with self._lock:
                    try:
                        result = fn(self.dev)
                    except LinkDown as exc:
                        error = str(exc)
                    except DartError as exc:
                        error = str(exc)
                    except Exception as exc:  # pragma: no cover
                        error = f"{type(exc).__name__}: {exc}"
                self.last_error = error

                def finish():
                    if on_done is not None:
                        on_done(result, error)
                    return False

                GLib.idle_add(finish)

            threading.Thread(target=target, daemon=True).start()


    def labelled(text: str) -> Gtk.Label:
        label = Gtk.Label(label=text)
        label.set_xalign(0.0)
        label.add_css_class("dim-label")
        return label


    def section(title: str) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        heading = Gtk.Label(label=title)
        heading.set_xalign(0.0)
        heading.add_css_class("heading")
        box.append(heading)
        frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        frame.add_css_class("card")
        box.append(frame)
        box.inner = frame
        return box


    class DartWindow(Gtk.ApplicationWindow):
        def __init__(self, app: Gtk.Application, tr: Translator):
            super().__init__(application=app, title=tr("title"))
            self.set_default_size(560, 760)

            self.tr = tr
            self.worker = DartWorker()
            self._loading = False
            self._last_state = None
            # GTK can emit notify::selected while a DropDown is being realised,
            # which would silently reset the requested language. Ignore selector
            # signals until the window is fully built.
            self._syncing = True

            header = Gtk.HeaderBar()
            self.set_titlebar(header)

            self.refresh_button = Gtk.Button()
            self.refresh_button.connect("clicked", lambda *_: self.reload())
            header.pack_start(self.refresh_button)

            # language selector
            self.lang_dropdown = Gtk.DropDown.new_from_strings(["EN", "日本語"])
            self.lang_dropdown.set_tooltip_text(tr("language"))
            self.lang_dropdown.set_selected(LANGUAGES.index(tr.language))
            self.lang_dropdown.connect("notify::selected", self._on_language)

            header.pack_end(self.lang_dropdown)

            self.status = Gtk.Label(label="")
            self.status.add_css_class("dim-label")
            header.pack_end(self.status)

            # Content is rebuilt whenever the language changes, so it lives
            # in a swappable container rather than being attached to the window.
            self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self.set_child(self.content)

            self.banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.banner.add_css_class("card")
            self.banner.set_margin_top(6)
            self.banner.set_margin_start(12)
            self.banner.set_margin_end(12)
            self.banner.set_visible(False)
            self.banner_label = Gtk.Label()
            self.banner_label.set_wrap(True)
            self.banner_label.set_xalign(0.0)
            self.banner_label.set_hexpand(True)
            self.banner.append(self.banner_label)

            self.stack = Gtk.Stack()
            self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
            self.stack_switcher = Gtk.StackSwitcher()
            self.stack_switcher.set_stack(self.stack)

            self._build_ui()
            self.tr.on_change(self._rebuild)
            self._syncing = False
            self.reload()

        def _build_ui(self) -> None:
            """(Re)build every translated widget."""
            tr = self.tr
            self.set_title(tr("title"))
            self.refresh_button.set_label(tr("refresh"))

            # drop any previous children of the content box
            child = self.content.get_first_child()
            while child is not None:
                nxt = child.get_next_sibling()
                self.content.remove(child)
                child = nxt

            self.content.append(self.banner)

            switcher_bar = Gtk.Box()
            switcher_bar.set_halign(Gtk.Align.CENTER)
            switcher_bar.append(self.stack_switcher)
            self.content.append(switcher_bar)

            scroller = Gtk.ScrolledWindow()
            scroller.set_vexpand(True)
            scroller.set_child(self.stack)
            self.content.append(scroller)

            for child in list(self._stack_children()):
                self.stack.remove(child)

            self.stack.add_titled(self._build_status_page(), "status", tr("tab_status"))
            self.stack.add_titled(self._build_led_page(), "led", tr("tab_lighting"))
            self.stack.add_titled(self._build_dpi_page(), "dpi", tr("tab_dpi"))
            self.stack.add_titled(self._build_buttons_page(), "buttons",
                                  tr("tab_buttons"))

        def _stack_children(self):
            child = self.stack.get_first_child()
            while child is not None:
                yield child
                child = child.get_next_sibling()

        def _on_language(self, dropdown, _param=None) -> None:
            if self._syncing:
                return
            lang = LANGUAGES[dropdown.get_selected()]
            if lang != self.tr.language:
                self.tr.set_language(lang)
                self.tr.save()

        def _rebuild(self) -> None:
            previous = self._last_state
            self._syncing = True
            self.lang_dropdown.set_selected(LANGUAGES.index(self.tr.language))
            self._build_ui()
            self._syncing = False
            if previous is not None:
                self._apply_state(previous, None)

        # ------------------------------------------------------------------
        # pages
        # ------------------------------------------------------------------
        def _build_status_page(self) -> Gtk.Widget:
            tr = self.tr
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
            page.set_margin_top(16)
            page.set_margin_bottom(16)
            page.set_margin_start(16)
            page.set_margin_end(16)

            info = section(tr("section_device"))
            self.info_rows = {}
            for key in ("name", "usb", "firmware", "battery", "device"):
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
                row.append(labelled(tr(key)))
                value = Gtk.Label(label="-")
                value.set_xalign(0.0)
                value.set_hexpand(True)
                value.set_selectable(True)
                row.append(value)
                info.inner.append(row)
                self.info_rows[key] = value
            page.append(info)

            battery_box = section(tr("section_battery"))
            self.battery_bar = Gtk.LevelBar()
            self.battery_bar.set_min_value(0)
            self.battery_bar.set_max_value(100)
            self.battery_bar.set_value(0)
            self.battery_bar.set_size_request(-1, 10)
            battery_box.inner.append(self.battery_bar)
            self.battery_text = Gtk.Label(label="-")
            self.battery_text.set_xalign(0.0)
            battery_box.inner.append(self.battery_text)
            page.append(battery_box)

            actions = section(tr("section_save"))
            save_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.save_button = Gtk.Button(label=tr("save_button"))
            self.save_button.add_css_class("suggested-action")
            self.save_button.connect("clicked", self._on_save)
            save_row.append(self.save_button)
            hint = Gtk.Label(label=tr("save_hint"))
            hint.set_wrap(True)
            hint.set_xalign(0.0)
            hint.add_css_class("dim-label")
            actions.inner.append(save_row)
            actions.inner.append(hint)
            page.append(actions)

            return page

        def _build_led_page(self) -> Gtk.Widget:
            tr = self.tr
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
            page.set_margin_top(16)
            page.set_margin_bottom(16)
            page.set_margin_start(16)
            page.set_margin_end(16)

            self.zone_widgets = {}
            for key, title_key in (("logo", "logo"), ("wheel", "wheel")):
                title = tr(title_key)
                block = section(title)

                effect_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
                effect_row.append(labelled(tr("effect")))
                dropdown = Gtk.DropDown.new_from_strings(
                    [tr(key) for key, _ in EFFECT_LABELS]
                )
                dropdown.set_hexpand(True)
                dropdown.connect("notify::selected", self._on_led_changed)
                effect_row.append(dropdown)
                block.inner.append(effect_row)

                colour_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                colour_row.append(labelled(tr("colour")))
                swatches = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
                swatches.set_hexpand(True)
                buttons = []
                for name_key, rgb in PRESETS:
                    btn = Gtk.Button()
                    btn.set_tooltip_text(tr(name_key))
                    btn.add_css_class("circular")
                    btn.set_size_request(24, 24)
                    provider = Gtk.CssProvider()
                    provider.load_from_string(
                        f"button {{ background: {fmt_rgb(rgb)}; "
                        f"min-width: 20px; min-height: 20px; }}"
                    )
                    btn.get_style_context().add_provider(
                        provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                    )
                    btn.connect(
                        "clicked", lambda *_a, r=rgb, k=key: self._pick_colour(k, r)
                    )
                    swatches.append(btn)
                    buttons.append((btn, rgb))
                colour_row.append(swatches)
                block.inner.append(colour_row)

                colour_display = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                colour_button = Gtk.ColorButton()
                colour_button.set_title(f"{title} — {tr('colour')}")
                colour_button.connect(
                    "notify::rgba",
                    lambda *_args, k=key: self._on_colour_button(k, *_args[:1]),
                )
                colour_display.append(labelled(tr("custom")))
                colour_display.append(colour_button)
                block.inner.append(colour_display)

                bright_row, bright_scale = self._slider(tr("brightness"), 0, 100, 100)
                bright_scale.connect("value-changed", self._on_led_changed)
                block.inner.append(bright_row)

                speed_row, speed_scale = self._slider(tr("effect_speed"), 0, 100, 50)
                speed_scale.connect("value-changed", self._on_led_changed)
                block.inner.append(speed_row)

                page.append(block)
                self.zone_widgets[key] = {
                    "effect": dropdown,
                    "swatches": buttons,
                    "colour": colour_button,
                    "brightness": bright_scale,
                    "speed": speed_scale,
                }

            both_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            apply_all = Gtk.Button(label=tr("apply_both"))
            apply_all.connect("clicked", self._on_apply_both)
            both_row.append(apply_all)
            page.append(both_row)

            return page

        def _build_dpi_page(self) -> Gtk.Widget:
            tr = self.tr
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
            page.set_margin_top(16)
            page.set_margin_bottom(16)
            page.set_margin_start(16)
            page.set_margin_end(16)

            block = section(tr("section_dpi"))
            self.dpi_rows = []
            for slot in range(5):
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

                enable = Gtk.CheckButton(label=tr("profile", n=slot + 1))
                enable.connect("toggled", self._on_dpi_toggled, slot)
                row.append(enable)

                spin = Gtk.SpinButton.new_with_range(50, 16000, 50)
                spin.set_hexpand(True)
                spin.connect("value-changed", self._on_dpi_value, slot)
                row.append(spin)

                active = Gtk.Button(label=tr("activate"))
                active.connect("clicked", lambda *_a, s=slot: self._set_active(s))
                row.append(active)

                block.inner.append(row)
                self.dpi_rows.append({"enable": enable, "spin": spin, "active": active})
            page.append(block)

            poll = section(tr("section_polling"))
            poll_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            poll_row.append(labelled(tr("rate")))
            self.poll_dropdown = Gtk.DropDown.new_from_strings(
                [f"{hz} Hz" for hz in sorted(POLLING)]
            )
            self.poll_dropdown.set_selected(3)   # 1000 Hz default
            self.poll_dropdown.set_hexpand(True)
            poll_row.append(self.poll_dropdown)
            apply_poll = Gtk.Button(label=tr("apply"))
            apply_poll.connect("clicked", self._on_polling)
            poll_row.append(apply_poll)
            poll.inner.append(poll_row)
            note = Gtk.Label(label=tr("polling_note"))
            note.set_wrap(True)
            note.set_xalign(0.0)
            note.add_css_class("dim-label")
            poll.inner.append(note)
            page.append(poll)

            return page

        def _build_buttons_page(self) -> Gtk.Widget:
            tr = self.tr
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
            page.set_margin_top(16)
            page.set_margin_bottom(16)
            page.set_margin_start(16)
            page.set_margin_end(16)

            block = section(tr("section_buttons"))

            warning = Gtk.Label(label=tr("buttons_warning"))
            warning.set_wrap(True)
            warning.set_xalign(0.0)
            warning.add_css_class("dim-label")
            block.inner.append(warning)

            functions = (
                [tr("unchanged")]
                + [f"{tr('mouse')}: {n}" for n in MOUSE_CODES]
                + [f"{tr('media')}: {n}" for n in MEDIA_CODES]
                + [f"{tr('dpi')}: {n}" for n in DPI_CODES]
            )

            self.button_rows = []
            for index, name in enumerate(BUTTON_NAMES):
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                row.append(labelled(tr(BUTTON_KEY_NAMES.get(name, name))))
                dropdown = Gtk.DropDown.new_from_strings(functions)
                dropdown.set_hexpand(True)
                row.append(dropdown)
                apply = Gtk.Button(label=tr("apply"))
                apply.connect("clicked", self._on_button_apply, index, dropdown)
                row.append(apply)
                block.inner.append(row)
                self.button_rows.append(dropdown)

            page.append(block)
            return page

        # ------------------------------------------------------------------
        # small widgets
        # ------------------------------------------------------------------
        @staticmethod
        def _slider(text: str, low: int, high: int, value: int):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.append(labelled(text))
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, low, high, 1)
            scale.set_value(value)
            scale.set_hexpand(True)
            scale.set_draw_value(True)
            row.append(scale)
            return row, scale

        # ------------------------------------------------------------------
        # feedback
        # ------------------------------------------------------------------
        def _say(self, message: str, error: bool = False) -> None:
            self.banner_label.set_text(message)
            if error:
                self.banner.add_css_class("error")
            else:
                self.banner.remove_css_class("error")
            self.banner.set_visible(True)
            # Info messages auto-hide; errors stay until the next successful read,
            # otherwise "the mouse is asleep" disappears and the UI looks broken.
            if not error:
                GLib.timeout_add_seconds(
                    4, lambda: self.banner.set_visible(False) or False
                )

        def _on_save(self, *_):
            self.worker.run(lambda d: d.save(), lambda r, e: self._say(
                e or self.tr("saved"), bool(e)))

        # ------------------------------------------------------------------
        # data loading
        # ------------------------------------------------------------------
        def reload(self) -> None:
            self.status.set_text(self.tr("reading"))

            def work(d):
                mode, present = d.connectivity()
                data = {"mode": mode, "present": present, "partial": []}
                if present:
                    # Read each block independently: the mouse can fall asleep
                    # mid-refresh, and one failure must not lose the rest.
                    for key, fn in (
                        ("hw", d.hw_info),
                        ("battery", d.battery),
                        ("dpi", d.dpi_state),
                        ("led", d.led_state),
                        ("buttons", d.buttons_state),
                    ):
                        try:
                            data[key] = fn()
                        except DartError:
                            data["partial"].append(key)
                    present = not data["partial"]
                    data["present"] = present
                data["path"] = d.path
                return data

            self.worker.run(work, self._apply_state)

        def _apply_state(self, data, error) -> None:
            if error:
                self.status.set_text(self.tr("error"))
                self._say(error, error=True)
                return

            self.status.set_text(
                self.tr("wireless") if data["mode"] == 1 else self.tr("wired")
            )
            if not data["present"]:
                self._say(self.tr("asleep"), error=True)
                # Show placeholders rather than empty fields, so it is obvious the
                # read failed instead of the values being zero.
                placeholder = "—"
                for key in ("name", "usb", "firmware", "battery"):
                    self.info_rows[key].set_text(placeholder)
                self.info_rows["device"].set_text(data["path"])
                if not data.get("hw"):
                    return

            self._last_state = data
            self.banner.set_visible(False)

            hw = data.get("hw")
            if hw is not None:
                self.info_rows["name"].set_text(hw.name)
                self.info_rows["usb"].set_text(f"{hw.vendor_id:04x}:{hw.product_id:04x}")
                self.info_rows["firmware"].set_text(hw.firmware)
            self.info_rows["device"].set_text(data["path"])

            battery = data.get("battery")
            if battery is not None:
                charge_key = "charging" if battery.charging else "on_battery"
                self.info_rows["battery"].set_text(
                    f"{battery.percent}% ({self.tr(charge_key)})"
                )
                self.battery_bar.set_value(battery.percent)
                self.battery_text.set_text(f"{battery.percent}%")

            # LED
            led = data.get("led")
            if led is None:
                return
            self._loading = True
            for key in ("logo", "wheel"):
                zone = led[key]
                w = self.zone_widgets[key]
                index = next(
                    (i for i, (_, code) in enumerate(EFFECT_LABELS) if code == zone.effect),
                    0,
                )
                w["effect"].set_selected(index)
                w["brightness"].set_value(zone.brightness)
                w["speed"].set_value(ui_speed(zone.speed))
                colour = Gdk.RGBA()
                colour.parse(fmt_rgb(zone.rgb))
                w["colour"].set_rgba(colour)
            self._loading = False

            # DPI
            dpi = data.get("dpi")
            if dpi is None:
                return
            self._loading = True
            for slot, row in enumerate(self.dpi_rows):
                enabled = dpi.values[slot] is not None
                row["enable"].set_active(enabled)
                row["spin"].set_sensitive(enabled)
                row["spin"].set_value(dpi.values[slot] or 800)
                row["active"].set_sensitive(enabled)
                if slot == dpi.active:
                    row["active"].add_css_class("suggested-action")
                else:
                    row["active"].remove_css_class("suggested-action")
            self._loading = False

            # Buttons: show stored values read-only, no editing preselected
            for row in self.button_rows:
                row.set_selected(0)

        # ------------------------------------------------------------------
        # handlers
        # ------------------------------------------------------------------
        def _pick_colour(self, zone: str, rgb) -> None:
            colour = Gdk.RGBA()
            colour.parse(fmt_rgb(rgb))
            self.zone_widgets[zone]["colour"].set_rgba(colour)

        def _on_colour_button(self, zone: str, button=None) -> None:
            if self._loading:
                return
            # Read the colour from the widget rather than from the signal payload:
            # "notify::rgba" passes a GParamSpec, not the colour.
            widget = button if button is not None else self.zone_widgets[zone]["colour"]
            rgba = widget.get_rgba()
            rgb = (int(rgba.red * 255), int(rgba.green * 255), int(rgba.blue * 255))
            self._push_led(zone, rgb)

        def _on_led_changed(self, *_):
            if self._loading:
                return
            for zone in ("logo", "wheel"):
                w = self.zone_widgets[zone]
                rgba = w["colour"].get_rgba()
                rgb = (int(rgba.red * 255), int(rgba.green * 255), int(rgba.blue * 255))
                self._push_led(zone, rgb)

        def _push_led(self, zone: str, rgb) -> None:
            w = self.zone_widgets[zone]
            effect = EFFECT_LABELS[w["effect"].get_selected()][1]
            brightness = int(w["brightness"].get_value())
            speed = protocol_speed(int(w["speed"].get_value()))
            target = LED_LOGO if zone == "logo" else LED_SCROLL

            def work(d):
                d.set_led(zone=target, effect=effect, rgb=rgb,
                          brightness=brightness, speed=speed)

            self.worker.run(work, lambda r, e: e and self._say(e, error=True))

        def _on_apply_both(self, *_):
            w = self.zone_widgets["logo"]
            effect = EFFECT_LABELS[w["effect"].get_selected()][1]
            rgba = w["colour"].get_rgba()
            rgb = (int(rgba.red * 255), int(rgba.green * 255), int(rgba.blue * 255))
            brightness = int(w["brightness"].get_value())
            speed = protocol_speed(int(w["speed"].get_value()))

            def work(d):
                d.set_led(zone=LED_BOTH, effect=effect, rgb=rgb,
                          brightness=brightness, speed=speed)

            self.worker.run(work, lambda r, e: self._say(
                e or self.tr("applied_both"), bool(e)))

        def _on_dpi_toggled(self, check, slot: int) -> None:
            if self._loading:
                return
            self.dpi_rows[slot]["spin"].set_sensitive(check.get_active())

            def work(d):
                state = d.dpi_state()
                bit = 1 << slot
                mask = state.enabled_mask | bit if check.get_active() \
                    else state.enabled_mask & ~bit
                d.set_dpi_enabled(mask)

            self.worker.run(work, lambda r, e: e and self._say(e, error=True))

        def _on_dpi_value(self, spin, slot: int) -> None:
            if self._loading:
                return
            value = int(spin.get_value())

            def work(d):
                d.set_dpi_value(slot, value)

            self.worker.run(work, lambda r, e: e and self._say(e, error=True))

        def _set_active(self, slot: int) -> None:
            def work(d):
                d.set_dpi_active(slot)

            self.worker.run(work, lambda r, e: self._say(
                e or self.tr("profile_active", n=slot + 1), bool(e)))

        def _on_polling(self, *_):
            hz = sorted(POLLING)[self.poll_dropdown.get_selected()]

            def work(d):
                d.set_polling(hz)

            self.worker.run(work, lambda r, e: self._say(
                e or self.tr("polling_set", hz=hz), bool(e)))

        def _on_button_apply(self, button, index: int, dropdown) -> None:
            selected = dropdown.get_selected()
            if selected == 0:
                self._say(self.tr("pick_function"), error=True)
                return
            label = dropdown.get_model().get_string(selected)
            kind_name, _, function = label.partition(": ")
            # map the localized prefix back to the protocol type
            for key, internal in ((self.tr("mouse"), "mouse"),
                                  (self.tr("media"), "media"),
                                  (self.tr("dpi"), "dpi")):
                if kind_name == key:
                    kind_name = internal
                    break
            function = function.strip()

            kind = None
            code = None
            if kind_name == "mouse":
                kind, code = 0x01, MOUSE_CODES[function]
            elif kind_name == "media":
                kind, code = 0x03, MEDIA_CODES[function]
            elif kind_name == "dpi":
                kind, code = 0x07, DPI_CODES[function]

            def work(d):
                d.set_button(index, kind, code)

            self.worker.run(work, lambda r, e: self._say(
                e or self.tr("remapped", button=BUTTON_NAMES[index]), bool(e)))


    PAGE_ALIASES = {
        "status": "status",
        "lighting": "led",
        "led": "led",
        "dpi": "dpi",
        "buttons": "buttons",
    }


    class DartGui(Gtk.Application):
        def __init__(self, start_page: str = "status", tr: Optional[Translator] = None):
            super().__init__(application_id=APP_ID)
            self.start_page = start_page
            self.tr = tr or Translator()

        def do_activate(self) -> None:
            window = DartWindow(self, self.tr)
            window.stack.set_visible_child_name(self.start_page)
            window.present()
    # expose the GUI classes to gui_main()
    globals().update(locals())


def gui_main(argv: Optional[list[str]] = None) -> int:
    argv = argv if argv is not None else sys.argv
    page = "status"
    tr = Translator()
    tr.load()
    for index, arg in enumerate(argv):
        if arg == "--lang" and index + 1 < len(argv):
            tr.set_language(argv[index + 1].lower())
        elif arg.startswith("--lang="):
            tr.set_language(arg.split("=", 1)[1].lower())
    for index, arg in enumerate(argv):
        if arg == "--page" and index + 1 < len(argv):
            requested = argv[index + 1].lower()
            page = PAGE_ALIASES.get(requested)
            if page is None:
                print(
                    f"unknown page '{requested}'; "
                    f"choose from {', '.join(sorted(PAGE_ALIASES))}",
                    file=sys.stderr,
                )
                return 2
        elif arg.startswith("--page="):
            requested = arg.split("=", 1)[1].lower()
            page = PAGE_ALIASES.get(requested)
            if page is None:
                print(f"unknown page '{requested}'", file=sys.stderr)
                return 2
    app = DartGui(start_page=page, tr=tr)
    return app.run([argv[0]])




# ==========================================================================
# entry point
# ==========================================================================


def main(argv: Optional[list[str]] = None) -> int:
    """Run the CLI, or the GUI when the first argument is 'gui'."""
    argv = list(sys.argv if argv is None else argv)

    # `gui` is a dartctl subcommand here; in the modular build the GUI has its
    # own executable.
    if len(argv) > 1 and argv[1] == "gui":
        _define_gui()
        return gui_main([argv[0], *argv[2:]])

    # argparse wants the arguments without the program name
    return cli_main(argv[1:])


if __name__ == "__main__":
    sys.exit(main())
