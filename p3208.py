#!/usr/bin/env python3
"""
JCID P3208 / AiXun T3208 Power Supply — Native Linux Controller
USB connection via FTDI FT232 (VID:PID 0403:6001)

Discovered text protocol (USB UART at 115200 8N1):
  Query commands (device responds):
    JCXX_open          → handshake 'q\tJL504\rC8ARkeji'
    JC_version         → 'JCID_P3208_version2.19'
    JC_hardware        → 'hardware1.00'
    JC_identity        → 'JC_User'
    JC_Read_Set        → 'JC_Set:DC2.600,BATT4.500,DCCV,BATTCV\r\n'
    JC_cv_upload_open  → starts 30 Hz stream (see format below)
    JC_cv_upload_close → 'JC_OK', stops stream

  Stream format per line:
    {host:{T:NNNN},out:{{S:0,V:5.064,I:0.000},{S:0,V:5.076,I:0.000},{S:0,V:0.003,I:0.000},{S:0,V:0.018,I:0.000}}
    4 channels: CH0+CH1 = internal ~5V bus, CH2 = DC output, CH3 = BATT output

  SET commands: not yet implemented — USB port appears monitoring-only,
  or requires authentication sequence not yet discovered.

Usage:
  sudo python3 p3208.py          # GUI mode
  sudo python3 p3208.py --cli    # terminal monitor
"""

import re
import sys
import time
import threading
import tkinter as tk
from tkinter import ttk, messagebox

try:
    import usb.core
    import usb.util
except ImportError:
    print("Install: pip install pyusb")
    sys.exit(1)

# ── FTDI USB constants ──────────────────────────────────────────────────────
FTDI_VID = 0x0403
FTDI_PID = 0x6001
EP_OUT   = 0x02
EP_IN    = 0x81

# ── Protocol regexes ────────────────────────────────────────────────────────
STREAM_RE = re.compile(r'\{host:\{T:(\d+)\},out:\{(.*?)\}', re.DOTALL)
CHAN_RE   = re.compile(r'\{S:(\d+),V:([\d.]+),I:([\d.]+)')
SETPT_RE  = re.compile(r'JC_Set:DC([\d.]+),BATT([\d.]+),(\w+),(\w+)')


# ── FTDI low-level ──────────────────────────────────────────────────────────

def ftdi_open():
    """Find, detach kernel driver, claim and initialise the FTDI device."""
    dev = usb.core.find(idVendor=FTDI_VID, idProduct=FTDI_PID)
    if dev is None:
        return None

    # Reset the device to force any other process (e.g. Wine winedevice)
    # to release their handles, then re-find the device.
    try:
        dev.reset()
        time.sleep(0.5)
    except Exception:
        pass
    dev = usb.core.find(idVendor=FTDI_VID, idProduct=FTDI_PID)
    if dev is None:
        return None

    for i in range(3):
        try:
            if dev.is_kernel_driver_active(i):
                dev.detach_kernel_driver(i)
        except Exception:
            pass
    try:
        dev.set_configuration()
    except Exception:
        pass

    # 115200 8N1, 1 ms latency
    dev.ctrl_transfer(0x40, 0x00, 0x0000, 0, None)  # reset
    div = int(48_000_000 / (115200 * 16))
    dev.ctrl_transfer(0x40, 0x03, div & 0xFFFF, (div >> 16) & 0xFFFF, None)
    dev.ctrl_transfer(0x40, 0x04, 0x0008, 0, None)  # 8N1
    dev.ctrl_transfer(0x40, 0x02, 0x0000, 0, None)  # no flow ctrl
    dev.ctrl_transfer(0x40, 0x01, 0x0101, 0, None)  # DTR high
    dev.ctrl_transfer(0x40, 0x01, 0x0202, 0, None)  # RTS high
    dev.ctrl_transfer(0x40, 0x09, 1,      0, None)   # 1 ms latency
    time.sleep(0.2)
    for _ in range(5):
        try: dev.read(EP_IN, 512, timeout=50)
        except Exception: pass
    return dev


def ftdi_write(dev, data: bytes):
    dev.write(EP_OUT, data)


