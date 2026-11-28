# dartctl — HyperX Pulsefire Dart control for Linux

A complete, dependency-free implementation of the HyperX **NGENUITY** HID
protocol, so the mouse can be configured on Linux without the Windows-only
vendor software.

Recovered and verified against a **Pulsefire Dart wireless dongle
(`03f0:068e`)**. The same command set covers the Kingston-branded units
(`0951:16e1` / `0951:16e2`) and the wired HP variant (`03f0:088e`).

Full byte-level documentation with evidence: **[PROTOCOL.md](PROTOCOL.md)**.

The whole project is **one file**, `dartctl.py` (~2.1k lines): protocol layer,
CLI, GTK4 GUI and translations. Everything else is packaging and tests.

| File | Purpose |
|---|---|
| **`dartctl.py`** | the entire implementation |
| `package.nix` | Nix derivation (CLI + GUI + desktop entry) |
| `default.nix` | NixOS module (`programs.dartctl.enable`) |
| `test_*.py`, `run_tests.py` | 102 tests |
| `PROTOCOL.md` | byte-level protocol notes with evidence |
| `HANDOFF.md` | development notes / pitfalls (Japanese) |

---

## Feature coverage

| Feature | Status |
|---|---|
| Device info (name, USB IDs, firmware) | verified |
| Battery percentage and charging state | verified |
| LED colour / brightness / effect / speed | verified |
| LED zones (logo, scroll wheel) independently | verified |
| DPI profile values (50–16000) | verified |
| DPI enable mask and active profile | verified |
| Button remapping (mouse / media / keyboard / DPI) | verified |
| Polling rate 125 / 250 / 500 / 1000 Hz | written, not readable back |
| Save to on-board memory (`0xDE`) | verified |
| Low-power warning threshold | written, not readable back |
| DPI profile colours | write-only |
| Macros | implemented, **unverified on hardware** |
| Event decoding (button presses, sleep/wake, battery) | documented, not surfaced in the CLI |

---

## Requirements

* Linux with `hidraw`
* Python 3.8+ — standard library only, nothing to install

### Device permissions

`/dev/hidraw*` is root-only by default. Install a udev rule:

```
# /etc/udev/rules.d/99-hyperx-pulsefire-dart.rules
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="03f0", ATTRS{idProduct}=="068e", GROUP="users", MODE="0660", TAG+="uaccess"
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="03f0", ATTRS{idProduct}=="088e", GROUP="users", MODE="0660", TAG+="uaccess"
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0951", ATTRS{idProduct}=="16e1", GROUP="users", MODE="0660", TAG+="uaccess"
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0951", ATTRS{idProduct}=="16e2", GROUP="users", MODE="0660", TAG+="uaccess"
```

```bash
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=hidraw --action=change
```

`TAG+="uaccess"` alone is not enough here: logind does not classify this vendor
collection as an input device, so the explicit `GROUP`/`MODE` is what actually
grants access.

On NixOS use `programs.dartctl.enable = true;` from `dartctl.nix`, which ships
the same rules as `services.udev.extraRules`.

---

## Usage

**The mouse must be awake.** The dongle answers even while the mouse sleeps, but
with a "not available" marker. `dartctl` detects that and tells you, instead of
printing meaningless values.

```bash
./dartctl.py wake          # block until the mouse answers
./dartctl.py info          # battery, DPI table, LED state
```

### LEDs

```bash
./dartctl.py led --color ff0000                         # both zones, red
./dartctl.py led --zone logo --color 00aaff
./dartctl.py led --zone wheel --effect breathing --color 8000ff --speed 30
./dartctl.py led --effect spectrum --brightness 40
./dartctl.py led-off
./dartctl.py led --color 00ff00 --save                  # persist to flash
```

Zones: `logo`, `wheel`, `both`.
Effects: `static`, `spectrum`, `spectrum-alt`, `breathing`, `reactive`.

`--speed` is 0–100 with **higher = faster**. The protocol itself stores the
inverse (`0x00` fastest, `0x64` slowest) and `dartctl` converts.

