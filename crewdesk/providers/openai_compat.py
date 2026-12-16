"""Direct OpenAI-compatible Chat Completions. Tool-less, one request per wake-up.

TLS goes through the OS trust store (truststore), so an internal CA works on Windows.
The key (and, with `base_url_env`, the gateway address) comes from the environment or from the
OMP agent `.env`; the key is never logged.
"""
from __future__ import annotations

import os
import ssl
from pathlib import Path

import httpx

from ..schema import LLMRequest, LLMResponse, Usage
from . import ProviderError

OMP_ENV = Path.home() / ".omp" / "agent" / ".env"


def read_setting(name: str) -> str:
    if os.environ.get(name):
        return os.environ[name]
    if OMP_ENV.exists():
        for line in OMP_ENV.read_text("utf-8").splitlines():
            if line.strip().startswith(f"{name}="):
                return line.split("=", 1)[1].strip().strip("'\"")
    raise ProviderError(f"{name} is not set (environment or {OMP_ENV})")


class OpenAICompatProvider:
    def __init__(self, api_key_env: str, base_url: str = "", base_url_env: str = "", timeout_s: int = 600,
                 temperature: float = 0.0, json_mode: bool = True, max_tokens: int = 4096):
        import truststore

        if not (base_url or base_url_env):
            raise ProviderError("openai provider needs base_url or base_url_env")
        self.base_url = base_url.rstrip("/")
        self.base_url_env = base_url_env
        self.key_env = api_key_env
        self.temperature = temperature
        # Every crewdesk reply is one JSON object. Without guided JSON, some models on vLLM end replies
        # right before the closing brace (finish_reason "stop"). Set json_mode = false if the endpoint
        # does not support response_format.
        self.json_mode = json_mode
        # A bound on runaway generation (one small model once produced 260k empty tokens in 385 s). A cut
        # reply is not valid JSON, so the card is Blocked instead of retried forever.
        self.max_tokens = max_tokens
        self.client = httpx.Client(verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT), timeout=timeout_s)

    def complete(self, req: LLMRequest) -> LLMResponse:
        model = req.model.split("/", 1)[1] if "/" in req.model else req.model
        body = {"model": model, "temperature": self.temperature, "max_tokens": self.max_tokens,
                "messages": [{"role": "system", "content": req.system}, {"role": "user", "content": req.user}]}
        if model.startswith("qwen") and req.thinking in ("", "off"):
            body["chat_template_kwargs"] = {"enable_thinking": False}
        if self.json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            # identity: compressed bodies make httpx fail with "cannot use a decompressobj multiple times"
            base_url = self.base_url or read_setting(self.base_url_env).rstrip("/")
            r = self.client.post(f"{base_url}/chat/completions", json=body,
                                 headers={"Authorization": f"Bearer {read_setting(self.key_env)}",
                                          "Accept-Encoding": "identity"})
            if r.status_code != 200:
                raise ProviderError(f"{r.status_code}: {r.text[:300]}")
            data = r.json()
        except (httpx.RequestError, ValueError) as e:
            raise ProviderError(f"{type(e).__name__}: {e}") from e
        u = data.get("usage") or {}
        cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        usage = Usage(input=u.get("prompt_tokens", 0) - cached, cached=cached, output=u.get("completion_tokens", 0))
        text = data["choices"][0]["message"].get("content") or ""
        return LLMResponse(text=text, usage=usage, model=f"{req.model.split('/', 1)[0]}/{data.get('model', model)}")
