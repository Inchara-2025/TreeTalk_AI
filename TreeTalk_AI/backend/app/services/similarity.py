"""Duplicate-tree detection using GPS distance, species and image similarity."""
import math

from PIL import Image


def dhash_hex(img: Image.Image, size: int = 8) -> str:
    """64-bit difference hash. Similar images have a small Hamming distance."""
    g = img.convert("L").resize((size + 1, size), Image.LANCZOS)
    px = list(g.getdata())
    bits = 0
    for r in range(size):
        for c in range(size):
            i = r * (size + 1) + c
            bits = (bits << 1) | (1 if px[i] > px[i + 1] else 0)
    return f"{bits:016x}"


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def bbox(lat, lng, radius_m):
    dlat = radius_m / 111_320
    dlng = radius_m / (111_320 * max(math.cos(math.radians(lat)), 0.01))
    return lat - dlat, lat + dlat, lng - dlng, lng + dlng


def _species_key(name: str) -> str:
    return " ".join((name or "").lower().split()[:2])


def classify(distance_m, hash_distance, same_species):
    """Return 'likely', 'possible' or None."""
    if hash_distance is not None and hash_distance <= 10 and distance_m <= 75:
        return "likely"
    if same_species and distance_m <= 20:
        return "likely"
    if same_species and distance_m <= 75:
        return "possible"
    return None


def find_duplicates(db, lat, lng, image_hash, scientific_name, radius_m=75, limit=3):
    from ..models import Tree

    s, n, w, e = bbox(lat, lng, radius_m)
    rows = (
        db.query(Tree)
        .filter(Tree.latitude.between(s, n), Tree.longitude.between(w, e), Tree.cut_reported_at.is_(None))
        .all()
    )
    found = []
    for t in rows:
        dist = haversine_m(lat, lng, t.latitude, t.longitude)
        if dist > radius_m:
            continue
        hd = hamming(image_hash, t.image_hash) if image_hash and t.image_hash else None
        same = _species_key(t.scientific_name) == _species_key(scientific_name)
        level = classify(dist, hd, same)
        if level:
            found.append(
                {"tree": t, "distance_m": round(dist, 1), "hash_distance": hd,
                 "same_species": same, "match": level}
            )
    found.sort(key=lambda d: (d["match"] != "likely", d["distance_m"]))
    return found[:limit]
