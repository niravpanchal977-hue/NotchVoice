import time
from pathlib import Path
from typing import Any

import requests

from groq_client import (
    _build_cleanup_messages,
    _format_api_error,
    _should_retry,
    _strip_reasoning_and_quotes,
)
from settings import to_openrouter_cleanup_model, to_openrouter_stt_model

OPENROUTER_BASE = "https://openrouter.ai/api/v1"


class OpenRouterClient:
    def __init__(self, api_key: str, timeout: int = 45, max_retries: int = 1) -> None:
        self.api_key = api_key
        self.timeout = timeout
        self.max_retries = max_retries
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {api_key}",
                "HTTP-Referer": "https://github.com/niravpanchal977-hue/NotchVoice",
                "X-Title": "NotchVoice",
            }
        )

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
                raise RuntimeError(f"OpenRouter network error: {exc}") from exc
            if resp.ok:
                return resp
            if _should_retry(resp.status_code) and attempt < self.max_retries:
                time.sleep(0.5 * (2 ** attempt))
                continue
            raise _format_api_error("OpenRouter", resp)
        raise RuntimeError(f"OpenRouter request failed: {last_exc}")

    def transcribe(self, audio_path: Path, model: str, prompt: str = "") -> str:
        resolved = to_openrouter_stt_model(model)
        with open(audio_path, "rb") as f:
            audio_bytes = f.read()
        files = {"file": (audio_path.name, audio_bytes, "audio/wav")}
        data = {"model": resolved}
        if prompt and prompt.strip():
            data["prompt"] = prompt.strip()[:400]
        resp = self._post_with_retry(
            f"{OPENROUTER_BASE}/audio/transcriptions",
            files=files,
            data=data,
        )
        return (resp.json().get("text") or "").strip()

    def cleanup(
        self,
        text: str,
        model: str,
        context: str = "",
        style: str = "natural",
        vocabulary: str = "",
    ) -> str:
        resolved = to_openrouter_cleanup_model(model)
        messages = _build_cleanup_messages(text, context, style=style, vocabulary=vocabulary)
        resp = self._post_with_retry(
            f"{OPENROUTER_BASE}/chat/completions",
            json={"model": resolved, "messages": messages, "temperature": 0.1},
        )
        content = resp.json()["choices"][0]["message"].get("content") or ""
        return _strip_reasoning_and_quotes(content, text)

    def verify_key(self) -> tuple[bool, str]:
        try:
            resp = self.session.get(f"{OPENROUTER_BASE}/key", timeout=10)
            if resp.ok:
                return True, "OpenRouter key valid"
            return False, str(_format_api_error("OpenRouter", resp))
        except requests.RequestException as exc:
            return False, f"OpenRouter unreachable: {exc}"
