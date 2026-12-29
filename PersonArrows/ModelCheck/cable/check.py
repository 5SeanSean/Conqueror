# Runs in the GitHub build: the app's real cable server must talk to the Jetson's websocket library.
import asyncio, subprocess, sys
import aiohttp


async def main():
    app = subprocess.Popen([sys.argv[1]])
    try:
        async with aiohttp.ClientSession() as http:
            for _ in range(50):
                try:
                    ws = await http.ws_connect("ws://127.0.0.1:8766/", heartbeat=1)
                    break
                except aiohttp.ClientError:
                    await asyncio.sleep(0.2)
            await ws.send_json({"type": "welcome"})
            text = await asyncio.wait_for(ws.receive(), 5)
            data = await asyncio.wait_for(ws.receive(), 5)
            assert text.data == 'got {"type": "welcome"}', text
            assert data.type == aiohttp.WSMsgType.BINARY and len(data.data) == 200_000, data.type
            await asyncio.sleep(3)                      # keep-alive pings get answered
            assert not ws.closed
            await ws.close()
            again = await http.ws_connect("ws://127.0.0.1:8766/")
            await again.close()
        print("CABLE LINK OK")
    finally:
        app.kill()

asyncio.run(main())
