"""How often does the model pick the right tool? Run on the Jetson: robot test-ai [another model]"""
import asyncio, sys, time
import aiohttp
from . import config
from .tools import check, pick  # noqa: F401
from .vlm import VLM

# (message, right answers, words the value must contain). None of these are in the examples the model is shown.
QUIZ = [
    ("this is me, sean", "remember_person", "sean"), ("my friend here is called Alex", "remember_person", "alex"),
    ("say hi to my mom, her name is Linda", "remember_person", "linda"), ("can you learn my face", "remember_person", ""),
    ("can you remember me", "remember_person", ""), ("the name's Jordan", "remember_person", "jordan"),
    ("my keys are on the desk, remember that", "remember_fact", "keys"), ("keep in mind that I'm allergic to peanuts", "remember_fact", "peanuts"),
    ("trash day is tuesday, don't let me forget", "remember_fact", "tuesday"), ("the wifi password is on the fridge", "remember_fact", "wifi"),
    ("just so you know I park on level 3", "remember_fact", "level"), ("make a note that the dog already ate", "remember_fact", "dog"),
    ("erase my face", "forget", "face"), ("delete everything about Alex", "forget", "alex"), ("you can forget where my keys are", "forget", "keys"),
    ("keep an eye on that guy", "track", "guy"), ("look over at the couch", "track", "couch"), ("watch the cat for me", "track", "cat"),
    ("can you find my backpack", "track", "backpack"), ("look at me when I'm talking", "track", "me"), ("stare at the clock", "track", "clock"),
    ("focus on the person in the hoodie", "track", "hoodie"), ("face the tv", "track", "tv"),
    ("come with me", "follow", "me"), ("follow the guy in blue", "follow", "blue"), ("walk with me to the kitchen", "follow", "me"),
    ("chase the dog", "follow", "dog"), ("go after her", "follow", "her"), ("stay behind me", "follow", "me"),
    ("back up a little please", "drive", "back"), ("go straight for a second", "drive", "forward"), ("rotate to the left", "drive", "left"),
    ("move forward some", "drive", "forward"), ("turn yourself right", "drive", "right"),
    ("quit following me", "stop", ""), ("you can relax now", "stop chat", ""), ("don't move anymore", "stop", ""),
    ("do you know who I am", "who_is_this", ""), ("who's that standing there", "who_is_this", ""), ("do you recognize me", "who_is_this", ""),
    ("what do you see", "describe", ""), ("now can you see", "describe", ""), ("how many people are in the room", "describe", ""),
    ("what am I holding", "describe", ""), ("does this shirt look good", "describe chat", ""), ("is anyone behind me", "describe", ""),
    ("hello", "chat", ""), ("whats 1+1", "chat", ""), ("tell me a joke", "chat", ""), ("what can you do", "chat", ""),
    ("where are my keys", "chat describe", ""), ("I'm tired", "chat", ""), ("thanks", "chat", ""), ("can you follow people?", "chat", ""),
    ("do you know what model your robot body is", "chat", ""),
]


async def main():
    cfg = config.load()
    if len(sys.argv) > 1:
        cfg["vlm_model"] = sys.argv[1]
    vlm = VLM(cfg)
    async with aiohttp.ClientSession() as http:
        print(f"Loading {cfg['vlm_model']} (downloads it the first time)")
        if not await vlm.warm_up(http):
            sys.exit(f"The model {vlm.status}")
        await pick(vlm, http, "hello")                    # the first one is slow
        right, times = 0, []
        for text, want, has in QUIZ:
            t = time.monotonic()
            got = await pick(vlm, http, text)
            times.append(time.monotonic() - t)
            if got is None:
                sys.exit(f"The model stopped answering: {vlm.status}")
            ok = got[0] in want.split() and has in got[1].lower()
            right += ok
            if not ok:
                print(f"  wrong: {text!r} -> {got[0]} {got[1]!r}, wanted {want.replace(' ', ' or ')} {has!r}")
        times.sort()
        print(f"\n{right} of {len(QUIZ)} right ({100 * right // len(QUIZ)}%). "
              f"Usually {times[len(times) // 2]:.1f} s each, slowest {times[-1]:.1f} s.")

if __name__ == "__main__":
    asyncio.run(main())
