"""The object names the phone sends, and the everyday words people use for them."""
import re

LABELS = set("bicycle,car,motorcycle,airplane,bus,train,truck,boat,traffic light,fire hydrant,stop sign,parking meter,"
             "bench,bird,cat,dog,horse,sheep,cow,elephant,bear,zebra,giraffe,backpack,umbrella,handbag,tie,suitcase,"
             "frisbee,skis,snowboard,sports ball,kite,baseball bat,baseball glove,skateboard,surfboard,tennis racket,"
             "bottle,wine glass,cup,fork,knife,spoon,bowl,banana,apple,sandwich,orange,broccoli,carrot,hot dog,pizza,"
             "donut,cake,chair,couch,potted plant,bed,dining table,toilet,tv,laptop,mouse,remote,keyboard,cell phone,"
             "microwave,oven,toaster,sink,refrigerator,book,clock,vase,scissors,teddy bear,hair drier,toothbrush".split(","))
ALSO = {"fridge": "refrigerator", "sofa": "couch", "phone": "cell phone", "table": "dining table", "desk": "dining table",
        "plant": "potted plant", "mug": "cup", "glass": "wine glass", "ball": "sports ball", "television": "tv",
        "monitor": "tv", "screen": "tv", "bag": "backpack", "bike": "bicycle", "computer": "laptop", "stove": "oven"}


def label_in(phrase):
    """'the fridge' -> 'refrigerator'. None if it isn't simply one of the known objects."""
    p = re.sub(r"^(the|a|an|that|this|my|your|our) ", "", phrase.lower().strip())
    p = ALSO.get(p, p)
    return p if p in LABELS else None
