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
    people = [{"id": i, "cx": x, "cy": .5, "w": .2, "h": .5, "label": l} for i, x, l in ((4, .3, "person"), (7, .7, "chair"))]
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
            assert "empty" in (await v.decide(http, "now can you see", img, [], "", False))["say"]
            reply["content"] = "A desk."; assert await v.describe(http, img) == "A desk."
            # a question can never move the robot, whatever the model says
            for q in ("what do you see", "hello", "who is that", "now can you see", "how do I look"):
                reply["content"] = '{"action":"look_at","target":1,"say":"x"}'
                assert (await v.decide(http, q, img, people, "", False))["action"] == "answer" and "format" not in bodies[-1]
            for q in ("track the guy in blue", "look at the person on the left", "Follow her"):
                assert (await v.decide(http, q, img, people, "", True))["target"] == 4
                assert bodies[-1]["format"]["properties"]["target"]["enum"] == [1, 2, None]
                assert "Boxes: 1 person, 2 chair" in bodies[-1]["messages"][1]["content"]
            await v.decide(http, "who is that", img, people, "Known people in view: box 4 is Sam", False)
            assert "box 1 is Sam" in bodies[-1]["messages"][1]["content"]
            reply["content"] = "A desk."; assert (await v.decide(http, "what do you see", img, people, "", False))["say"] == "A desk."
            reply["content"] = json.dumps({"action": "answer", "target": None, "say": "Yes, a desk."})
            assert (await v.decide(http, "find my keys", img, [], "", True))["say"] == "Yes, a desk."
            await run.cleanup()
            assert await v.describe(http, img) is None and v.status == "not running"

    v = VLM(dict(config.DEFAULTS)); asyncio.run(go())


def test_tool_choices_are_checked_against_the_words():
    from app.tools import check
    c = lambda text, tool, value="": check(json.dumps({"tool": tool, "value": value}), text)
    assert c("this is me, sean", "remember_person", "Sean") == ("remember_person", "Sean")
    assert c("can you learn my face", "remember_person", "Priya") == ("remember_person", "")          # made up
    assert c("what do you see", "track", "me")[0] == "describe"                                        # questions don't move it
    assert c("how do you go forward", "drive", "forward")[0] == "describe"
    assert c("where did my cup go, look for it", "track", "the cup") == ("track", "the cup")
    assert c("go after her", "follow", "her") == ("follow", "her") and c("come with me", "follow", "the lady") == ("follow", "me")
    assert c("back up a little please", "drive", "forward") == ("drive", "back")                       # words win
    assert c("have a look at the cat", "track", "the cat") == ("track", "the cat")
    assert c("do a barrel roll", "drive", "left")[0] == "chat"
    assert c("my keys are on the desk, remember that", "remember_fact", "keys are on the desk")[1] == "keys are on the desk"
    assert c("don't forget trash day is tuesday", "remember_fact", "buy milk and eggs")[1] == "trash day is tuesday"
    assert c("where are my keys", "remember_fact", "keys")[0] == "chat"
    assert c("hello", "forget", "Sean")[0] == "chat" and c("erase me", "forget", "me") == ("forget", "me")
    assert check("nonsense", "hi") == ("chat", "") and check('{"tool":"fire_laser","value":""}', "hi") == ("chat", "")
