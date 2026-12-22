import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from settings import (
    GROQ_CLEANUP_MODELS,
    build_cleanup_prompt,
    to_groq_cleanup_model,
    to_groq_stt_model,
)

GROQ_BASE = "https://api.groq.com/openai/v1"
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_EXCLUDED_MODEL_PARTS = (
    "whisper",
    "guard",
    "tts",
    "orpheus",
    "embed",
    "playai",
    "distil",
    "compound",
)
_cached_fallback_model: Optional[str] = None


def _strip_reasoning_and_quotes(content: str, original: str) -> str:
    cleaned = _THINK_RE.sub("", content or "").strip()
    if (
        len(cleaned) >= 2
        and cleaned[0] == '"'
        and cleaned[-1] == '"'
        and not (original.startswith('"') and original.endswith('"'))
    ):
        cleaned = cleaned[1:-1].strip()
    return cleaned or original


def _format_api_error(provider: str, resp: requests.Response) -> RuntimeError:
    detail = ""
    try:
        payload = resp.json()
        err = payload.get("error")
        if isinstance(err, dict):
            detail = err.get("message", "")
        elif isinstance(err, str):
            detail = err
    except Exception:
        detail = (resp.text or "").strip()[:240]
    msg = f"{provider} HTTP {resp.status_code}"
    if detail:
        msg += f": {detail}"
    return RuntimeError(msg)


def _should_retry(status_code: int) -> bool:
    return status_code in (429, 500, 502, 503, 504)


def _build_cleanup_messages(
    text: str, context: str = "", style: str = "natural", vocabulary: str = ""
) -> List[Dict[str, str]]:
    messages = [{"role": "system", "content": build_cleanup_prompt(style, vocabulary)}]
    ctx = (context or "").strip()
    if ctx:
        messages.append(
            {
                "role": "system",
                "content": f"Optional context (do not output this): {ctx}",
            }
        )
    messages.append({"role": "user", "content": text})
    return messages


class GroqClient:
    def __init__(self, api_key: str, timeout: int = 45, max_retries: int = 1) -> None:
        self.api_key = api_key
        self.timeout = timeout
        self.max_retries = max_retries
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {api_key}"})

    def _post_with_retry(self, url: str, **kwargs: Any) -> requests.Response:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = self.session.post(url, timeout=self.timeout, **kwargs)
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(0.4 * (2 ** attempt))
                    continue
                raise RuntimeError(f"Groq network error: {exc}") from exc
            if resp.ok:
                return resp
            if _should_retry(resp.status_code) and attempt < self.max_retries:
                retry_after = resp.headers.get("retry-after")
                delay = 0.5 * (2 ** attempt)
                if retry_after:
                    try:
                        delay = min(2.0, float(retry_after))
                    except ValueError:
                        pass
                time.sleep(delay)
                continue
            raise _format_api_error("Groq", resp)
        raise RuntimeError(f"Groq request failed: {last_exc}")

    def transcribe(self, audio_path: Path, model: str, prompt: str = "") -> str:
        resolved = to_groq_stt_model(model)
        with open(audio_path, "rb") as f:
            audio_bytes = f.read()
        files = {"file": (audio_path.name, audio_bytes, "audio/wav")}
        data = {"model": resolved, "response_format": "json"}
        if prompt and prompt.strip():
            data["prompt"] = prompt.strip()[:400]
        resp = self._post_with_retry(
            f"{GROQ_BASE}/audio/transcriptions",
            files=files,
            data=data,
        )
        return (resp.json().get("text") or "").strip()

    def _discover_chat_model(self, failed_model: str) -> Optional[str]:
        global _cached_fallback_model
        if _cached_fallback_model and _cached_fallback_model != failed_model:
            return _cached_fallback_model
        try:
            resp = self.session.get(f"{GROQ_BASE}/models", timeout=10)
            if not resp.ok:
                return None
            ids = [
                m.get("id", "")
                for m in resp.json().get("data", [])
                if isinstance(m, dict) and m.get("id")
            ]
        except Exception:
            return None
        candidates = [
            mid
            for mid in ids
            if mid != failed_model and not any(p in mid.lower() for p in _EXCLUDED_MODEL_PARTS)
        ]
        if not candidates:
            return None
        for preferred in GROQ_CLEANUP_MODELS:
            if preferred in candidates:
                _cached_fallback_model = preferred
                return preferred
        _cached_fallback_model = candidates[0]
        return _cached_fallback_model

    def cleanup(
        self,
        text: str,
        model: str,
        context: str = "",
        style: str = "natural",
        vocabulary: str = "",
    ) -> str:
        resolved = to_groq_cleanup_model(model)
        messages = _build_cleanup_messages(text, context, style=style, vocabulary=vocabulary)
        try:
            resp = self._post_with_retry(
                f"{GROQ_BASE}/chat/completions",
                json={"model": resolved, "messages": messages, "temperature": 0.1},
            )
        except RuntimeError as exc:
            if "HTTP 404" in str(exc) or "does not exist" in str(exc).lower():
                fallback = self._discover_chat_model(resolved)
                if fallback:
                    resp = self._post_with_retry(
                        f"{GROQ_BASE}/chat/completions",
                        json={"model": fallback, "messages": messages, "temperature": 0.1},
                    )
                else:
                    raise
            else:
                raise
        content = resp.json()["choices"][0]["message"].get("content") or ""
        return _strip_reasoning_and_quotes(content, text)

    def verify_key(self) -> tuple[bool, str]:
        try:
            resp = self.session.get(f"{GROQ_BASE}/models", timeout=10)
            if resp.ok:
                return True, "Groq key valid"
            return False, str(_format_api_error("Groq", resp))
        except requests.RequestException as exc:
            return False, f"Groq unreachable: {exc}"
