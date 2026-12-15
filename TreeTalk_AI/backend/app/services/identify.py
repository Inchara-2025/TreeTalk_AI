"""AI tree identification from one or more photographs, with follow-up requests."""
import base64
import io
import json
import uuid

from PIL import Image

from .llm import LLMError, ai_enabled, vision_json


class NotATree(Exception):
    pass


def new_tree_code() -> str:
    return "TT-" + uuid.uuid4().hex[:8].upper()


SYSTEM = (
    "You are a cautious botanical identification assistant. Identify the tree only from visual evidence "
    "in the supplied photographs. Do not guess a species from a broad canopy, location, or one vague "
    "leaf feature. Inspect visible leaf shape, margin, tip, base, venation, arrangement on the twig, "
    "bark, trunk, branching, flowers and fruits. Separate observations from conclusions. "
    "Compare plausible species and actively check distinguishing traits before choosing one. "
    "Important taxonomy checks: Ficus religiosa is the Peepal/Sacred Fig, not Banyan; "
    "Ficus benghalensis is Banyan; Terminalia catappa is Indian Almond. Do not interchange them. "
    "A tree with broad leaves is not enough evidence for any of these species. "
    "If the photograph does not show diagnostic features, return a cautious genus-level or "
    "unknown identification, low confidence, and request close-up photos of a mature leaf on its twig, "
    "bark, and any flowers or fruit. Never invent leaf, bark, or fruit characteristics. "
    "Confidence must reflect the visible evidence, not how fluent the answer sounds. "
    "Reply with ONLY one JSON object: no markdown, no commentary."
)

PROMPT = """Identify the main tree in the attached photograph(s).
Location: {place}(latitude {lat:.4f}, longitude {lng:.4f}). Use the region only to judge which species are plausible, not to guess.
{extra}
Return JSON with exactly these keys:
- "is_tree": true/false (false if there is no clearly visible tree)
- "common_name": widely used English common name
- "scientific_name": binomial name
- "confidence": integer 0-100, a conservative estimate based on visible diagnostic features; use 0-40 if key features are not visible
- "estimated_height_m": rough height in metres as a number, or null
- "approx_age_years": integer or null. Give a number ONLY with real evidence: the user supplied a trunk girth/circumference or planting year, or the photos clearly show trunk thickness for a species with a known growth rate. Otherwise null.
- "age_basis": one short sentence explaining the age evidence (state the girth/growth-rate reasoning), or null
- "notes": one short sentence about the identifying features you used
- "follow_up": an object telling the app what more you need to be more accurate. Use null ONLY if species confidence is 85+ AND age is estimated. Otherwise (including whenever species confidence is below 85):
    {{"reason": "one short sentence on why more is needed",
      "photos": [{{"id": "short_snake_case", "label": "exactly what to photograph, e.g. 'Close-up of the bark', 'One leaf, flat, on a plain background', 'Flowers or fruit', 'Whole trunk with a person or a 1 m stick beside it for scale'"}}],
      "questions": [{{"id": "short_snake_case", "question": "a specific question for the user, e.g. 'Trunk circumference at chest height (cm)?', 'Do you know the year it was planted?'", "unit": "cm or empty"}}]}}
  Ask only for things you have NOT already received, at most 4 photos and 3 questions in total, and be specific to this tree."""


def _to_jpeg_b64(img: Image.Image) -> str:
    img = img.convert("RGB")
    img.thumbnail((1024, 1024))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=78, optimize=True)
    return base64.standard_b64encode(buf.getvalue()).decode()


def _parse_json(text: str) -> dict:
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("Model did not return JSON")
    return json.loads(text[start:end + 1])


def _clean_follow_up(fu):
    if not isinstance(fu, dict):
        return None
    photos, questions = [], []
    for p in (fu.get("photos") or [])[:4]:
        if isinstance(p, dict) and p.get("label"):
            photos.append({"id": str(p.get("id") or f"photo{len(photos)}")[:40], "label": str(p["label"])[:160]})
    for q in (fu.get("questions") or [])[:3]:
        if isinstance(q, dict) and q.get("question"):
            questions.append({"id": str(q.get("id") or f"q{len(questions)}")[:40],
                              "question": str(q["question"])[:200], "unit": str(q.get("unit") or "")[:12]})
    if not photos and not questions:
        return None
    return {"reason": str(fu.get("reason") or "")[:220] or None, "photos": photos, "questions": questions}


def _normalise(d: dict) -> dict:
    if not d.get("is_tree"):
        raise NotATree()
    name = str(d.get("common_name") or "").strip()[:120]
    sci = str(d.get("scientific_name") or "").strip()[:160]
    if not name or not sci:
        raise NotATree()
    try:
        conf = max(0.0, min(100.0, float(d.get("confidence", 0))))
    except (TypeError, ValueError):
        conf = 0.0
    h = d.get("estimated_height_m")
    h = round(float(h), 1) if isinstance(h, (int, float)) and 0 < h < 150 else None
    age, basis = d.get("approx_age_years"), d.get("age_basis")
    if isinstance(age, (int, float)) and 0 < age < 5000 and basis:
        age, basis = int(age), str(basis)[:250]
    else:
        age, basis = None, None
    fu = _clean_follow_up(d.get("follow_up"))
    # Safety net: unknown age must always lead to a question, never a dead end.
    if age is None and not (fu and fu["questions"]):
        fu = fu or {"reason": "I need a little more to estimate the age.", "photos": [], "questions": []}
        fu["questions"].append({"id": "girth_cm", "question": "Trunk circumference at chest height (cm)?", "unit": "cm"})
    return {
        "common_name": name, "scientific_name": sci, "confidence": round(conf, 1),
        "estimated_height_m": h, "approx_age_years": age, "age_basis": basis,
        "notes": str(d.get("notes") or "")[:300] or None, "follow_up": fu,
    }


def identify_tree(imgs, lat: float, lng: float, place: str = "", answers: dict | None = None, labels: list | None = None):
    """imgs: the main photo first, then any extra photos. Returns (result_dict, demo_flag)."""
    if not ai_enabled():
        raise LLMError(
            "AI is not set up. Add GEMINI_API_KEY to the .env file (AI_PROVIDER=gemini), then restart the server."
        )
    if isinstance(imgs, Image.Image):
        imgs = [imgs]
    extra = ""
    if len(imgs) > 1:
        names = [f"photo {i + 2}: {(labels[i] if labels and i < len(labels) and labels[i] else 'extra view')}" for i in range(len(imgs) - 1)]
        extra += "Photo 1 is the whole tree. " + "; ".join(names) + ".\n"
    if answers:
        extra += "Details the user provided: " + "; ".join(f"{k} = {v}" for k, v in answers.items() if str(v).strip()) + "\n"
    prompt = PROMPT.format(lat=lat, lng=lng, place=(place + " ") if place else "", extra=extra)
    text = vision_json(SYSTEM, prompt, [_to_jpeg_b64(i) for i in imgs])
    return _normalise(_parse_json(text)), False
