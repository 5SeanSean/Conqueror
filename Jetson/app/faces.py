"""Find a face inside a person's box and turn it into a 128-number fingerprint. Runs on the CPU."""
import threading
from pathlib import Path
import cv2
import numpy as np

MODELS = Path(__file__).resolve().parent.parent / "models"
DET = MODELS / "face_detection_yunet_2023mar.onnx"
REC = MODELS / "face_recognition_sface_2021dec.onnx"


def crop_person(img, p, pad=0.08):
    h, w = img.shape[:2]
    x0, x1 = p["cx"] - p["w"] / 2 - pad, p["cx"] + p["w"] / 2 + pad
    y0, y1 = p["cy"] - p["h"] / 2 - pad, p["cy"] + p["h"] / 2 + pad
    x0, x1 = int(max(0, x0) * w), int(min(1, x1) * w)
    y0, y1 = int(max(0, y0) * h), int(min(1, y1) * h)
    return img[y0:y1, x0:x1]


class Faces:
    def __init__(self):
        self.ok = DET.exists() and REC.exists()
        self.lock = threading.Lock()
        if self.ok:
            self.det = cv2.FaceDetectorYN.create(str(DET), "", (320, 320), 0.8)
            self.rec = cv2.FaceRecognizerSF.create(str(REC), "")

    def embed(self, img, person=None, min_px=40):
        """Fingerprint of the biggest face, or None when no face is clear enough.
        Without a person's box, there must be exactly one face, so it can't be the wrong one."""
        if not self.ok or img is None:
            return None
        if person:
            img = crop_person(img, person)
        if img.size == 0 or min(img.shape[:2]) < min_px:
            return None
        scale = min(1.0, 640 / max(img.shape[:2]))
        if scale < 1:
            img = cv2.resize(img, None, fx=scale, fy=scale)
        img = np.ascontiguousarray(img)
        with self.lock:
            self.det.setInputSize((img.shape[1], img.shape[0]))
            _, found = self.det.detect(img)
            if found is None or not len(found) or (person is None and len(found) > 1):
                return None
            face = max(found, key=lambda f: f[2] * f[3])
            if min(face[2], face[3]) < min_px:
                return None
            v = self.rec.feature(self.rec.alignCrop(img, face)).ravel().copy()
        return v / (np.linalg.norm(v) + 1e-9)
