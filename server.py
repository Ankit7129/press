#!/usr/bin/env python3
"""
ADP810 Live Pressure Dashboard - local web server
Reads the Arduino serial port (COM6 @9600) and streams readings to a browser
via Server-Sent Events. No external dependencies except pyserial.

Endpoints:
  /              -> index.html (dashboard UI)
  /api/latest    -> JSON snapshot (status + recent samples)
  /api/stream    -> SSE stream of live samples + status events
  /api/record?on=1|0  -> start/stop CSV recording
  /api/rate?ms=N      -> set Arduino sampling interval 5..2000 ms (default 10)
  /api/csv       -> download the most recent CSV log
"""

import json
import os
import re
import csv
import time
import threading
import queue
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import serial
import serial.serialutil

# ---------------------------------------------------------------- config ----
HTTP_PORT = 8765
SERIAL_PORT = "COM6"
BAUD = 115200
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# ============================================================
# CHOSEN LOCATION for automatic CSV logging (change if you like)
LOG_DIR = os.path.join(BASE_DIR, "logs")
# ============================================================
AUTO_RECORD = True          # start logging to CSV automatically when server starts
INTERVAL_MS = 10            # default sampling interval (Arduino loop delay); changeable from dashboard
MAX_SAMPLES = 3600          # ~30 minutes at 2 samples/sec
MAX_BACKLOG = 300           # samples sent to a newly connected browser

# Pressure: -0.02 Pa (-0.000 inH2O)   Temp: 27.1 C   raw=-1 scale=60   CRC: OK
LINE_RE = re.compile(
    r"Pressure:\s*(-?[\d.]+)\s*Pa\s*\((-?[\d.]+)\s*inH2O\)\s+"
    r"Temp:\s*(-?[\d.]+)\s*C\s+raw=(-?\d+)\s+scale=(\d+)\s+CRC:\s*(OK|FAIL)"
)

# ---------------------------------------------------------------- state -----
state = {
    "connected": False,
    "error": "starting",
    "samples": [],          # dicts: t, pa, inh2o, temp, raw, scale, crc
    "listeners": [],        # queues of connected SSE browsers
    "total": 0,             # total samples seen this session
}
lock = threading.Lock()

recording = {"on": False, "path": None, "fh": None, "writer": None, "count": 0,
             "seq": 0, "t0": 0.0, "last_t": 0.0, "interval": INTERVAL_MS}
rec_lock = threading.Lock()
ser_handle = None               # live serial object, for sending RATE commands
ser_lock = threading.Lock()


def status_dict():
    with lock:
        return {
            "connected": state["connected"],
            "error": state["error"],
            "count": state["total"],
            "recording": recording["on"],
            "recorded": recording["count"],
            "csv_path": recording["path"] or "",
            "interval_ms": recording["interval"],
            "port": SERIAL_PORT,
            "baud": BAUD,
        }


def _ms_stamp(t):
    """Wall-clock timestamp with milliseconds: 2026-12-11 15:45:19.123"""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) + ".%03d" % int((t % 1) * 1000)


def _open_csv():
    """Open (or create) today's auto-log CSV in LOG_DIR; appends if it exists."""
    os.makedirs(LOG_DIR, exist_ok=True)
    path = os.path.join(LOG_DIR, "pressure_%s.csv" % time.strftime("%Y-%m-%d"))
    header = ["seq", "timestamp", "elapsed_s", "dt_ms", "interval_ms",
              "pressure_Pa", "pressure_inH2O", "temp_C",
              "raw", "scale", "crc"]
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as _fh:
            first = _fh.readline().strip()
        if first != ",".join(header):
            # old column format -> archive it, start fresh (never mix formats)
            bak = path[:-4] + "_oldformat.csv"
            if os.path.exists(bak):
                os.remove(bak)
            os.rename(path, bak)
    is_new = not os.path.exists(path)
    fh = open(path, "a", newline="", encoding="utf-8")
    w = csv.writer(fh)
    if is_new:
        w.writerow(header)
        fh.flush()
    recording.update(on=True, path=path, fh=fh, writer=w,
                     seq=0, t0=0.0, last_t=0.0)


def broadcast(event):
    """Push an event dict to every connected browser."""
    with lock:
        listeners = list(state["listeners"])
    for q in listeners:
        try:
            q.put_nowait(event)
        except queue.Full:
            try:
                q.get_nowait()          # drop oldest, keep newest
                q.put_nowait(event)
            except Exception:
                pass


def add_sample(s):
    with lock:
        state["samples"].append(s)
        if len(state["samples"]) > MAX_SAMPLES:
            del state["samples"][: len(state["samples"]) - MAX_SAMPLES]
        state["total"] += 1
    broadcast({"type": "sample", "s": s})
    if recording["on"]:
        try:
            with rec_lock:
                if recording["writer"]:
                    recording["seq"] += 1
                    now = s["t"]
                    if recording["t0"] == 0.0:
                        recording["t0"] = now
                        dt_ms = 0.0
                    else:
                        dt_ms = (now - recording["last_t"]) * 1000.0
                    recording["last_t"] = now
                    recording["writer"].writerow(
                        [recording["seq"], _ms_stamp(now),
                         round(now - recording["t0"], 3), round(dt_ms, 1),
                         recording["interval"],
                         f"{s['pa']:.3f}", f"{s['inh2o']:.4f}", f"{s['temp']:.2f}",
                         s["raw"], s["scale"], s["crc"]]
                    )
                    recording["fh"].flush()
                    recording["count"] += 1
        except Exception as e:
            try:
                with open(os.path.join(BASE_DIR, "csv_error.log"), "a") as _lg:
                    _lg.write("%s ERROR: %r\n" % (time.strftime("%H:%M:%S"), e))
            except Exception:
                pass


