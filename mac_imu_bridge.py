#!/usr/bin/env python3
"""
SatView — MacBook (Apple Silicon M2–M5) IMU -> WebSocket bridge
================================================================
MacBook-ийн дотоод акселерометр + гироскоп + тагны өнцгийн мэдрэгчийг
`macimu` сангаар уншаад ws://127.0.0.1:8765 хаягаар вэб хуудас руу дамжуулна.

Суулгах:
    python3 -m venv .venv
    .venv/bin/pip install macimu websockets
Ажиллуулах (IOKit HID-д root эрх хэрэгтэй):
    sudo .venv/bin/python mac_imu_bridge.py

Анхаар: MacBook-д магнитометр (компас) байхгүй. Хэвтээ өнцөг (yaw) нь
гироскопоос интегралчилсан ХАРЬЦАНГУЙ эргэлт тул цаг хугацааны явцад
бага зэрэг шилжинэ (drift). «⚖️ Тэглэх» товч шилжилтийг дахин хэмжинэ.
"""
import asyncio
import json
import math
import sys
import time

try:
    from macimu import IMU
except ImportError:
    sys.exit("macimu олдсонгүй:  .venv/bin/pip install macimu websockets")
try:
    import websockets
except ImportError:
    sys.exit("websockets олдсонгүй:  .venv/bin/pip install websockets")

HOST, PORT = "127.0.0.1", 8765
SEND_HZ = 30            # вэб рүү илгээх давтамж
ACC_LP = 0.08           # акселерометрийн бага давтамжийн шүүлтүүр (0..1)
DEADBAND = 0.15         # град/сек — үүнээс бага эргэлтийг тэг гэж үзнэ (drift багасгах)
BIAS_SECONDS = 2.0      # гироскопын шилжилт хэмжих хугацаа

clients = set()


def make_imu():
    """macimu-гийн хувилбараас хамаарч боломжит параметрүүдээр нээнэ."""
    for kw in (
        dict(accel=True, gyro=True, lid=True, sample_rate=200),
        dict(accel=True, gyro=True, lid=True),
        dict(accel=True, gyro=True),
    ):
        try:
            return IMU(**kw), kw.get("lid", False)
        except TypeError:
            continue
    return IMU(), False


class Fusion:
    def __init__(self):
        self.g = None                 # шүүсэн хүндийн хүчний вектор (g)
        self.yaw = 0.0                # нийлбэр эргэлт (град), 0..360-д боогдохгүй
        self.bias = [0.0, 0.0, 0.0]
        self.calib_until = 0.0
        self.calib_sum = [0.0, 0.0, 0.0]
        self.calib_n = 0
        self.last = time.monotonic()
        self.lid = None

    def start_calibration(self):
        self.calib_until = time.monotonic() + BIAS_SECONDS
        self.calib_sum = [0.0, 0.0, 0.0]
        self.calib_n = 0

    def step(self, imu, lid_on):
        now = time.monotonic()
        dt_total = now - self.last
        self.last = now

        # 1) Акселерометр -> хазайлт (gravity)
        for s in imu.read_accel() or []:
            v = [s.x, s.y, s.z]
            if self.g is None:
                self.g = v
            else:
                self.g = [self.g[i] + ACC_LP * (v[i] - self.g[i]) for i in range(3)]

        # 2) Гироскоп -> босоо тэнхлэгийг тойрсон эргэлт
        gyro = imu.read_gyro() or []
        if gyro and self.g is not None:
            dt = dt_total / len(gyro)
            n = math.sqrt(sum(c * c for c in self.g)) or 1.0
            up = [c / n for c in self.g]
            for s in gyro:
                w = [s.x, s.y, s.z]
                if now < self.calib_until:
                    for i in range(3):
                        self.calib_sum[i] += w[i]
                    self.calib_n += 1
                    continue
                w = [w[i] - self.bias[i] for i in range(3)]
                rate = sum(w[i] * up[i] for i in range(3))   # дэлхийн босоо тэнхлэгийн дагуух эргэлт
                if abs(rate) > DEADBAND:
                    self.yaw += rate * dt
            if now >= self.calib_until and self.calib_n:
                self.bias = [c / self.calib_n for c in self.calib_sum]
                self.calib_n = 0
                return "calibrated"

        # 3) Тагны өнцөг
        if lid_on:
            try:
                v = imu.read_lid()
                if v is not None:
                    self.lid = float(v)
            except Exception:
                pass
        return None


async def broadcast(msg):
    if not clients:
        return
    data = json.dumps(msg)
    dead = []
    for ws in clients:
        try:
            await ws.send(data)
        except Exception:
            dead.append(ws)
    for ws in dead:
        clients.discard(ws)


async def sensor_loop(imu, lid_on, fusion):
    fusion.start_calibration()
    await broadcast({"type": "status", "ok": False, "msg": "Гироскоп тэглэж байна — 2 сек хөдөлгөөнгүй байлгана уу"})
    last_send = 0.0
    while True:
        ev = fusion.step(imu, lid_on)
        if ev == "calibrated":
            print(f"[bridge] gyro bias = {[round(b, 3) for b in fusion.bias]} deg/s")
            await broadcast({"type": "status", "ok": True, "msg": "✓ MacBook мэдрэгч бэлэн"})
        now = time.monotonic()
        if now - last_send >= 1.0 / SEND_HZ and fusion.g is not None:
            last_send = now
            g = fusion.g
            await broadcast({
                "type": "imu",
                "yaw": round(fusion.yaw, 3),
                "ax": round(g[0], 4), "ay": round(g[1], 4), "az": round(g[2], 4),
                "lid": None if fusion.lid is None else round(fusion.lid, 2),
                "calibrating": now < fusion.calib_until,
            })
        await asyncio.sleep(0.005)


async def main():
    try:
        imu, lid_on = make_imu()
        imu.start()
    except PermissionError:
        sys.exit("Root эрх хэрэгтэй:  sudo .venv/bin/python mac_imu_bridge.py")
    except Exception as e:  # SensorNotFound гэх мэт
        sys.exit(f"IMU нээж чадсангүй: {e!r}\nШалгах:  ioreg -l -w0 | grep -A5 AppleSPUHIDDevice")

    fusion = Fusion()

    async def handler(ws, *_):
        clients.add(ws)
        print(f"[bridge] client connected ({len(clients)})")
        await ws.send(json.dumps({"type": "status", "ok": True, "msg": "✓ Холбогдсон"}))
        try:
            async for raw in ws:
                try:
                    cmd = json.loads(raw).get("cmd")
                except Exception:
                    continue
                if cmd == "recal":
                    fusion.start_calibration()
                    await broadcast({"type": "status", "ok": False, "msg": "Гироскоп тэглэж байна — 2 сек хөдөлгөөнгүй"})
        finally:
            clients.discard(ws)
            print(f"[bridge] client left ({len(clients)})")

    print(f"[bridge] ws://{HOST}:{PORT}  (lid sensor: {'on' if lid_on else 'off'})  — Ctrl+C to stop")
    async with websockets.serve(handler, HOST, PORT):
        try:
            await sensor_loop(imu, lid_on, fusion)
        finally:
            try:
                imu.stop()
            except Exception:
                pass


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[bridge] stopped")
