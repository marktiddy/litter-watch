"""Minimal async Ollama client used for vision prompts."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
from typing import Any

import aiohttp
from PIL import Image

_LOGGER = logging.getLogger(__name__)


class OllamaError(Exception):
    """Raised when Ollama cannot be reached or returns rubbish."""


def normalize_url(url: str) -> str:
    """Return the base URL without trailing slashes or /api."""
    url = url.strip().rstrip("/")
    if url.endswith("/api"):
        url = url[:-4]
    if not url.startswith(("http://", "https://")):
        url = f"http://{url}"
    return url


def model_available(model: str, available: list[str]) -> bool:
    """Ollama names default to the ':latest' tag."""
    names = set(available)
    if model in names:
        return True
    if ":" not in model and f"{model}:latest" in names:
        return True
    return False


def shrink_jpeg(
    data: bytes, max_side: int = 1024, crop: tuple[float, float, float, float] | None = None
) -> bytes:
    """Downscale (and optionally crop to the litter box) so prompts stay fast (executor)."""
    with Image.open(io.BytesIO(data)) as src:
        img = src.convert("RGB")
    if crop:
        w, h = img.size
        left, top, right, bottom = crop
        img = img.crop((int(left * w), int(top * h), int(right * w), int(bottom * h)))
    img.thumbnail((max_side, max_side))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=85)
    return out.getvalue()


class OllamaClient:
    """Talks to a local Ollama server."""

    def __init__(self, session: aiohttp.ClientSession, url: str, model: str) -> None:
        self._session = session
        self.url = normalize_url(url)
        self.model = model
        self._think_supported: bool | None = None
        # One request at a time: a small home server answers one picture at a time anyway,
        # and queued-up requests only time out.
        self._lock = asyncio.Lock()

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    async def list_models(self, timeout: float = 10) -> list[str]:
        try:
            async with asyncio.timeout(timeout):
                resp = await self._session.get(f"{self.url}/api/tags")
                resp.raise_for_status()
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise OllamaError(f"Cannot reach Ollama at {self.url}: {err}") from err
        return [m.get("name", "") for m in data.get("models", [])]

    async def ask_json(
        self,
        prompt: str,
        image_jpeg: bytes | list[bytes],
        schema: dict[str, Any],
        timeout: float = 240,
    ) -> dict[str, Any]:
        """Send image(s) + prompt, force a JSON answer matching schema (one at a time)."""
        async with self._lock:
            return await self._ask_json(prompt, image_jpeg, schema, timeout)

    async def _ask_json(
        self,
        prompt: str,
        image_jpeg: bytes | list[bytes],
        schema: dict[str, Any],
        timeout: float,
    ) -> dict[str, Any]:
        images = image_jpeg if isinstance(image_jpeg, list) else [image_jpeg]
        payload = {
            "model": self.model,
            "prompt": prompt,
            "images": [base64.b64encode(img).decode() for img in images],
            "stream": False,
            "format": schema,
            "keep_alive": "10m",
            "options": {"temperature": 0},
        }
        if self._think_supported is not False:
            # Thinking models (qwen3.5, qwen3-vl...) would otherwise reason at length before
            # every answer: much slower, and nothing gained for a yes/no style question.
            payload["think"] = False
        try:
            async with asyncio.timeout(timeout):
                resp = await self._session.post(f"{self.url}/api/generate", json=payload)
                if resp.status == 400 and "think" in payload:
                    text = await resp.text()
                    if "think" in text.lower():
                        # Older Ollama or a model without a thinking switch: retry without it.
                        self._think_supported = False
                        payload.pop("think")
                        resp = await self._session.post(f"{self.url}/api/generate", json=payload)
                    else:
                        raise OllamaError(f"Ollama HTTP 400: {text[:200]}")
                if resp.status >= 400:
                    text = await resp.text()
                    raise OllamaError(f"Ollama HTTP {resp.status}: {text[:200]}")
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise OllamaError(f"Ollama request failed: {err}") from err
        raw = data.get("response", "")
        try:
            result = json.loads(raw)
        except ValueError as err:
            # Some models wrap JSON in prose; take the outermost braces.
            start, end = raw.find("{"), raw.rfind("}")
            if start == -1 or end <= start:
                raise OllamaError(f"Model did not return JSON: {raw[:200]}") from err
            try:
                result = json.loads(raw[start : end + 1])
            except ValueError as err2:
                raise OllamaError(f"Model did not return JSON: {raw[:200]}") from err2
        if not isinstance(result, dict):
            raise OllamaError("Model returned non-object JSON")
        _LOGGER.debug("Ollama answered: %s", result)
        return result


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------


def cat_prompt(
    cats: list[tuple[str, str]], reference_names: list[str] | None = None
) -> tuple[str, dict[str, Any]]:
    """Prompt + schema asking whether a cat is present and which one.

    reference_names: one name per reference photo sent BEFORE the camera image.
    """
    names = [n for n, _ in cats]
    refs = reference_names or []
    lines: list[str] = []
    if refs:
        lines.append(f"You are given {len(refs) + 1} images.")
        for i, name in enumerate(refs, start=1):
            lines.append(f"Image {i} is a reference photo of the cat called {name}.")
        lines.append(f"Image {len(refs) + 1} (the last one) comes from a camera watching a cat litter box.")
    else:
        lines.append("This image comes from a camera watching a cat litter box.")
    lines += [
        "Answer about the litter box camera image.",
        "The camera picture may be black-and-white night vision (infrared) and slightly fish-eye. A dark or "
        "black cat then looks like a dark grey furry shape; long-haired cats look fluffy without clear edges. "
        "Count it as a cat even if only its head, back or tail is visible.",
        "1. Is there a cat, and where is it? cat_location: \"in_box\" if it is standing, sitting or crouching "
        "inside the litter box; \"entering\" if it is half in, climbing in or out, or leaning in with its head or "
        "front paws inside; \"near_box\" if it is next to, behind, beside or on top of the box but not in it; "
        "\"elsewhere\" if it is somewhere else in the room; \"none\" if no cat is visible. A cat sniffing at, "
        "walking past or sitting beside the box is \"near_box\", not \"in_box\". cat_present is true only "
        "for \"in_box\" or \"entering\".",
        "activity: what the cat is doing: \"digging\" (scratching litter), \"squatting\" (crouched with "
        "its back end low, or hunched with its back arched and tail raised, i.e. weeing or pooing), "
        "\"standing\", \"sitting\", \"leaving\", or \"none\" if no cat is in the box.",
        "fresh_poo_visible: can you see fresh poo on the litter surface in this picture (dark logs or lumps "
        "not yet buried, often right behind the cat)? Clumps of wet litter (wee) do not count. "
        "fresh_poo_confidence: low, medium or high.",
    ]
    if len(cats) > 1:
        lines.append(
            "2. Which of these cats is it? The cats weigh about the same, so judge only by appearance: "
            "coat colour and pattern, markings on face, legs and tail, fur length, eye colour."
        )
        for name, desc in cats:
            lines.append(f"   - {name}: {desc or 'see reference photo' if name in refs else desc or 'no description'}")
        lines.append(
            'If no cat is visible, only part of a cat is visible and it could be either, or you are not sure, '
            'answer "unknown". A wrong name is worse than "unknown".'
        )
        lines.append("3. confidence: how sure you are about the name (low, medium or high).")
    else:
        lines.append('2. Set cat_name to "unknown" and confidence to "low".')
    schema = {
        "type": "object",
        "properties": {
            "cat_location": {"type": "string", "enum": ["in_box", "entering", "near_box", "elsewhere", "none"]},
            "activity": {
                "type": "string",
                "enum": ["digging", "squatting", "standing", "sitting", "leaving", "none"],
            },
            "fresh_poo_visible": {"type": "boolean"},
            "fresh_poo_confidence": {"type": "string", "enum": ["low", "medium", "high"]},
            "cat_present": {"type": "boolean"},
            "cat_name": {"type": "string", "enum": [*names, "unknown"]},
            "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        },
        "required": [
            "cat_location",
            "cat_present",
            "cat_name",
            "confidence",
            "activity",
            "fresh_poo_visible",
            "fresh_poo_confidence",
        ],
    }
    return "\n".join(lines), schema


IN_BOX = ("in_box", "entering")


def cat_in_box(result: dict[str, Any]) -> bool:
    """True only for a cat in (or getting into) the box, not one sitting next to it."""
    location = result.get("cat_location")
    if location is not None:
        return location in IN_BOX
    return bool(result.get("cat_present"))


_STOOL_FIELDS = """- new_deposit: did the cat leave anything NEW on this visit: a urine clump, wet or dark
  patch, or faeces (partly buried counts)? Scratched or moved litter on its own does NOT count.
