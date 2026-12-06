"""Static size of what an owner's ordinary web turn is offered as tool definitions (schemas + the ``act`` description).

Run from the repo root:  PUBLIC_API_MODE=false .venv-rag/bin/python scripts/measure_tool_prompt.py
Counts characters of the JSON the provider receives and an approximate token count (tiktoken when installed, else chars / 2.5: a
rough ratio for this mixed Chinese / English / JSON text; use it only to compare before and after).  Nothing is sent anywhere.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.kernel import loop  # noqa: E402


def tokens(text: str) -> tuple[int, str]:
    try:
        import tiktoken
        return len(tiktoken.get_encoding("cl100k_base").encode(text)), "tiktoken cl100k_base"
    except Exception:  # noqa: BLE001
        return round(len(text) / 2.5), "chars / 2.5 (approximate)"


def measure() -> dict:
    loop.owner_credential_matches = lambda value: bool(value)
    context = SimpleNamespace(identity_credential="x" * 64, tool_scope=None, via="web", unattended=False, inbox=None, skill_block=None)
    schemas = loop._tool_schemas(context)
    per_tool = {s["function"]["name"]: len(json.dumps(s, ensure_ascii=False)) for s in schemas}
    total = len(json.dumps(schemas, ensure_ascii=False))
    count, how = tokens(json.dumps(schemas, ensure_ascii=False))
    return {"tools": len(schemas), "chars": total, "tokens": count, "token_method": how, "per_tool_chars": per_tool}


if __name__ == "__main__":
    result = measure()
    print(json.dumps({k: v for k, v in result.items() if k != "per_tool_chars"}, ensure_ascii=False))
    for name, size in sorted(result["per_tool_chars"].items(), key=lambda item: -item[1]):
        print(f"{size:7d}  {name}")
