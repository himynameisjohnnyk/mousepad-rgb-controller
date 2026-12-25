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

To remove the program, delete the folder.

### Why a zip and not a single .exe

An earlier single-file `.exe` was blocked by Microsoft Defender, which often flags new,
unsigned, self-extracting programs. This package has no program file of its own: it starts
the app's plain `.py` source with the official Python runtime (signed by the Python Software
Foundation) and the Qt libraries (signed by The Qt Company).

## Status

The program passes its automated tests and starts under a Windows emulator. It has **not**
yet been confirmed on a real Windows PC with real lighting hardware. Inside the app, the
Diagnostics page keeps "the device accepted the command" separate from "the lights really
changed", and only marks the second after you confirm it by eye.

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

This writes `dist/MousePadRGB.zip`. `build_windows.bat` builds the older single-file
`.exe` instead (the form Microsoft Defender blocked).
