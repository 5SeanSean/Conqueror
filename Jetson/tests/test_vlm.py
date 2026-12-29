"""The vision model link, against a stand-in Ollama."""
import asyncio, json, sys
from pathlib import Path
import aiohttp, numpy as np
from aiohttp import web
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import config
from app.vlm import VLM


def test_downloads_missing_model_and_reports_empty_answers():
    have, seen, bodies = [], [], []
    people = [{"id": i, "cx": x, "cy": .5, "w": .2, "h": .5} for i, x in ((4, .3), (7, .7))]
    reply = {"content": "", "thinking": "Okay, the user..."}

    async def generate(r):
        m = (await r.json())["model"]
        return web.json_response({}) if m in have else web.json_response({"error": "not found"}, status=404)

    async def pull(r):
        seen.append(v.status); have.append((await r.json())["model"]); return web.json_response({"status": "success"})

    async def chat(r):
        bodies.append(await r.json())
        return web.json_response({"message": dict(reply), "done_reason": "length"})

    async def go():
        app = web.Application()
        app.router.add_post("/api/generate", generate); app.router.add_post("/api/pull", pull); app.router.add_post("/api/chat", chat)
        run = web.AppRunner(app); await run.setup(); site = web.TCPSite(run, "127.0.0.1", 0); await site.start()
        v.cfg["vlm_url"] = "http://127.0.0.1:%d" % site._server.sockets[0].getsockname()[1]
        img = np.zeros((64, 64, 3), np.uint8)
        async with aiohttp.ClientSession() as http:
            assert await v.warm_up(http) and v.status == "ready" and "downloading" in seen[0]
            assert "empty" in await v.describe(http, img)
            assert "empty" in (await v.decide(http, "now can you see", img, [], ""))["say"]
            reply["content"] = "A desk."; assert await v.describe(http, img) == "A desk."
            # a question can never move the robot, whatever the model says
            for q in ("what do you see", "hello", "who is that", "now can you see", "how do I look"):
                reply["content"] = '{"action":"look_at","target":4,"say":"x"}'
                assert (await v.decide(http, q, img, people, ""))["action"] == "answer" and "format" not in bodies[-1]
            for q in ("track the guy in blue", "look at the person on the left", "Follow her"):
                assert (await v.decide(http, q, img, people, ""))["target"] == 4
                assert bodies[-1]["format"]["properties"]["target"]["enum"] == [4, 7, None]
            reply["content"] = "A desk."; assert (await v.decide(http, "what do you see", img, people, ""))["say"] == "A desk."
            reply["content"] = json.dumps({"action": "answer", "target": None, "say": "Yes, a desk."})
            assert (await v.decide(http, "find my keys", img, [], ""))["say"] == "Yes, a desk."
            await run.cleanup()
            assert await v.describe(http, img) is None and v.status == "not running"

    v = VLM(dict(config.DEFAULTS)); asyncio.run(go())
