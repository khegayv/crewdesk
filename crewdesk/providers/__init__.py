"""Model providers. Every seat names a model; the router picks the transport.

- OmpProvider: `omp -p` headless. One runtime for Claude (your OMP login) and every other
  model OMP knows. Seats with `tools` get OMP's own agent loop with exactly those tools.
- OpenAICompatProvider: direct HTTP to an OpenAI-compatible gateway for cheap,
  tool-less calls without a process start.
"""
from __future__ import annotations

from typing import Protocol

from ..schema import LLMRequest, LLMResponse


class ProviderError(RuntimeError):
    pass


class Provider(Protocol):
    def complete(self, req: LLMRequest) -> LLMResponse: ...


class ProviderRouter:
    """Route by model prefix, e.g. {"gateway/": direct_http}; everything else goes to `default`."""

    def __init__(self, default: Provider, routes: dict[str, Provider] | None = None):
        self.default = default
        self.routes = routes or {}

    def complete(self, req: LLMRequest) -> LLMResponse:
        for prefix, provider in self.routes.items():
            if req.model.startswith(prefix):
                return provider.complete(req)
        return self.default.complete(req)


def make_provider(cfg: dict) -> Provider:
    from .omp import OmpProvider
    from .openai_compat import OpenAICompatProvider

    omp_cfg = cfg.get("omp", {})
    default = OmpProvider(**omp_cfg)
    routes = {}
    http = cfg.get("openai")
    if http:
        http = dict(http)
        prefixes = http.pop("prefixes", [])
        direct = OpenAICompatProvider(**http)
        routes = {p: direct for p in prefixes}
    return ProviderRouter(default, routes)
