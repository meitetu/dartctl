# HyperX Pulsefire Dart — NGENUITY protocol reference

Target hardware in this investigation: **HyperX Pulsefire Dart, wireless
dongle, USB `03f0:068e`** (HP vendor ID; the same device appears as
`0951:16e1` on Kingston-branded units, and `03f0:088e` / `0951:16e2` when
connected by cable).

Everything below was verified on the physical device. Where a field is still
unresolved it is marked **UNVERIFIED** rather than guessed.

---

## 1. HID interface layout

`03f0:068e` exposes three HID collections:

| iface | usage page | usage | reports | purpose |
|---|---|---|---|---|
| 0 | `0x01` Generic Desktop | Mouse | numbered | pointer input |
| 1 | `0x01` / `0x0C` | Keyboard / Consumer | numbered | keyboard + media keys |
| 2 | `0xFF00` vendor | `0x01` | **unnumbered** 64 B IN/OUT/FEATURE | control channel |

Only **interface 2** speaks the NGENUITY protocol. Its report descriptor:

```
06 00 ff        Usage Page (Vendor 0xFF00)
09 01           Usage 0x01
a1 01           Collection (Application)
  09 02           Usage 0x02
  15 00 26 ff 00  Logical Min 0 / Max 255
  75 08 95 40     Report Size 8 / Count 64
  81 02           Input   (64 bytes)
  09 03           Usage 0x03
  91 02           Output  (64 bytes)
  0a 00 ff        Usage 0xFF00
  b1 02           Feature (64 bytes)
c0              End Collection
```

Because no `Report ID` item is present, the report is **unnumbered**.

### Framing

Both of these work and produce identical results:

* **64-byte write**, command byte at offset 0 — matches the descriptor.
* **65-byte write** with a leading `0x00` — what OpenRGB sends
  (`PULSEFIRE_DART_PACKET_SIZE = 65`, "report ID padding + 64 byte payload").

This library uses the plain 64-byte form.

### Replies and the sleep trap

* Replies are 64 bytes, unnumbered, and **byte 0 echoes the command**.
* **Byte 3 is a payload-length field.** Real replies have
  `len != 0` and `bytes[2:4] != 02 ec`.
* When the mouse radio link is asleep the dongle still answers, but with

  ```
  <cmd> 00 02 ec 05 00 00 ...
  ```

  This is **not** a protocol error. Commands return garbage-looking data
  (`02 ec` where the length field should be) until the mouse is woken. Any
  implementation must detect `bytes[2:4] == 02 ec` and treat it as
  "link down", not as a real answer. This was the cause of several bogus
  readings during this investigation.
* The device also emits unsolicited **event** packets beginning with `0xFF`;
  reads must be filtered on the expected command byte.

Handshake: `0x46` reports `mode` and `present`; `present == 0` means the mouse
is asleep.

**The host cannot wake the mouse.** Tested: sending a `0xD2` write, then a burst
of `0x46` polls, leaves `present == 0` indefinitely. Only physically moving the
mouse (or switching it on / plugging the cable in) revives the link. Every tool
must therefore fail with a clear message rather than retrying forever.

---

## 2. Host → device commands

| cmd | meaning | verified |
|---|---|---|
| `0x46` | query connectivity | yes |
| `0x50` | query hardware info | yes |
| `0x51` | query heartbeat / battery | yes |
| `0x52` | query LED settings | yes |
| `0x53` | query DPI settings | yes |
| `0x54` | query button assignments | yes |
| `0xD0` | set polling rate | partially |
| `0xD1` | set low-power warning threshold | documented only |
| `0xD2` | set LED | **yes, fully** |
| `0xD3` | set DPI (select / enable / value / colour) | **yes** |
| `0xD4` | set button assignment | **yes** |
| `0xD5` | set macro assignment | documented only |
| `0xD6` | set macro data | documented only |
| `0xDE` | save to on-board memory | yes |

---

## 3. Reports

### `0x46` connectivity

```
46 00 00 01 01 ...
      ^^ ^^
      |  +-- mouse present (1) / asleep (0)
      +----- link mode: 1 = wireless dongle, 2 = wired
```