- deposit_confidence: how sure you are about new_deposit (low, medium or high).
- stool_visible: is any new faeces visible?
- urine_clump_visible: is a new urine clump or wet patch visible?
- consistency: the new faeces. "none_visible" if there is none, "normal" for formed logs,
  "soft" for soft/unformed, "diarrhea" for liquid or puddled, "hard_pellets" for small hard dry balls.
- blood_visible: red blood or very dark tarry stool visible?
- abnormal: true if anything looks unhealthy (diarrhoea, blood, mucus, worms, hard pellets,
  unusually large amount, vomit, foreign objects).
- notes: one short sentence with what you see. Do not guess about things you cannot see."""

STOOL_PROMPT = (
    "This image shows the inside of a cat litter box shortly after a cat used it. "
    "The box is normally clean before each visit.\n"
    "Look carefully at the litter surface and describe only what is visible.\n" + _STOOL_FIELDS
)

STOOL_COMPARE_PROMPT = (
    "Image 1 shows a cat litter box BEFORE a cat's visit. Image 2 shows the same box AFTER the visit.\n"
    "Compare them. Only things that are in image 2 but not in image 1 count as new. "
    "Describe only what is visible.\n" + _STOOL_FIELDS
)

STOOL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "new_deposit": {"type": "boolean"},
        "deposit_confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        "stool_visible": {"type": "boolean"},
        "urine_clump_visible": {"type": "boolean"},
        "consistency": {
            "type": "string",
            "enum": ["none_visible", "normal", "soft", "diarrhea", "hard_pellets"],
        },
        "blood_visible": {"type": "boolean"},
        "abnormal": {"type": "boolean"},
        "notes": {"type": "string"},
    },
    "required": [
        "new_deposit",
        "deposit_confidence",
        "stool_visible",
        "urine_clump_visible",
        "consistency",
        "blood_visible",
        "abnormal",
        "notes",
    ],
}
