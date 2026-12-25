# Mouse Pad RGB Controller

A Windows desktop program that controls the lighting of an RGB mouse pad from the computer,
for pads that come with no software of their own.

It only uses open, documented lighting protocols and never sends guessed commands to a device:

- **HID LampArray** over USB or Bluetooth (the standard lighting interface in the USB HID specification)
- **WLED** controllers on the home network (Wi-Fi)
- **An add-on controller board** (Raspberry Pi Pico with the firmware in `firmware/`) for pads
  that only take power from USB and have no controller a computer can reach

## Using it

**[Download MousePadRGB.zip](https://github.com/himynameisjohnnyk/mousepad-rgb-controller/raw/main/download/MousePadRGB.zip)**
(Windows 10/11, about 27 MB, nothing to install).

1. Right-click the downloaded zip file and choose **Extract All**.
2. Open the new **MousePadRGB** folder and double-click **Start Mouse Pad RGB**.
3. If Windows asks whether to run it, choose **Run** (or **More info**, then **Run anyway**).
4. The program searches for the mouse pad by itself, the first time it opens and whenever
   something is plugged in, and tells you what it found. Nothing has to be unplugged.
   **Find my mouse pad** runs the search again on request.

A mouse pad whose wire only brings power is invisible to any search. The program says so
plainly when it cannot find the pad, and offers a one-minute unplug test that confirms it.

Starting a new version closes an older copy that is still running in the notification area.

### If the download is blocked

Microsoft Edge checks every download against a list of files it has seen often. A new
version of this program is, by definition, a file it has not seen before, so Edge may say
that the zip "isn't commonly downloaded" or block it. In Edge's download list, point at the
blocked file, click the three dots (**…**), choose **Keep**, then **Show more** and
**Keep anyway**.

This only has to be done once. From version 0.3.1 on, the program updates itself:
**Settings → Check for updates → Update now**. It fetches the new program files itself (a
small download from this repository's `download` folder, checked against its published
size and SHA-256 before anything is replaced) and restarts.

To remove the program, delete the folder.

### Why a zip and not a single .exe

An earlier single-file `.exe` was blocked by Microsoft Defender, which often flags new,
unsigned, self-extracting programs. This package has no program file of its own: it starts
the app's plain `.py` source with the official Python runtime (signed by the Python Software
Foundation) and the Qt libraries (signed by The Qt Company).

## How the project is staged

**1. Hardware investigation.** *Hardware Setup → Step 1* builds a report that answers seven
questions about the pad: power-only or data cable, whether it has its own controller, whether
that controller is programmable, addressable or standard RGB LEDs, proprietary or standard
circuit, whether the controller can be reached or replaced, and whether the LEDs can safely
take an external controller. The program fills in what it can measure itself (the search and
the unplug test). The rest is typed in from looking at the pad and measuring it. Nothing is
assumed: what is not established is reported as "Not determined", and no controller design
is named until the facts it depends on are in. The report can be copied or saved.

**2. Controller design.** For a power-only pad the original controller cannot be talked to,
so it is bypassed by a Raspberry Pi Pico. *Hardware Setup → Step 2* has a drawn wiring
diagram, parts list, connection list, electrical specifications and safe-connection steps for
two designs:

| | Design A: 3-wire addressable LEDs (5 V) | Design B: 4-wire RGB, shared + (5 V) |
|---|---|---|
| Parts | Pico, 330 Ω resistor, 74AHCT125 level shifter and 470–1000 µF capacitor (both recommended) | Pico, 3 logic-level N-MOSFETs, 3 × 220 Ω, 3 × 10 kΩ |
| Pico pins | data on GP0 (pin 1) | red, green, blue gates on GP2, GP3, GP4 (pins 4, 5, 6) |
| Power | VBUS (pin 40) and GND (pin 38); lights held to 400 mA, 100 mA kept for the board | VBUS and GND; pad must measure 450 mA or less on full white |

Clocked LEDs (APA102 type), shared-minus RGB, LEDs soldered on the pad's own control board
and anything that is not 5 V are **not** covered, and the report says so instead of offering
a design.

**3. Firmware** (`firmware/pico_circuitpython/code.py`, CircuitPython). The board keeps its
outputs off until it has been told what is wired to it, runs the lighting effects itself,
keeps the lights inside the USB power budget, remembers the last look through a power cut,
and reports its state. It talks to Windows over USB serial with one text command per line:

| Command | Purpose |
|---|---|
| `MPL?` | identify: firmware version, LED set-up, limits, list of effects it can run |
| `CFG <ws2812\|pwm> <count> <order>` | what is wired to the board |
| `COLOR r g b` · `BRIGHT 0-100` · `SPEED 1-100` | colour, brightness, speed |
| `EFFECT <name>` · `COLORS hex,hex,…` | lighting effect and its colour list |
| `PATTERN <hex per LED>` | a custom per-LED pattern |
| `F <hex per LED>` | one frame drawn by the app (used for anything the board cannot run) |
| `STAT?` | status back to Windows: mode, effect, frame rate, current estimate, dimming, uptime |
| `SAVE` · `OFF` | keep the look for the next power-up · lights off |

**4. Windows application** (Python + PySide6): automatic search, dashboard with a large pad
preview, Lighting Studio (colour wheel, hex and RGB numbers, brightness, speed, effects,
per-zone patterns), profiles, device list, hardware setup, diagnostics, start with Windows,
automatic reconnection.

**5. Effects:** static colour, breathing, colour pulse, rainbow cycle, rainbow wave, colour
transitions, colour sequence, gradient, colour fade, moving gradient and custom per-zone
patterns, each with its own brightness and speed. The board and the on-screen preview draw
them from the same arithmetic, and a test compares the two colour for colour.
Music-reactive lighting is not built.

**6. Verification.** See Status.

## Status

- The program has been opened on a real Windows PC.
- The automated tests pass (128), including the app driving the controller firmware over a
  real operating-system serial port, with the firmware's hardware pins replaced by recorders.
- **Not yet done:** the firmware has not run on a real Pico, and no real LED has changed
  colour in response to this program. Until that has been seen on the actual mouse pad, the
  project is not finished and should not be described as working. Inside the app, the
  Diagnostics page keeps "the device accepted the command" separate from "the lights really
  changed", and only marks the second after it is confirmed by eye.

## Running from source

```
python -m pip install -r requirements.txt
python main.py
python -m pytest tests
```

## Building the download package

On a Windows PC with Python 3.12 and the requirements installed:

```
python tools/make_portable.py --python-dir <folder that contains python.exe>
```

This writes `dist/MousePadRGB.zip`, and next to it the in-app update (`app-<version>.zip`
and `latest.json`). All three go into the `download` folder. `build_windows.bat` builds the older single-file
`.exe` instead (the form Microsoft Defender blocked).