def ftdi_read(dev, size=512, timeout_ms=100) -> bytes:
    try:
        chunk = bytes(dev.read(EP_IN, size, timeout=timeout_ms))
        if len(chunk) > 2:
            return chunk[2:]    # strip 2-byte FTDI status header
    except usb.core.USBTimeoutError:
        pass
    except Exception:
        pass
    return b''


def send_cmd(dev, cmd: bytes, wait=0.8) -> bytes:
    ftdi_write(dev, cmd)
    time.sleep(wait)
    resp = b''
    deadline = time.time() + 0.5
    while time.time() < deadline:
        c = ftdi_read(dev, timeout_ms=80)
        if c:
            resp += c
        else:
            break
    return resp


# ── Protocol parsing ────────────────────────────────────────────────────────

def parse_frame(line: str):
    """Parse one streaming line. Returns list of {S,V,I} dicts or None."""
    m = STREAM_RE.search(line)
    if not m:
        return None
    return [
        {'S': int(c.group(1)), 'V': float(c.group(2)), 'I': float(c.group(3))}
        for c in CHAN_RE.finditer(m.group(2))
    ]


def parse_setpoints(resp: bytes):
    """Parse JC_Read_Set response → (dc_v, batt_v, dc_mode, batt_mode) or None."""
    m = SETPT_RE.search(resp.decode('utf-8', errors='replace'))
    if m:
        return float(m.group(1)), float(m.group(2)), m.group(3), m.group(4)
    return None


# ── GUI ──────────────────────────────────────────────────────────────────────

BG, BG2, BG3 = '#0f0f1a', '#1a1a2e', '#0f3460'
FG, ACC = '#e0e0e0', '#4fc3f7'
GRN, RED, ORG, GRY = '#66bb6a', '#ef5350', '#ff8a65', '#666680'


