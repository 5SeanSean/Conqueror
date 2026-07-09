"""Generate a synthetic test image so we can validate the VLM pipeline without a webcam."""
from pathlib import Path

import cv2
import numpy as np

OUT = Path(__file__).parent / "fixture.jpg"


def main() -> None:
    img = np.full((480, 640, 3), (180, 200, 220), dtype=np.uint8)  # warm grey wall
    cv2.rectangle(img, (40, 300), (260, 460), (60, 90, 160), -1)   # red couch
    cv2.rectangle(img, (300, 320), (520, 470), (90, 70, 50), -1)   # brown table
    cv2.circle(img, (400, 280), 30, (40, 200, 200), -1)             # yellow mug
    cv2.putText(img, "LIVING ROOM", (180, 60), cv2.FONT_HERSHEY_SIMPLEX,
                1.0, (40, 40, 40), 2, cv2.LINE_AA)
    cv2.imwrite(str(OUT), img)
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
