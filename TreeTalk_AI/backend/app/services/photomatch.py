"""Does a photo show the same place / tree as a reference photo?

Used to confirm a "tree was cut" report against the photographs taken at registration.

* With OpenCV installed (recommended, see requirements.txt) photos are compared with ORB
  feature matching plus a RANSAC geometric check: the same scene photographed from a slightly
  different position, distance or time of day still gives many consistent matches, while an
  unrelated photograph gives almost none.
* Without OpenCV a weaker Pillow-only comparison (difference hash + colour layout) is used.
"""
import hashlib
import io
from typing import Iterable, Optional

from PIL import Image

from .similarity import dhash_hex, hamming

try:  # optional dependency
    import cv2
    import numpy as np
except Exception:  # pragma: no cover - depends on the install
    cv2 = None
    np = None

HAVE_CV = cv2 is not None

# Consistent (RANSAC inlier) feature matches needed to call two photos "the same scene".
MIN_INLIERS = 18
# Fallback (no OpenCV) similarity needed, 0..1.
MIN_BASIC_SCORE = 0.82
# Two photos this close are the very same picture (a re-upload), not a fresh photograph.
REUSE_HASH_BITS = 4


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def dhash256(img: Image.Image) -> str:
    """256-bit difference hash (16x16) as 64 hex characters."""
    return dhash_hex(img, size=16)


def _hamming_hex(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def is_reuse(sha_a: str, hash_a: str, sha_b: Optional[str], hash_b: Optional[str]) -> bool:
    """True when photo A is the same picture as the stored reference B."""
    if sha_b and sha_a == sha_b:
        return True
    return bool(hash_b and len(hash_a) == len(hash_b) and _hamming_hex(hash_a, hash_b) <= REUSE_HASH_BITS)


def _gray(img: Image.Image, max_side: int = 800):
    g = img.convert("L")
    g.thumbnail((max_side, max_side), Image.LANCZOS)
    arr = np.asarray(g)
    return cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(arr)


def _orb_features(img: Image.Image):
    orb = cv2.ORB_create(nfeatures=1500, fastThreshold=10)
    kp, des = orb.detectAndCompute(_gray(img), None)
    return kp, des


def _inliers(fa, fb) -> int:
    kp1, d1 = fa
    kp2, d2 = fb
    if d1 is None or d2 is None or len(kp1) < 8 or len(kp2) < 8:
        return 0
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(d1, d2, k=2)
    good = [m for m, n in (p for p in pairs if len(p) == 2) if m.distance < 0.75 * n.distance]
    if len(good) < 8:
        return len(good) // 2
    src = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    _, mask = cv2.findHomography(src, dst, cv2.RANSAC, 6.0)
    return int(mask.sum()) if mask is not None else 0


def _basic_score(a: Image.Image, b: Image.Image) -> float:
    """Pillow-only similarity in 0..1: edge layout (16x16 dhash) and 8x8 colour layout."""
    da, db = dhash256(a), dhash256(b)
    edge = 1 - _hamming_hex(da, db) / 256
    ta = a.convert("RGB").resize((8, 8), Image.BILINEAR)
    tb = b.convert("RGB").resize((8, 8), Image.BILINEAR)
    diff = sum(abs(x - y) for pa, pb in zip(ta.getdata(), tb.getdata()) for x, y in zip(pa, pb))
    colour = 1 - diff / (8 * 8 * 3 * 255)
    return 0.6 * edge + 0.4 * colour


class Reference:
    """A reference photo prepared once so it can be compared with several new photos."""

    def __init__(self, img: Image.Image, label: str = ""):
        self.img = img
        self.label = label
        self.feat = _orb_features(img) if HAVE_CV else None


def best_match(img: Image.Image, refs: Iterable[Reference]) -> dict:
    """Compare one new photo with every reference; report the strongest match.

    score is 0..1 (1 = clearly the same scene); `matched` applies the acceptance threshold.
    """
    feat = _orb_features(img) if HAVE_CV else None
    best = {"score": 0.0, "inliers": 0, "matched": False, "against": None, "method": "orb" if HAVE_CV else "basic"}
    for ref in refs:
        if HAVE_CV:
            n = _inliers(feat, ref.feat)
            score = min(1.0, n / (MIN_INLIERS * 2))
            ok = n >= MIN_INLIERS
        else:
            n = 0
            score = _basic_score(img, ref.img)
            ok = score >= MIN_BASIC_SCORE
        if score > best["score"]:
            best.update(score=round(score, 3), inliers=n, matched=ok, against=ref.label)
    return best
