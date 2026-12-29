"""Reaches the phone app over its USB cable, through usbmuxd (the service Linux uses to talk to iPhones).

The app listens on a port that only exists inside the phone. usbmuxd can open a connection to it, so no Wi-Fi,
hotspot or phone plan is involved. A small local bridge lets aiohttp treat it like any other address."""
import asyncio, contextlib, plistlib, struct

MUXD = "/var/run/usbmuxd"
PORT = 8766


class NoPhone(Exception):
    """str() says why, in words for the dashboard."""


async def _ask(msg):
    try:
        r, w = await asyncio.open_unix_connection(MUXD)
    except OSError:
        raise NoPhone("usbmuxd isn't running (sudo apt install usbmuxd)") from None
    try:
        body = plistlib.dumps({"ClientVersionString": "robot", "ProgName": "robot", **msg})
        w.write(struct.pack("<IIII", 16 + len(body), 1, 8, 1) + body)
        size = struct.unpack("<I", (await asyncio.wait_for(r.readexactly(16), 5))[:4])[0]
        return plistlib.loads(await asyncio.wait_for(r.readexactly(size - 16), 5)), r, w
    except BaseException:
        w.close()
        raise


async def _open():
    """A raw connection to the app on the plugged-in phone."""
    found, _, w = await _ask({"MessageType": "ListDevices"})
    w.close()
    ids = [d["DeviceID"] for d in found.get("DeviceList", []) if d.get("Properties", {}).get("ConnectionType") == "USB"]
    if not ids:
        raise NoPhone("")
    swapped = struct.unpack("<H", struct.pack(">H", PORT))[0]
    reply, r, w = await _ask({"MessageType": "Connect", "DeviceID": ids[0], "PortNumber": swapped})
    if reply.get("Number") != 0:
        w.close()
        raise NoPhone("plugged in, but the app isn't open")
    return r, w


async def _pipe(r, w):
    with contextlib.suppress(OSError):
        while data := await r.read(65536):
            w.write(data)
            await w.drain()
    w.close()


@contextlib.asynccontextmanager
async def bridge():
    """Yields a local port that leads to the app on the phone. Raises NoPhone when there isn't one."""
    pr, pw = await _open()
    used = False

    async def link(r, w):
        nonlocal used
        if used:                         # one connection per bridge
            return w.close()
        used = True
        await asyncio.gather(_pipe(r, pw), _pipe(pr, w))

    server = await asyncio.start_server(link, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        pw.close()
