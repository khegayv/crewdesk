"""Headless OMP as the model runtime (`omp -p --mode json`).

The system prompt goes through a temp file (`--system-prompt <path>` reads the file), the card
through stdin, so neither hits the Windows command-line limit. Usage and cost come from the
assistant `message_end` events; a tool loop yields several, all are summed.

Prompt cache: every crewdesk wake-up is one call with a unique card, and OMP places its cache breakpoint
at the end of the request, so nothing is ever read back. OMP's default (`auto`, a 1-hour write) then bills
the whole prompt at 2x input; `short` at 1.25x; `none` at 1x. Measured on Opus 5.5, 5.3k-token prompt:
$0.043 / $0.027 / $0.021 per call. The provider passes `providers.cacheRetention` as a per-run overlay,
so the user's own OMP settings stay untouched.
"""
from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import tempfile

from ..schema import LLMRequest, LLMResponse, Usage
from . import ProviderError

QUIET = ["--no-session", "--no-skills", "--no-rules", "--no-context-files", "--no-extensions",
         "--no-lsp", "--no-title", "--offline"]


class OmpProvider:
    def __init__(self, bin: str = "omp", thinking: str = "off", timeout_s: int = 900,
                 max_cost_usd: float = 0.0, cache_retention: str = "none"):
        self.bin = shutil.which(bin) or bin
        self.thinking = thinking
        self.timeout_s = timeout_s
        self.max_cost_usd = max_cost_usd
        self.overlay = ""
        if cache_retention:
            fd, self.overlay = tempfile.mkstemp(prefix="crewdesk-omp-", suffix=".yml")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(f"providers:\n  cacheRetention: {cache_retention}\n")
            atexit.register(os.unlink, self.overlay)

    def command(self, req: LLMRequest, system_path: str) -> list[str]:
        cmd = [self.bin, "-p", "--mode", "json", "--model", req.model, "--system-prompt", system_path,
               "--thinking", req.thinking or self.thinking, *QUIET, "--no-tools"]
        if req.tools:
            cmd += ["--tools", ",".join(req.tools)]
        if req.cwd:
            cmd += ["--cwd", req.cwd]
        if self.max_cost_usd:
            cmd += ["--max-cost", str(self.max_cost_usd)]
        if self.overlay:
            cmd += ["--config", self.overlay]
        return cmd

    def complete(self, req: LLMRequest) -> LLMResponse:
        fd, system_path = tempfile.mkstemp(prefix="crewdesk-", suffix=".md")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(req.system)
            proc = subprocess.run(self.command(req, system_path), input=req.user, capture_output=True,
                                  text=True, encoding="utf-8", timeout=self.timeout_s)
        except subprocess.TimeoutExpired as e:
            raise ProviderError(f"omp timed out after {self.timeout_s}s") from e
        finally:
            os.unlink(system_path)
        usage, text, model, error = Usage(), "", req.model, ""
        for line in proc.stdout.splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            msg = ev.get("message") or {}
            if ev.get("type") != "message_end" or msg.get("role") != "assistant":
                continue
            u = msg.get("usage") or {}
            usage.input += u.get("input", 0)
            usage.cached += u.get("cacheRead", 0)
            usage.cache_write += u.get("cacheWrite", 0)
            usage.output += u.get("output", 0)
            usage.cost += (u.get("cost") or {}).get("total", 0.0)
            model = f"{msg.get('provider', '')}/{msg.get('model', '')}".strip("/") or model
            error = msg.get("errorMessage") or error
            blocks = [b.get("text", "") for b in msg.get("content") or [] if b.get("type") == "text"]
            if blocks:
                text = "".join(blocks)
        if proc.returncode != 0 or error or not text:
            raise ProviderError(f"omp exit {proc.returncode}: {error or proc.stderr.strip()[-500:]}")
        return LLMResponse(text=text, usage=usage, model=model)