### `0x50` hardware info

```
50 00 00 1d  8e 08  f0 03  00 01 01 01  "HyperX Pulsefire Dart"
      ^^ ^^   ^^^^^  ^^^^^  ^^^^^^^^^^^
      len=29  PID LE  VID LE  fw major.minor.rev.build
```

Observed on the target: `pid=0x088e`, `vid=0x03f0`, `fw=1.1.1.0`.
Note the PID reports **`0x088e`** even though USB enumerates `0x068e`.

### `0x51` heartbeat

```
51 00 00 03  45 00  0f 44 0f 00 40 00 00 00 01 00
      ^^     ^^ ^^
      len=3  |  +-- charging (1) / not charging (0)
             +----- battery percent
```

The `0x00 0x40` pair at offsets `0x0A/0x0B` has been observed toggling between
`00 40` and `40 00`; its meaning is **UNVERIFIED**.

### `0x52` LED settings

```
52 00 00 11 | 02 00 46 1e | 00 00 ff | 00 00 ff | 02 00 46 1e | 00 00 ff | 00 00 ff
      ^^      ^^^^^^^^^^^^   ^^^^^^^^^   ^^^^^^^^^   ^^^^^^^^^^^^   ^^^^^^^^^   ^^^^^^^^^
      len=17  logo block     logo rgb    logo rgb2   wheel block    wheel rgb   wheel rgb2
```

**Each zone block is 10 bytes.** Logo starts at `0x04`, wheel at `0x0E`.

| off | field |
|---|---|
| +0 | effect class (high nibble) |
| +1 | effect variant (low nibble) |
| +2 | speed |
| +3 | brightness (`0x00`–`0x64`) |
| +4..+6 | primary RGB |
| +7..+9 | secondary RGB (breathing second colour) |

The two effect bytes encode the **same value** that the host sends as a single
`0xD2` byte: `effect == (class << 4) | variant`.

| sent value | class | variant | mode |
|---|---|---|---|
| `0x00` | 0 | 0 | static colour |
| `0x02` | 0 | 2 | *unknown, seen on a factory-configured unit* |
| `0x10` | 1 | 0 | spectrum (alternate opcode) |
| `0x12` | 1 | 2 | spectrum cycle |
| `0x20` | 2 | 0 | breathing |
| `0x30` | 3 | 0 | reactive / trigger fade |

> Two corrections to the older public notes:
> * The effect is **not** a 16-bit little-endian value at `+0/+1`. Writing
>   `0x20` yields `20 00`, writing `0x12` yields `12 00` — the bytes are
>   `class` and `variant`, read in that order.
> * The wheel block starts at **`0x0E`, not `0x0B`**. Assuming `0x0B` makes the
>   wheel appear to have a garbage effect and shifts every colour by 3 bytes.

Speed is **inverted**: `0x00` is fastest, `0x64` slowest.

### `0x53` DPI settings

```
53 00 00 21 | 02 0f 02 | 00 40 01 | 10 00 | ...
      ^^     ^^ ^^ ^^
      len=33 |  |  +-- ?
             |  +----- enabled profile bitmask
             +-------- active profile
```

Verified offsets:

| off | field | evidence |
|---|---|---|
| `0x04` | active profile index | writing `D3 00 00 01 04` makes `0x04` = `04` |
| `0x05` | enabled profile bitmask | writing `D3 01 00 01 15` makes `0x05` = `15` |
| `0x06` | **UNVERIFIED** | usually mirrors the active profile; do not rely on it |
| `0x0C + 2n` | DPI of profile slot `n` (`n` = 0..4) | LE, value = dpi / 50 |

**Bit order of the enable mask is DIRECT, not reversed.** The older public
notes claim bit 0 is profile 5; the device actually uses **bit 0 = profile 1**.
Evidence: with mask `0x0f` and latching all four pairs:

```
0x0C = 0x0320 ( 800 dpi)
0x0E = 0x0640 (1600 dpi)
0x10 = 0x0C80 (3200 dpi)
0x12 = 0x3E80 (16000 dpi)
```