class P3208App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title('P3208 Power Supply Monitor')
        self.resizable(False, False)
        self.configure(bg=BG)

        self._dev     = None
        self._running = False
        self._thread  = None

        self._build_ui()
        self.protocol('WM_DELETE_WINDOW', self._on_close)

    # ── UI ───────────────────────────────────────────────────────────────────

    def _build_ui(self):
        # Top bar
        top = tk.Frame(self, bg=BG2, padx=12, pady=8)
        top.grid(row=0, column=0, sticky='ew')

        tk.Label(top, text='JCID P3208', font=('Helvetica', 13, 'bold'),
                 bg=BG2, fg=ACC).pack(side='left')

        self._status = tk.Label(top, text='● Disconnected',
                                font=('Helvetica', 10), bg=BG2, fg=RED)
        self._status.pack(side='left', padx=16)

        self._info_lbl = tk.Label(top, text='', font=('Courier', 9), bg=BG2, fg=GRY)
        self._info_lbl.pack(side='left')

        self._conn_btn = tk.Button(top, text='Connect', bg=BG3, fg=FG,
                                   relief='flat', padx=14, pady=4,
                                   command=self._toggle_connect)
        self._conn_btn.pack(side='right')

        # Main
        main = tk.Frame(self, bg=BG, padx=12, pady=10)
        main.grid(row=1, column=0, sticky='ew')

        # Setpoints
        sf = tk.LabelFrame(main, text='  Setpoints  ', bg=BG2, fg=ACC, padx=10, pady=8)
        sf.pack(fill='x', pady=(0, 10))

        tk.Label(sf, text='DC set:', bg=BG2, fg=GRY, font=('Courier', 10)).grid(row=0, column=0, sticky='e')
        self._dc_sp_lbl = tk.Label(sf, text='-- V', bg=BG2, fg=FG, font=('Courier', 14, 'bold'))
        self._dc_sp_lbl.grid(row=0, column=1, sticky='w', padx=8)

        tk.Label(sf, text='BATT set:', bg=BG2, fg=GRY, font=('Courier', 10)).grid(row=0, column=2, sticky='e', padx=(20, 0))
        self._bat_sp_lbl = tk.Label(sf, text='-- V', bg=BG2, fg=FG, font=('Courier', 14, 'bold'))
        self._bat_sp_lbl.grid(row=0, column=3, sticky='w', padx=8)

        tk.Button(sf, text='Refresh', bg=BG3, fg=FG, relief='flat', padx=8, pady=2,
                  command=self._refresh_setpoints).grid(row=0, column=4, padx=20)

        # Channels
        cf = tk.LabelFrame(main, text='  Live Measurements  ', bg=BG2, fg=ACC, padx=12, pady=10)
        cf.pack(fill='x', pady=(0, 10))

        labels = ['CH0 (internal)', 'CH1 (internal)', 'CH2 — DC out', 'CH3 — BATT out']
        colours = [GRY, GRY, GRN, ACC]
        self._ch_v, self._ch_i, self._ch_s = [], [], []

        for i, (label, col) in enumerate(zip(labels, colours)):
            pad = (0 if i == 0 else 20, 0)
            tk.Label(cf, text=label, bg=BG2, fg=GRY, font=('Courier', 9)).grid(
                row=0, column=i, padx=pad)

            sv = tk.StringVar(value='-.---V')
            si = tk.StringVar(value='-.---A')
            ss = tk.StringVar(value='---')

            tk.Label(cf, textvariable=sv, font=('Courier', 20, 'bold'), bg=BG2, fg=col
                     ).grid(row=1, column=i, padx=pad)
            tk.Label(cf, textvariable=si, font=('Courier', 15), bg=BG2, fg=ORG
                     ).grid(row=2, column=i, padx=pad)
            tk.Label(cf, textvariable=ss, font=('Courier', 11, 'bold'), bg=BG2, fg=GRY
                     ).grid(row=3, column=i, padx=pad)

            self._ch_v.append(sv)
            self._ch_i.append(si)
            self._ch_s.append(ss)

        # Power row
        pr = tk.Frame(main, bg=BG)
        pr.pack(fill='x', pady=(0, 6))
        tk.Label(pr, text='DC power:', bg=BG, fg=GRY, font=('Courier', 10)).pack(side='left')
        self._dc_pwr = tk.Label(pr, text='--.--- W', font=('Courier', 14, 'bold'), bg=BG, fg=FG)
        self._dc_pwr.pack(side='left', padx=8)
        tk.Label(pr, text='   BATT power:', bg=BG, fg=GRY, font=('Courier', 10)).pack(side='left')
        self._bat_pwr = tk.Label(pr, text='--.--- W', font=('Courier', 14, 'bold'), bg=BG, fg=FG)
        self._bat_pwr.pack(side='left', padx=8)

        tk.Label(main,
                 text='ℹ  SET commands not yet implemented — USB appears monitoring-only',
                 font=('Helvetica', 9), bg=BG, fg=GRY).pack(pady=(8, 0))

    # ── Connection ───────────────────────────────────────────────────────────

    def _toggle_connect(self):
        if self._running:
            self._disconnect()
        else:
            self._connect()

    def _connect(self):
        dev = ftdi_open()
        if dev is None:
            messagebox.showerror('Not found', 'JCID P3208 USB device not found.')
            return

        self._dev = dev

        try:
            ver = send_cmd(dev, b'JC_version',  wait=0.5).decode(errors='replace').strip()
            hw  = send_cmd(dev, b'JC_hardware', wait=0.5).decode(errors='replace').strip()
            self._info_lbl.configure(text=f'{ver}  /  {hw}')
        except Exception:
            pass

        self._refresh_setpoints()

        try:
            ftdi_write(dev, b'JC_cv_upload_open')
        except Exception as e:
            messagebox.showerror('Stream error', str(e))
            return

        self._running = True
        self._conn_btn.configure(text='Disconnect')
        self._status.configure(text='● Connected', fg=GRN)

        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._thread.start()

    def _disconnect(self):
        self._running = False
        if self._dev:
            try:
                ftdi_write(self._dev, b'JC_cv_upload_close')
                time.sleep(0.2)
            except Exception:
                pass
            try:
                usb.util.dispose_resources(self._dev)
            except Exception:
                pass
            self._dev = None
        self._conn_btn.configure(text='Connect')
        self._status.configure(text='● Disconnected', fg=RED)
        self._info_lbl.configure(text='')
        for i in range(4):
            self._ch_v[i].set('-.---V')
            self._ch_i[i].set('-.---A')
            self._ch_s[i].set('---')
        self._dc_pwr.configure(text='--.--- W')
        self._bat_pwr.configure(text='--.--- W')

    def _refresh_setpoints(self):
        if not self._dev:
            return
        try:
            resp = send_cmd(self._dev, b'JC_Read_Set', wait=0.6)
            result = parse_setpoints(resp)
            if result:
                dc_v, bat_v, dc_mode, bat_mode = result
                self._dc_sp_lbl.configure(text=f'{dc_v:.3f} V  [{dc_mode}]')
                self._bat_sp_lbl.configure(text=f'{bat_v:.3f} V  [{bat_mode}]')
        except Exception:
            pass

    # ── Stream ───────────────────────────────────────────────────────────────

    def _read_loop(self):
        buf = ''
        while self._running:
            raw = ftdi_read(self._dev, timeout_ms=100)
            if raw:
                buf += raw.decode('utf-8', errors='replace')
                while '\n' in buf:
                    line, buf = buf.split('\n', 1)
                    channels = parse_frame(line)
                    if channels:
                        self.after(0, self._update_display, channels)
        self.after(0, self._on_stream_end)

    def _on_stream_end(self):
        if self._running:
            self._disconnect()

    def _update_display(self, channels):
        for i, ch in enumerate(channels[:4]):
            self._ch_v[i].set(f'{ch["V"]:.3f}V')
            self._ch_i[i].set(f'{ch["I"]:.3f}A')
            self._ch_s[i].set('ON ' if ch['S'] else 'OFF')
        if len(channels) >= 3:
            c = channels[2]
            self._dc_pwr.configure(text=f'{c["V"]*c["I"]:.3f} W')
        if len(channels) >= 4:
            c = channels[3]
            self._bat_pwr.configure(text=f'{c["V"]*c["I"]:.3f} W')

    def _on_close(self):
        self._disconnect()
        self.destroy()


