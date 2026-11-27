"""Optional LLM client — NVIDIA free hosted models, OpenAI-compatible API.

This module is the ONLY place the agent talks to a model, and the model is
treated as untrusted: it drafts wording only, it never sees credentials, and
everything it returns is re-validated by the policy engine before use.

* No key configured -> the agent runs fully on deterministic templates
  (see draft.py). Judges need nothing.
* Key configured (``NVIDIA_API_KEY``) -> drafts come from the model, with a
  short timeout and a silent fallback to templates on any error.
* The model used is named in AGENT.md and in ``.env.example``.
"""

from __future__ import annotations

import json
import os
import urllib.request

API_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
DEFAULT_MODEL = os.environ.get("NIGHTCLERK_MODEL", "nvidia/nemotron-3-ultra-550b-a55b")
TIMEOUT_S = 20


def complete(system: str, user: str) -> str:
    """One chat completion. Raises on any failure (caller falls back)."""
    api_key = os.environ.get("NVIDIA_API_KEY")
    if not api_key:
        raise RuntimeError("NVIDIA_API_KEY is not set")
    payload = json.dumps({
        "model": DEFAULT_MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0.2,
        "max_tokens": 300,
    }).encode("utf-8")
    req = urllib.request.Request(
        API_URL,
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]
