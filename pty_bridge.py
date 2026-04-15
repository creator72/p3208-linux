#!/usr/bin/env python3
"""
PTY bridge: Creates a virtual serial port that Wine's AiXun app can connect to.
Logs all traffic and forwards to the real P3208 USB device.

Usage:
  sudo python3 pty_bridge.py

Then in another terminal:
  ln -sf /dev/pts/X ~/.wine/dosdevices/com9
  wine "/home/greig/.wine/dosdevices/c:/Program Files (x86)/AIXUN/AIXUN.exe"

With device WiFi OFF so the app falls back to USB/COM9.
"""
import os, pty, select, usb.core, usb.util, time, threading, datetime

EP_OUT, EP_IN = 0x02, 0x81
LOG_FILE = '/tmp/aixun_usb_spy.log'

def log(direction, data):
    ts = datetime.datetime.now().strftime('%H:%M:%S.%f')[:-3]
    hex_str = data.hex()
    try:
        text = data.decode('utf-8', errors='replace').strip()
    except:
        text = ''
    line = f'[{ts}] {direction:4s} {len(data):3d}b  hex={hex_str}  text={text!r}'
    print(line)
    with open(LOG_FILE, 'a') as f:
        f.write(line + '\n')

def ftdi_init(dev):
    dev.ctrl_transfer(0x40, 0x00, 0x0000, 0, None)  # reset
    divisor = int(48000000 / (115200 * 16))
    dev.ctrl_transfer(0x40, 0x03, divisor & 0xFFFF, (divisor >> 16) & 0xFFFF, None)
    dev.ctrl_transfer(0x40, 0x04, 0x0008, 0, None)  # 8N1
    dev.ctrl_transfer(0x40, 0x02, 0x0000, 0, None)  # no flow control
    dev.ctrl_transfer(0x40, 0x01, 0x0101, 0, None)  # DTR HIGH
    dev.ctrl_transfer(0x40, 0x01, 0x0202, 0, None)  # RTS HIGH
    dev.ctrl_transfer(0x40, 0x09, 1, 0, None)       # latency 1ms
    time.sleep(0.2)
    # flush
    for _ in range(5):
        try: dev.read(EP_IN, 512, timeout=50)
        except: pass

def main():
    # Open USB device
    dev = usb.core.find(idVendor=0x0403, idProduct=0x6001)
    if dev is None:
        print("P3208 not found! Make sure it's connected.")
        return

    # Detach any kernel driver (ftdi_sio auto-loads)
    for i in range(3):  # try interface 0, 1, 2
        try:
            if dev.is_kernel_driver_active(i):
                print(f"Detaching kernel driver from interface {i}")
                dev.detach_kernel_driver(i)
        except Exception:
            pass
    try:
        dev.set_configuration()
    except Exception as e:
        print(f"set_configuration: {e} (may already be set, continuing)")
    ftdi_init(dev)
    print(f"USB device opened: JCID_P3208")

    # Create PTY pair - set to raw mode to prevent mangling of binary bytes
    master_fd, slave_fd = pty.openpty()
    import termios, tty
    tty.setraw(master_fd)
    tty.setraw(slave_fd)
    slave_name = os.ttyname(slave_fd)
    os.chmod(slave_name, 0o666)  # allow non-root access
    print(f"\nVirtual serial port: {slave_name}")
    print(f"Run this in another terminal:")
    print(f"  ln -sf {slave_name} ~/.wine/dosdevices/com9")
    print(f"  wine \"/home/greig/.wine/dosdevices/c:/Program Files (x86)/AIXUN/AIXUN.exe\"")
    print(f"\nAll traffic logged to: {LOG_FILE}")
    print(f"Bridging... (Ctrl+C to stop)\n")

    open(LOG_FILE, 'w').close()  # clear log

    # Thread to read from USB and write to PTY
    def usb_to_pty():
        while True:
            try:
                chunk = bytes(dev.read(EP_IN, 512, timeout=100))
                if len(chunk) > 2:
                    payload = chunk[2:]  # strip FTDI status bytes
                    log('USB>', payload)
                    os.write(master_fd, payload)
            except usb.core.USBTimeoutError:
                pass
            except Exception as e:
                print(f"USB read error: {e}")
                break

    t = threading.Thread(target=usb_to_pty, daemon=True)
    t.start()

    # Main loop: read from PTY and write to USB
    try:
        while True:
            r, _, _ = select.select([master_fd], [], [], 0.1)
            if r:
                data = os.read(master_fd, 4096)
                if data:
                    log('APP>', data)
                    dev.write(EP_OUT, data)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        usb.util.dispose_resources(dev)
        os.close(master_fd)
        os.close(slave_fd)

if __name__ == '__main__':
    main()
