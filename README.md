# p3208-linux

Native Linux controller for the **JCID P3208 / AiXun T3208** bench power supply.

Connects over USB via the onboard **FTDI FT232** chip — no Windows, no Wine required.

---

## Features

- **Live measurements** — 30 Hz stream of voltage and current for all four output channels
- **Setpoint readout** — reads the configured DC and BATT voltage setpoints from the device
- **GUI mode** — dark-themed Tkinter window with live channel display
- **CLI mode** — single-line terminal monitor, good for scripting
- **Auto USB claim** — resets the device to reclaim it from the kernel driver or Wine's winedevice

---

## Protocol

Reverse-engineered text protocol over USB serial (115200 8N1, FTDI FT232 at VID:PID `0403:6001`):

| Command | Response |
|---|---|
| `JCXX_open` | Handshake: `q\tJL504\rC8ARkeji` |
| `JC_version` | `JCID_P3208_version2.19` |
| `JC_hardware` | `hardware1.00` |
| `JC_identity` | `JC_User` |
| `JC_Read_Set` | `JC_Set:DC2.600,BATT4.500,DCCV,BATTCV` |
| `JC_cv_upload_open` | Starts 30 Hz measurement stream |
| `JC_cv_upload_close` | `JC_OK` — stops stream |

**Stream format** (one line per frame):
```
{host:{T:4852},out:{{S:0,V:5.064,I:0.000},{S:0,V:5.076,I:0.000},{S:0,V:0.003,I:0.000},{S:0,V:0.018,I:0.000}}
```
- `S` = output state (0=off, 1=on)
- `V` = voltage in volts
- `I` = current in amps
- CH0 + CH1: internal ~5 V bus
- **CH2**: DC output (your setpoint voltage)
- **CH3**: BATT output (battery test channel)

> **Note:** SET commands (changing voltage/current) have not yet been found for the USB path. The USB port appears to be a monitoring-only interface; control still requires the AiXun app (or WiFi). Contributions welcome.

---

## Install

### Debian / Ubuntu (recommended)

Download the latest `.deb` from [Releases](https://github.com/creator72/p3208-linux/releases) and install:

```bash
sudo dpkg -i p3208-linux_1.0.0-1_all.deb
sudo apt-get install -f   # fix any missing dependencies
```

### Manual

```bash
pip install pyusb
sudo python3 p3208.py --cli
```

---

## Usage

```bash
# Terminal monitor (live one-line display):
p3208 --cli

# GUI window:
p3208

# Without installing (run as root, or add udev rule first):
sudo python3 p3208.py --cli
```

### Running without root

The included udev rule (`/lib/udev/rules.d/99-p3208.rules`) grants members of the `plugdev` group access to the FTDI device. After installing the `.deb`, add your user to that group if not already a member:

```bash
sudo usermod -aG plugdev $USER
# Log out and back in for the change to take effect
```

---

## PTY Bridge (for protocol capture)

`pty_bridge.py` creates a virtual serial port that Wine's AiXun app can connect to. It logs all traffic bidirectionally so you can capture the protocol while the official app is running.

```bash
sudo python3 pty_bridge.py
# In another terminal:
ln -sf /dev/pts/X ~/.wine/dosdevices/com9
wine "/path/to/AIXUN.exe"
```

Logs written to `/tmp/aixun_usb_spy.log`.

---

## Requirements

- Python 3.8+
- `python3-usb` (`pip install pyusb`)
- `python3-tk` (for GUI mode — usually pre-installed)
- Linux with libusb

---

## Licence

MIT
