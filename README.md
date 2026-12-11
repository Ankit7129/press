# ADP810 Live Pressure Dashboard

Real-time differential pressure monitoring for the **Aosong ASAIR ADP810-500Pa** digital pressure sensor (I²C address `0x25`), read through an Arduino Uno and visualized in a local web dashboard. **Fully offline — no internet, no installs.**

## Run (one click)

1. Download / clone this repo on any Windows PC.
2. Plug in the Arduino (note its COM port — default is `COM6`).
3. Double-click **`run.bat`**. The dashboard opens in your browser at `http://127.0.0.1:8765`.

That's it. Python is bundled under `runtime\python` (portable Python **3.8** — runs on **Windows 7 SP1 through Windows 11**) and the only dependency (`pyserial`) is vendored inside it — nothing to install, no internet needed.

To use a different COM port, edit this line at the top of `server.py`:

```python
SERIAL_PORT = "COM6"
```

Close the Arduino IDE Serial Monitor first — only one program can hold the COM port.

## Features

- 📈 **Live chart** — auto-sensitive y-axis (detects 0.05 Pa changes) + manual scale selector (±0.5 … ±500 Pa)
- ⚡ **~44 readings/sec** — Arduino streams at 115200 baud, 10 ms interval (near the sensor's limit)
- ✅ **CRC-8 verification** on every packet (poly 0x31, init 0xFF — per datasheet)
- 📁 **Automatic CSV logging** — one file per day in `logs/`, starts with the server
- ⚠️ **Threshold alarm** — configurable, flashes + beeps
- ⌖ **Tare / zero** button, min/max/avg statistics
- 🕐 Time windows: 30 s / 2 min / 10 min

## Files

| File | What it is |
|---|---|
| `run.bat` | One-click launcher (starts server + opens browser) |
| `server.py` | Reads the serial port, streams to the browser via Server-Sent Events, auto-logs CSV |
| `index.html` | Dashboard — single self-contained file, **zero external dependencies** (no CDN, no frameworks, works offline) |
| `arduino/ADP810_reader.ino` | Triggered measurement (`0x372D`), reads 9 bytes, verifies CRC. Baud **115200**, interval ~10 ms |
| `runtime/python/` | Portable Python 3.8 + vendored `pyserial` — Win7 SP1 and newer, install-free |

## Hardware

| ADP810 pin (bottom view) | Arduino Uno |
|---|---|
| SDA | A4 |
| GND | GND |
| VDD | 5V |
| SCL | A5 |

> Datasheet pin table is a **bottom view**: left → right = `SDA · GND · VDD · SCL`.
> Supply must be 5V (4.75–5.25 V). Add 4.7 kΩ pull-ups on SDA/SCL if the sensor has none onboard.

## Protocol (ADP810 datasheet v1.3)

1. Write 16-bit command `0x372D` (triggered measurement)
2. Wait ≥10 ms
3. Read 9 bytes: `[DP msb, DP lsb, CRC] [Temp msb, Temp lsb, CRC] [Scale msb, Scale lsb, CRC]`
4. `pressure_Pa = raw / scale` (scale = 60), `temp_C = raw / 200`
5. CRC-8: poly `0x31`, init `0xFF`, no reflection, xorout `0x00` — check vector `CRC(0xBEEF) = 0x92`

Verified against the Linux kernel driver `drivers/iio/pressure/adp810.c`.

## Roadmap

- [ ] TCA9548A I²C multiplexer — up to 8 ADP810 sensors on one Arduino (fixed address 0x25 means multiple sensors need a mux)
- [ ] LAN binding (0.0.0.0) for phone access
- [ ] InfluxDB + Grafana time-series stack
