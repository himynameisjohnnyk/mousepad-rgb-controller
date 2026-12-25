# Mouse Pad RGB Controller

A Windows desktop program that controls the lighting of an RGB mouse pad from the computer,
for pads that come with no software of their own.

It only uses open, documented lighting protocols and never sends guessed commands to a device:

- **HID LampArray** over USB or Bluetooth (the standard lighting interface in the USB HID specification)
- **WLED** controllers on the home network (Wi-Fi)
- **An add-on controller board** (Raspberry Pi Pico with the firmware in `firmware/`) for pads
  that only take power from USB and have no controller a computer can reach

## Using it

**[Download MousePadRGB.exe](https://github.com/himynameisjohnnyk/mousepad-rgb-controller/raw/main/download/MousePadRGB.exe)**
(Windows 10/11, one file, nothing to install).

Double-click it and press **Find my mouse pad**. The program tells you whether your pad can
be reached by the computer, and what to do if it cannot. If Windows shows a blue
"Windows protected your PC" box, click **More info**, then **Run anyway**: the file is new
and unsigned.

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

## Building the .exe (on Windows)

```
build_windows.bat
```