so the stored slots are p1..p4 exactly in the order expected for bits 0..3.

### DPI writes only land on enabled profiles

With the stock mask `0x0f` (four profiles), writes to a slot whose bit is clear
are silently ignored — the reply keeps the previous value. Enable the profile
first:

```
D3 01 00 01 <mask>     # enable
D3 02 <slot> 02 <lo> <hi>   # then store
```

`dartctl dpi set <n> <dpi>` handles this automatically.

### DPI colours are not readable

`D3 03 <profile> 03 <r> <g> <b>` is accepted, but the colours never appear in
the `0x53` reply (the tail bytes stay `00`). Either the command requires a
different sub-mode, or the reply simply never carries colours. Writing is
implemented, reading is not claimed.

### `0x54` button assignments

```
54 00 00 0c | 01 01 01 | 01 01 01 | ...
      ^^     ^^^^^^^^^  ^^^^^^^^^
      len=12  button 0   button 1
```

Three bytes per button, six buttons (`0x04`–`0x15`):

```
<assignment type> <function code> <extra>
```

| off | field |
|---|---|
| +0 | assignment type: `01` mouse, `02` keyboard, `03` media, `04` macro, `07` DPI |
| +1 | function code (HID usage id, media code, …) |
| +2 | `0x04` normally, `0x00` for macros |

Verified: writing `D4 <button> <type> 02 <code> <extra>` changes exactly the
three bytes starting at `0x04 + 3*button`, read back unchanged by `0x54`.

A factory-fresh unit reports all six buttons as `01 01 01`, i.e. "mouse
function, code 1" for every button, which is clearly a default placeholder
rather than a real mapping. Do not treat those bytes as the effective mapping
unless you have written them yourself.

## 4. Device → host events

Unsolicited packets start with `0xFF`:

```
ff 03 <profile> <charging> <sleep> 00 <dpi_btn> <buttons> ...
```

| off | meaning |
|---|---|
| `0x02` | active profile |
| `0x03` | cable connected / charging |
| `0x04` | `0x00` going to sleep, `0x01` woken |
| `0x06` | `0x00` none, `0x02` DPI toggle pressed |
| `0x07` | bitmask: `01` left, `02` right, `04` middle, `08` forward, `10` back |

---

## 5. Persistence

`0xDE 0xFF` writes the current configuration to on-board memory. Without it,
settings live only in RAM and are lost when the mouse sleeps or the dongle is
re-plugged.

---

## 6. Device access on Linux

`/dev/hidraw*` is `root:root 0600` by default, so nothing works as a normal
user. Two options:

**Runtime rule (survives until reboot, no config change):**

```bash
sudo tee /run/udev/rules.d/99-hyperx-pulsefire-dart.rules <<'EOF'
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="03f0", ATTRS{idProduct}=="068e", GROUP="users", MODE="0660", TAG+="uaccess"
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="03f0", ATTRS{idProduct}=="088e", GROUP="users", MODE="0660", TAG+="uaccess"
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0951", ATTRS{idProduct}=="16e1", GROUP="users", MODE="0660", TAG+="uaccess"
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0951", ATTRS{idProduct}=="16e2", GROUP="users", MODE="0660", TAG+="uaccess"
EOF
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=hidraw --action=change
```

**Persistent on NixOS:** `services.udev.extraRules` with the same content.

`TAG+="uaccess"` alone did not grant access here because the logind seat rules
do not classify this vendor collection as an input device; the explicit
`GROUP`/`MODE` is what actually worked.

---

## 7. What is NOT verified yet

* DPI profile colours (`D3 03 …`) — writes were accepted but never appeared in
  the `0x53` reply.
* Polling-rate write (`0xD0`) — accepted silently, no query reflects it.
* Low-power warning threshold (`0xD1`).
* Macro upload (`0xD5` / `0xD6`).
* Exact meaning of `0x53` bytes `0x0A/0x0B`, `0x14/0x15`, `0x06`.
* Whether `0xDE` needs to be sent per-zone or once for everything.
