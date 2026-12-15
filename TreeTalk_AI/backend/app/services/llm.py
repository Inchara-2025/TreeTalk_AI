"""AI calls for TreeTalk AI: Gemini (cloud) and/or Ollama (local) for image analysis and chat."""
import json
import os
import re
import time
import urllib.error
import urllib.request


class LLMError(Exception):
    """An error whose message is safe to show to the user."""


def _clean(v):
    """An API key, or "" when it is empty or still the placeholder from .env.example."""
    v = (v or "").strip().strip("\"'")
    if v.lower().startswith(("your-", "your_")) or "paste_your" in v.lower() or "api_key_here" in v.lower():
        return ""
    return v


def _key(name):
    if name == "gemini":
        return _clean(os.getenv("GEMINI_API_KEY")) or _clean(os.getenv("GOOGLE_API_KEY"))
    return ""


def provider():
    """Configured provider mode, used by /health."""
    forced = os.getenv("AI_PROVIDER", "").strip().lower()
    if forced == "hybrid":
        return "hybrid" if _key("gemini") else None
    if forced == "ollama":
        return "ollama"
    if forced == "gemini":
        return "gemini" if _key("gemini") else None
    # Not set (or unknown): use Gemini whenever a real key is present.
    return "gemini" if _key("gemini") else None


def ai_enabled() -> bool:
    mode = provider()
    if mode == "hybrid":
        return True  # Gemini key is present; Ollama is used for local chat.
    return mode is not None


def active_model_info():
    mode = provider()
    if mode == "hybrid":
        return {"provider": "Gemini (images) + Ollama (chat)",
                "vision_model": LAST_GEMINI_MODEL or "Auto-selecting supported Flash model",
                "chat_model": os.getenv("OLLAMA_CHAT_MODEL", "qwen2.5vl:3b")}
    if mode == "gemini":
        return {"provider": "Gemini", "vision_model": LAST_GEMINI_MODEL or os.getenv("GEMINI_MODEL", "auto"),
                "chat_model": LAST_GEMINI_MODEL or os.getenv("GEMINI_MODEL", "auto")}
    if mode == "ollama":
        return {"provider": "Ollama", "vision_model": os.getenv("OLLAMA_VISION_MODEL", "qwen2.5vl:3b"),
                "chat_model": os.getenv("OLLAMA_CHAT_MODEL", "qwen2.5vl:3b")}
    return {"provider": mode or "none"}


def _ollama_url():
    return os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/") + "/api/chat"


def _ollama(model, messages, max_tokens, json_mode=False):
    body = {"model": model, "messages": messages, "stream": False,
            "options": {"temperature": 0.0 if json_mode else 0.7, "num_predict": max_tokens}}
    if json_mode:
        body["format"] = "json"
    req = urllib.request.Request(_ollama_url(), data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=int(os.getenv("OLLAMA_TIMEOUT", "300"))) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="ignore")[:300]
        print(f"[TreeTalk] Ollama HTTP {exc.code}: {detail}")
        if exc.code == 404:
            raise LLMError(f"Ollama model '{model}' was not found. Run: ollama pull {model}")
        raise LLMError("Ollama could not process the request. Check that Ollama is running.")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"[TreeTalk] Ollama connection error: {exc!r}")
        raise LLMError("Cannot connect to Ollama. Open the Ollama app and make sure it is running.")
    text = (data.get("message") or {}).get("content", "").strip()
    if not text:
        raise LLMError("The local AI model returned an empty answer. Please try again.")
    return text


# Gemini model discovery is cached so model-list lookup does not slow every image.
_MODEL_CACHE = {"expires": 0.0, "models": []}
LAST_GEMINI_MODEL = None


