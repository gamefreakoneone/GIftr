"""Configuration: .env loading (with stripped key names) and shared clients."""
from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
GIFTS_DIR = DATA_DIR / "gifts"
FRONTEND_DIR = ROOT / "frontend"

# .env keys may have stray whitespace (e.g. "deployment "), so normalise them.
_raw = dotenv_values(ROOT / ".env")
ENV: dict[str, str] = {k.strip(): (v or "").strip().strip('"') for k, v in _raw.items()}
for k, v in ENV.items():
    os.environ.setdefault(k, v)

AXIOMS_API_KEY = ENV.get("AXIOMS_API_KEY", "")
TAVILY_API_KEY = ENV.get("TAVILY", "")
AZURE_ENDPOINT = ENV.get("endpoint", "")
AZURE_KEY = ENV.get("subscription_key", "")
AZURE_MODEL = ENV.get("model_name", "")
AZURE_DEPLOYMENT = ENV.get("deployment", "") or AZURE_MODEL
AZURE_API_VERSION = "2024-12-01-preview"

MCP_TRUTH_URL = "https://mcp.axioms.ai/mcp"
MCP_DEALS_URL = "https://mcp.axioms.ai/mcp/deals"

MERCHANTS: list[dict] = json.loads((ROOT / "config" / "merchants.json").read_text())["merchants"]
PRODUCTS: list[dict] = json.loads((DATA_DIR / "products.json").read_text(encoding="utf-8"))


def today() -> str:
    return date.today().isoformat()


_azure = None


def azure_client():
    global _azure
    if _azure is None:
        from openai import AzureOpenAI

        _azure = AzureOpenAI(
            api_version=AZURE_API_VERSION,
            azure_endpoint=AZURE_ENDPOINT,
            api_key=AZURE_KEY,
        )
    return _azure