def set_status(connected, error):
    with lock:
        changed = (state["connected"] != connected) or (state["error"] != error)
        state["connected"] = connected
        state["error"] = error
    if changed:
        broadcast({"type": "status", "status": status_dict()})


# ----------------------------------------------------------- serial loop ----
def serial_loop():
    while True:
        try:
            ser = serial.Serial(SERIAL_PORT, BAUD, timeout=1)
        except Exception as e:
            set_status(False, "COM6 unavailable (%s) - close Arduino IDE Serial Monitor" % SERIAL_PORT)
            time.sleep(3)
            continue

        try:
            time.sleep(1.6)                 # wait out the DTR-induced reset
            ser.reset_input_buffer()
            with ser_lock:
                global ser_handle
                ser_handle = ser
            set_status(True, "")
            while True:
                raw = ser.readline()
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="replace").strip()
                m = LINE_RE.search(line)
                if not m:
                    continue
                s = {
                    "t": time.time(),
                    "pa": float(m.group(1)),
                    "inh2o": float(m.group(2)),
                    "temp": float(m.group(3)),
                    "raw": int(m.group(4)),
                    "scale": int(m.group(5)),
                    "crc": m.group(6),
                }
                add_sample(s)
        except Exception as e:
            set_status(False, "serial error: %s" % e)
            with ser_lock:
                ser_handle = None
            try:
                ser.close()
            except Exception:
                pass
            time.sleep(3)


def set_rate(ms):
    """Send RATE:<ms> command to the Arduino; returns (ok, message)."""
    try:
        ms = int(ms)
    except (TypeError, ValueError):
        return False, "interval must be a number (ms)"
    if not 5 <= ms <= 2000:
        return False, "interval must be 5..2000 ms"
    with ser_lock:
        ser = ser_handle
        if ser is None:
            return False, "serial port not open"
        try:
            ser.write(("RATE:%d\n" % ms).encode("ascii"))
        except Exception as e:
            return False, "write failed: %s" % e
    with rec_lock:
        recording["interval"] = ms
    broadcast({"type": "status", "status": status_dict()})
    return True, "interval set to %d ms" % ms


# ------------------------------------------------------------- HTTP --------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass                            # quiet

    # -- helpers ----------------------------------------------------------
    def _send(self, code, ctype, body):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, "application/json; charset=utf-8", json.dumps(obj))

    # -- routes -----------------------------------------------------------
    def do_GET(self):
        url = urlparse(self.path)
        path = url.path
        qs = parse_qs(url.query)

        if path == "/":
            f = os.path.join(BASE_DIR, "index.html")
            if os.path.exists(f):
                with open(f, "rb") as fh:
                    self._send(200, "text/html; charset=utf-8", fh.read())
            else:
                self._send(500, "text/plain", "index.html missing")
        elif path == "/api/latest":
            with lock:
                backlog = state["samples"][-MAX_BACKLOG:]
            self._json({"type": "init", "samples": backlog, "status": status_dict()})
        elif path == "/api/stream":
            self._stream()
        elif path == "/api/record":
            on = qs.get("on", ["0"])[0] == "1"
            self._record(on)
        elif path == "/api/rate":
            ok, msg = set_rate(qs.get("ms", [""])[0])
            st = status_dict()
            st["message"] = msg
            self._json(st, 200 if ok else 400)
        elif path == "/api/csv":
            self._csv()
        else:
            self._send(404, "text/plain", "not found")

    # -- SSE --------------------------------------------------------------
    def _stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        q = queue.Queue(maxsize=1000)
        with lock:
            state["listeners"].append(q)
            backlog = state["samples"][-MAX_BACKLOG:]
        try:
            self._emit({"type": "init", "samples": backlog, "status": status_dict()})
            while True:
                try:
                    ev = q.get(timeout=10)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                self._emit(ev)
        except Exception:
            pass
        finally:
            with lock:
                if q in state["listeners"]:
                    state["listeners"].remove(q)

    def _emit(self, obj):
        self.wfile.write(("data: %s\n\n" % json.dumps(obj)).encode("utf-8"))
        self.wfile.flush()

    # -- recording --------------------------------------------------------
    def _record(self, on):
        if on and not recording["on"]:
            _open_csv()
        elif not on and recording["on"]:
            try:
                recording["fh"].close()
            except Exception:
                pass
            recording.update(on=False, fh=None, writer=None)
        broadcast({"type": "status", "status": status_dict()})
        self._json(status_dict())

    # -- csv download -----------------------------------------------------
    def _csv(self):
        path = recording["path"]
        if path and os.path.exists(path):
            with open(path, "rb") as fh:
                body = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Disposition",
                             'attachment; filename="%s"' % os.path.basename(path))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self._send(404, "text/plain", "no recording yet")


def main():
    if AUTO_RECORD:
        _open_csv()                       # start auto CSV logging immediately
    threading.Thread(target=serial_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), Handler)
    print("ADP810 dashboard: http://127.0.0.1:%d  (serial %s @%d)" %
          (HTTP_PORT, SERIAL_PORT, BAUD))
    srv.serve_forever()


if __name__ == "__main__":
    main()