### DPI

```bash
./dartctl.py dpi list
./dartctl.py dpi set 3 1600        # profile 3 -> 1600 dpi
./dartctl.py dpi active 3
./dartctl.py dpi enable --mask 0x1f    # enable all five profiles
./dartctl.py dpi color 2 ff8800        # write-only
```

Profiles are numbered **1–5**. `dpi set` enables the profile first if needed,
because the firmware **silently drops writes to disabled profiles**.

### Buttons

```bash
./dartctl.py buttons list
./dartctl.py buttons set forward media next
./dartctl.py buttons set back keyboard 0x04
./dartctl.py buttons set dpi dpi toggle
./dartctl.py buttons set right mouse middle
```

Buttons: `left`, `right`, `middle`, `forward`, `back`, `dpi`.

Functions: mouse buttons; media keys `play` `stop` `prev` `next` `mute`
`volup` `voldown`; DPI actions `toggle` `cycle-up` `cycle-down` `cycle`;
`disabled`; or a numeric HID keyboard usage id.

> A factory-fresh unit reports every button as `01 01 01`. Read that as a
> placeholder, not as the effective mapping.

### Macros (experimental)

```bash
./dartctl.py macro middle key:0x04 delay:100 key:0x05
./dartctl.py macro back key:0x04 --modifiers lctrl
./dartctl.py macro forward mouse:left delay:250
```

The packet geometry follows the public NGENUITY notes but has **not been
confirmed on this unit**. Treat it as a starting point for further research;
`dartctl raw` exists for exactly that.

### Polling rate

```bash
./dartctl.py polling 1000 --save
```

The device accepts the command without complaint but never reports the current
rate back, so the change cannot be verified over HID.

### Persistence

Writes take effect immediately but live in RAM. Without `--save` they are lost
when the mouse sleeps or the dongle is re-plugged.

```bash
./dartctl.py save
```

### Raw packets

```bash
./dartctl.py raw "d2 20 00 08 ff 00 00 ff 00 00 64 00"     # set both zones red
./dartctl.py raw "52" --read 32                            # query LED state
```


---

## GUI

`dartgui` is a native **GTK4** control panel. It is built for Wayland (tested on
Hyprland) and needs no XWayland.

![Lighting tab, Japanese](docs/screenshots/ja-lighting.png)

*日本語 UI。英語版は下の表から。*


### Pages

| Page | Contents |
|---|---|
| Status | name, USB ID, firmware, device path, battery bar, save button |
| Lighting | per-zone effect, preset colours + colour picker, brightness, speed, "apply to both" |
| DPI | five profiles with enable checkboxes, DPI spin buttons, activate buttons, polling rate |
| Buttons | per-button function dropdown (mouse / media / DPI) with an explicit Apply |

<details>
<summary><b>日本語 UI</b></summary>

| | |
|---|---|
| [![](docs/screenshots/ja-status.png)](docs/screenshots/ja-status.png) | [![](docs/screenshots/ja-lighting.png)](docs/screenshots/ja-lighting.png) |
| [![](docs/screenshots/ja-dpi.png)](docs/screenshots/ja-dpi.png) | [![](docs/screenshots/ja-buttons.png)](docs/screenshots/ja-buttons.png) |

</details>

<details>
<summary><b>English UI</b></summary>

| | |
|---|---|
| [![](docs/screenshots/en-status.png)](docs/screenshots/en-status.png) | [![](docs/screenshots/en-lighting.png)](docs/screenshots/en-lighting.png) |
| [![](docs/screenshots/en-dpi.png)](docs/screenshots/en-dpi.png) | [![](docs/screenshots/en-buttons.png)](docs/screenshots/en-buttons.png) |

</details>

Taken on this machine with the real mouse attached — the values in the
screenshots (battery, firmware, DPI table) are read from the device.

Every write happens off the GTK main loop on a worker thread, so the window
never freezes while the mouse acknowledges a packet.

### Language

A selector in the header bar switches between English and Japanese; the choice
is remembered in `~/.config/dartgui/settings.json`. Switching rebuilds the
window in place and keeps the values already loaded.