def _discover_gemini_models():
    now = time.time()
    if _MODEL_CACHE["expires"] > now and _MODEL_CACHE["models"]:
        return _MODEL_CACHE["models"]
    key = _key("gemini")
    if not key:
        raise LLMError("Add GEMINI_API_KEY to the project's .env file and restart TreeTalk AI.")
    url = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000"
    req = urllib.request.Request(url, headers={"x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=12) as response:
            payload = json.load(response)
        candidates = []
        for item in payload.get("models", []):
            name = str(item.get("name", "")).removeprefix("models/")
            methods = item.get("supportedGenerationMethods") or []
            low = name.lower()
            if "generateContent" in methods and "flash" in low and not any(x in low for x in ("image", "audio", "live", "tts", "embedding", "exp", "preview")):
                candidates.append(name)
        # Prefer low-latency Flash-Lite, then Flash. Prefer newer numbered families.
        def rank(name):
            nums = [int(x) for x in re.findall(r"\d+", name)]
            version = tuple((nums + [0, 0, 0])[:3])
            lite = 1 if "flash-lite" in name.lower() else 0
            return (lite, version)
        candidates.sort(key=rank, reverse=True)
        if not candidates:
            raise ValueError("No supported Flash models found")
        _MODEL_CACHE.update(expires=now + 1800, models=candidates)
        return candidates
    except Exception as exc:
        print(f"[TreeTalk] Gemini model discovery failed: {exc!r}")
        # Keep a current low-latency default as a safe fallback if model listing is unavailable.
        return [os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"), "gemini-3.1-flash-lite", "gemini-3.8-flash"]


def _gemini_generate(system, contents, max_tokens, json_mode, model):
    global LAST_GEMINI_MODEL
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    cfg = {"maxOutputTokens": max_tokens, "temperature": 0.1 if json_mode else 0.7}
    if json_mode:
        cfg["responseMimeType"] = "application/json"
    body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents, "generationConfig": cfg}
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "x-goog-api-key": _key("gemini")})
    with urllib.request.urlopen(req, timeout=int(os.getenv("GEMINI_TIMEOUT", "45"))) as response:
        data = json.load(response)
    candidates = data.get("candidates") or []
    parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
    result = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
    if not result:
        raise ValueError("Gemini returned an empty answer")
    LAST_GEMINI_MODEL = data.get("modelVersion") or model
    return result


def _gemini(system, contents, max_tokens, json_mode):
    errors = []
    for model in _discover_gemini_models():
        try:
            return _gemini_generate(system, contents, max_tokens, json_mode, model)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="ignore")[:250]
            errors.append(f"{model}: HTTP {exc.code}")
            print(f"[TreeTalk] Gemini {model} HTTP {exc.code}: {detail}")
            # Try the next listed model if this model is unavailable to this API key.
            if exc.code not in (400, 403, 404, 429):
                break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"[TreeTalk] Gemini network error: {exc!r}")
            raise LLMError("Can't reach Gemini. Check your internet connection.")
        except Exception as exc:
            errors.append(f"{model}: {type(exc).__name__}")
            print(f"[TreeTalk] Gemini {model} failed: {exc!r}")
    if errors and "429" in errors[-1]:
        raise LLMError("Gemini usage limit reached. Please wait and try again.")
    raise LLMError("No available Gemini Flash model could process this image. Check your API key, model access and quota.")


def vision_json(system: str, prompt: str, jpegs) -> str:
    if isinstance(jpegs, str):
        jpegs = [jpegs]
    selected = provider()
    if selected == "ollama":
        messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt, "images": list(jpegs)}]
        return _ollama(os.getenv("OLLAMA_VISION_MODEL", "qwen2.5vl:3b"), messages, 1400, True)
    if selected in ("gemini", "hybrid"):
        parts = [{"inlineData": {"mimeType": "image/jpeg", "data": b}} for b in jpegs]
        parts.append({"text": prompt})
        return _gemini(system, [{"role": "user", "parts": parts}], 1400, True)
    raise LLMError("AI is not configured. Add GEMINI_API_KEY to the .env file (AI_PROVIDER=gemini) and restart TreeTalk AI.")


def chat(system: str, turns: list) -> str:
    selected = provider()
    if selected == "ollama" or selected == "hybrid":
        messages = [{"role": "system", "content": system}]
        messages.extend({"role": t["role"], "content": t["content"]} for t in turns)
        model = os.getenv("OLLAMA_CHAT_MODEL", "qwen2.5vl:3b")
        try:
            return _ollama(model, messages, 768, False)
        except LLMError:
            if selected != "hybrid" or not _key("gemini"):
                raise
            # Hybrid mode gracefully falls back to Gemini when the local Ollama server is unavailable.
            contents = [{"role": "model" if t["role"] == "assistant" else "user", "parts": [{"text": t["content"]}]} for t in turns]
            return _gemini(system, contents, 768, False)
    if selected == "gemini":
        contents = [{"role": "model" if t["role"] == "assistant" else "user", "parts": [{"text": t["content"]}]} for t in turns]
        return _gemini(system, contents, 768, False)
    raise LLMError("AI is not configured. Check the AI settings in .env.")
