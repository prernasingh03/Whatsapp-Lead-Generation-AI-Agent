"""Thin client for a local Ollama server (https://ollama.com). Free, runs on your Mac."""
import json

import requests

from .config import Config


class OllamaError(RuntimeError):
    pass


def is_up():
    try:
        r = requests.get(f"{Config.OLLAMA_URL}/api/tags", timeout=3)
        return r.ok
    except requests.RequestException:
        return False


def models():
    try:
        r = requests.get(f"{Config.OLLAMA_URL}/api/tags", timeout=3)
        return [m["name"] for m in r.json().get("models", [])]
    except (requests.RequestException, ValueError):
        return []


def chat(system, user, json_mode=False, temperature=0.4):
    payload = {
        "model": Config.OLLAMA_MODEL,
        "stream": False,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "options": {"temperature": temperature},
    }
    if json_mode:
        payload["format"] = "json"
    try:
        r = requests.post(f"{Config.OLLAMA_URL}/api/chat", json=payload, timeout=Config.OLLAMA_TIMEOUT)
    except requests.RequestException as e:
        raise OllamaError(f"Cannot reach Ollama at {Config.OLLAMA_URL}: {e}") from e
    if r.status_code == 404:
        raise OllamaError(f"Model '{Config.OLLAMA_MODEL}' not found. Run: ollama pull {Config.OLLAMA_MODEL}")
    if not r.ok:
        raise OllamaError(f"Ollama error {r.status_code}: {r.text[:200]}")
    content = r.json().get("message", {}).get("content", "")
    if not json_mode:
        return content.strip()
    try:
        return json.loads(content)
    except ValueError:
        # Small models sometimes wrap JSON in text; pull out the first {...} block.
        start, end = content.find("{"), content.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(content[start : end + 1])
            except ValueError:
                pass
        raise OllamaError(f"Model did not return JSON: {content[:200]}")