### Running

```bash
dartgui                                  # defaults from settings.json
dartgui --lang ja                         # Japanese
dartgui --page lighting                   # start on a specific page
dartgui --lang en --page dpi
```

### Launcher integration

The package ships its own desktop entry and icon, so `dartgui` appears in any
XDG launcher (wofi, rofi, fuzzel, Quickshell, GNOME, KDE) once installed:

```
share/applications/dartgui.desktop
share/icons/hicolor/scalable/apps/dartgui.svg
```

Search terms: `mouse`, `hyperx`, `pulsefire`, `dart`, `dpi`, `rgb`, `led`
(and the Japanese equivalents). `StartupWMClass` is set so the compositor
groups the window with the launcher entry instead of showing a blank name.

For a per-user install without NixOS:

```bash
./install-user.sh
```

### Building

```bash
nix-build -E 'with import <nixpkgs> {}; callPackage ./package-gui.nix {}'
```

The derivation wraps the script with the GTK4 typelib and library paths. Note
that `pango` and `glib` must be referenced through their `out` output — the bare
attribute resolves to `bin`, which ships no typelibs and produces
`Typelib file for namespace 'PangoCairo' not found`.

---

## NixOS

```nix
imports = [ ./dartctl.nix ];
programs.dartctl.enable = true;   # installs the CLI + udev rules
```

Build standalone:

```bash
nix-build -E 'with import <nixpkgs> {}; callPackage ./package.nix {}'
```

---

## Tests

```bash
python3 run_tests.py
```

**102 tests** across six suites:

| Suite | Covers |
|---|---|
| `test_dartctl.py` (33) | packet layout and response parsing, pinned to byte images captured from the device |
| `test_cli.py` (21) | argument handling for every subcommand |
| `test_macro.py` (16) | macro row/packet construction and round-tripping |
| `test_i18n.py` (16) | translations are complete, persistence, fallbacks |
| `test_gui.py` (8) | language selector wiring and signal-handler signatures |
| `test_contract.py` (8) | GUI/CLI call sites match the `Dart` signature |

```bash
python3 run_tests.py
```

### A note on the zone selector

The firmware **ignores `0x20` ("both zones")** on this model. Sending it is
silently dropped, which looks exactly like "the colour never changes". `dartcore`
therefore expands `LED_BOTH` into two single-zone writes, and `set_led_zone`
rejects `0x20` outright. Verified on hardware:

```
red   logo=(255,0,0) wheel=(255,0,0)  OK
green logo=(0,255,0) wheel=(0,255,0)  OK
blue  logo=(0,0,255) wheel=(0,0,255)  OK
white logo=(255,255,255) wheel=(255,255,255)  OK
```

---

## How the protocol was recovered

The command set is publicly documented for the Kingston IDs, but this
implementation is based on direct measurement of `03f0:068e`. Six findings
differ from, or go beyond, the older public notes:

1. **The reply length byte is at offset `0x03`**, and a sleeping mouse is
   signalled by `bytes[2:4] == 02 ec` — not by a timeout. Treating that marker as
   real data silently produced wrong values (this happened during the work).
2. **The LED effect is two bytes: class then variant**, read as
   `(class << 4) | variant`. The public notes describe a 16-bit
   little-endian value.
3. **Each LED zone block is 10 bytes**, so the wheel block starts at `0x0E`,
   not `0x0B`.
4. **The DPI enable mask uses direct bit order** (bit 0 = profile 1), the
   reverse of what the public notes claim.
5. **DPI writes to a disabled profile are dropped by the firmware** in silence.
6. **The host cannot wake the mouse.** Sending writes and polling does not bring
   `present` back to 1; only physically moving or switching on the mouse does.

Evidence for each is in [PROTOCOL.md](PROTOCOL.md).

---

## Limitations

* Macros are unverified on hardware.
* DPI profile colours can be written but are never reported back.
* The polling rate cannot be read back.
* Unsolicited event packets (`0xFF …`) are documented but not decoded by the
  CLI.
