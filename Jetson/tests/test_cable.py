"""The cable link, against a stand-in usbmuxd and a stand-in phone app."""
import asyncio, plistlib, struct, sys, time
from pathlib import Path
import aiohttp
from aiohttp import web
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import cable, config


def test_cable_connects_takes_over_and_recovers(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(cable, "MUXD", str(tmp_path / "muxd"))
    from app.server import Robot, make_app
    got, phone_ws, plugged, app_port = [], [], [True], [0]

    async def phone(req):                       # the app, listening inside the phone
        ws = web.WebSocketResponse(); await ws.prepare(req); phone_ws.append(ws)
        await ws.send_json({"type": "people", "fov": 40, "people": [{"id": 5, "cx": .5, "cy": .5, "w": .2, "h": .5}]})
        async for m in ws: got.append(m.json())
        return ws

    async def muxd(r, w):
        size = struct.unpack("<I", (await r.readexactly(16))[:4])[0]
        m = plistlib.loads(await r.readexactly(size - 16))
        def say(d): b = plistlib.dumps(d); w.write(struct.pack("<IIII", 16 + len(b), 1, 8, 1) + b)
        if m["MessageType"] == "ListDevices":
            return say({"DeviceList": [{"DeviceID": 3, "Properties": {"ConnectionType": "USB"}}] if plugged[0] else []})
        assert m["DeviceID"] == 3 and struct.pack("<H", m["PortNumber"]) == struct.pack(">H", 8766)
        if not app_port[0]:
            return say({"Number": 3})
        say({"Number": 0}); pr, pw = await asyncio.open_connection("127.0.0.1", app_port[0])
        await asyncio.gather(cable._pipe(r, pw), cable._pipe(pr, w))

    async def until(f, t=6):
        end = time.monotonic() + t
        while time.monotonic() < end:
            if f(): return True
            await asyncio.sleep(0.02)

    async def go():
        bot = Robot({**config.DEFAULTS, "token": "t", "serial_port": "/dev/none", "vlm_url": "http://127.0.0.1:9"})
        run = web.AppRunner(make_app(bot)); await run.setup(); site = web.TCPSite(run, "127.0.0.1", 0); await site.start()
        assert await until(lambda: "usbmuxd isn't running" in bot.cable_note)
        mux = await asyncio.start_unix_server(muxd, cable.MUXD)
        assert await until(lambda: "app isn't open" in bot.cable_note)
        async with aiohttp.ClientSession() as http:          # already on Wi-Fi
            wifi = await http.ws_connect("http://127.0.0.1:%d/phone" % site._server.sockets[0].getsockname()[1])
            await wifi.send_json({"token": "t"}); assert await until(lambda: bot.phone) and not bot.by_cable
            async def read():
                while (await wifi.receive()).type == aiohttp.WSMsgType.TEXT: pass
            reading = asyncio.create_task(read())
            a = web.Application(); a.router.add_get("/", phone); prun = web.AppRunner(a); await prun.setup()
            psite = web.TCPSite(prun, "127.0.0.1", 0); await psite.start(); app_port[0] = psite._server.sockets[0].getsockname()[1]
            assert await until(lambda: bot.by_cable and bot.brain.visible()) and got[0]["type"] == "welcome"
            await asyncio.wait_for(reading, 5)
            assert wifi.close_code == 4002
        bot.motion.set("track", 5); plugged[0] = False; await phone_ws[-1].close()      # cable pulled: stop
        assert await until(lambda: bot.phone is None) and bot.motion.mode == "idle"
        plugged[0] = True; assert await until(lambda: bot.phone and bot.by_cable)        # and back in
        await phone_ws[-1].close(); mux.close(); await prun.cleanup(); await run.cleanup()
    asyncio.run(go())