# ── CLI mode ─────────────────────────────────────────────────────────────────

def cli_monitor():
    print('Looking for JCID P3208...')
    dev = ftdi_open()
    if dev is None:
        print('Device not found. Try: sudo python3 p3208.py --cli')
        sys.exit(1)

    ver = send_cmd(dev, b'JC_version',  wait=0.5).decode(errors='replace').strip()
    hw  = send_cmd(dev, b'JC_hardware', wait=0.5).decode(errors='replace').strip()
    sp  = send_cmd(dev, b'JC_Read_Set', wait=0.6).decode(errors='replace').strip()
    print(f'  {ver}  /  {hw}')
    print(f'  {sp}')
    print()
    print('Live stream (Ctrl+C to stop):\n')

    ftdi_write(dev, b'JC_cv_upload_open')
    buf = ''
    try:
        while True:
            raw = ftdi_read(dev, timeout_ms=100)
            if raw:
                buf += raw.decode('utf-8', errors='replace')
                while '\n' in buf:
                    line, buf = buf.split('\n', 1)
                    chs = parse_frame(line)
                    if chs and len(chs) >= 4:
                        dc, bt = chs[2], chs[3]
                        print(
                            f'\r  DC:   {dc["V"]:6.3f}V  {dc["I"]:6.3f}A  '
                            f'{"[ON ]" if dc["S"] else "[OFF]"}   '
                            f'BATT: {bt["V"]:6.3f}V  {bt["I"]:6.3f}A  '
                            f'{"[ON ]" if bt["S"] else "[OFF]"}',
                            end='', flush=True
                        )
    except KeyboardInterrupt:
        print()
        ftdi_write(dev, b'JC_cv_upload_close')
    finally:
        usb.util.dispose_resources(dev)
        print('Stopped.')


if __name__ == '__main__':
    if '--cli' in sys.argv or '--monitor' in sys.argv:
        cli_monitor()
    else:
        app = P3208App()
        app.mainloop()
