"""Moteurs LLM interchangeables : cloud (Anthropic) et local (Ollama)."""
import json
from dataclasses import dataclass
from typing import AsyncIterator

import httpx

from . import config


class ProviderError(Exception):
    pass


def system_prompt(history: list[dict]) -> str:
    """Prompt de base + date + ce que Marc sait de Patrick (mémoire locale)."""
    from . import memory
    last = next((m.get("content", "") for m in reversed(history) if m.get("role") == "user"), "")
    try:
        return config.SYSTEM_PROMPT + "\n" + memory.prompt_block(last)
    except Exception:
        return config.SYSTEM_PROMPT


async def stream_cloud(history: list[dict]) -> AsyncIterator[str]:
    if not config.ANTHROPIC_API_KEY:
        raise ProviderError("Aucune clé ANTHROPIC_API_KEY")
    from anthropic import AsyncAnthropic

    client = AsyncAnthropic(api_key=config.ANTHROPIC_API_KEY)
    try:
        async with client.messages.stream(
            model=config.CLOUD_MODEL,
            max_tokens=1024,
            system=system_prompt(history),
            messages=history,
        ) as stream:
            async for text in stream.text_stream:
                yield text
    except Exception as e:  # réseau, quota, clé invalide...
        raise ProviderError(f"Cloud indisponible : {e}") from e


async def preload_local() -> None:
    """Demande à Ollama de charger le modèle maintenant (silencieux si Ollama est absent)."""
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=3)) as http:
            await http.post(f"{config.OLLAMA_URL}/api/generate",
                            json={"model": config.LOCAL_MODEL, "keep_alive": "30m"})
    except Exception:
        pass


async def stream_openai(history: list[dict]) -> AsyncIterator[str]:
    if not config.OPENAI_API_KEY:
        raise ProviderError("Aucune clé OPENAI_API_KEY")
    from openai import AsyncOpenAI

    client = AsyncOpenAI(api_key=config.OPENAI_API_KEY, timeout=30)
    try:
        stream = await client.chat.completions.create(
            model=config.OPENAI_MODEL,
            max_tokens=1024,
            stream=True,
            messages=[{"role": "system", "content": system_prompt(history)}, *history],
        )
        async for chunk in stream:
            if chunk.choices and (text := chunk.choices[0].delta.content):
                yield text
    except Exception as e:
        raise ProviderError(f"OpenAI indisponible : {e}") from e


@dataclass
class ToolCall:
    name: str
    arguments: dict


async def stream_local(history: list[dict], tools: list[dict] | None = None) -> AsyncIterator[str | ToolCall]:
    """Flux Ollama : du texte (str) et, si le modèle décide d'agir, des ToolCall."""
    payload = {
        "model": config.LOCAL_MODEL,
        "stream": True,
        "options": {"num_predict": 200, "temperature": 0.4 if tools else 0.6},   # réponses courtes = moins d'attente
        "keep_alive": "30m",   # garde le modèle en RAM : évite ~5 s de chargement à chaque réveil
        "messages": [{"role": "system", "content": system_prompt(history)}, *history],
    }
    if tools:
        payload["tools"] = tools
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=3)) as http:
            async with http.stream("POST", f"{config.OLLAMA_URL}/api/chat", json=payload) as r:
                if r.status_code == 404:
                    raise ProviderError(
                        f"Modèle local absent : ollama pull {config.LOCAL_MODEL}"
                    )
                r.raise_for_status()
                async for line in r.aiter_lines():
                    if not line:
                        continue
                    chunk = json.loads(line)
                    msg = chunk.get("message", {})
                    if text := msg.get("content"):
                        yield text
                    for tc in msg.get("tool_calls") or []:
                        fn = tc.get("function", {})
                        args = fn.get("arguments") or {}
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except json.JSONDecodeError:
                                args = {}
                        yield ToolCall(fn.get("name", ""), args)
                    if chunk.get("done"):
                        break
    except httpx.ConnectError as e:
        raise ProviderError("Ollama ne répond pas (http://127.0.0.1:11434)") from e
    except httpx.HTTPError as e:
        raise ProviderError(f"Local indisponible : {e}") from e


async def stream_demo(history: list[dict]) -> AsyncIterator[str]:
    """Moteur factice pour tester la voix et l'interface sans clé ni Ollama (MARC_MODE=demo)."""
    import asyncio
    text = ("Bonjour Patrick, je suis Marc et je t'entends bien. "
            "Dis-moi ce que tu veux que je fasse. Je peux aussi te proposer ta journée.")
    for word in text.split(" "):
        await asyncio.sleep(0.04)
        yield word + " "


def plan() -> list[str]:
    """Ordre d'essai des moteurs selon MARC_MODE."""
    if config.MODE == "demo":
        return ["demo"]
    clouds = (["openai"] if config.OPENAI_API_KEY else []) + (["cloud"] if config.ANTHROPIC_API_KEY else [])
    if config.MODE == "cloud":
        return clouds or ["cloud"]
    if config.MODE == "local":
        return ["local"]
    return clouds + ["local"]   # cloud d'abord, Ollama en repli


def _plain(history: list[dict]) -> list[dict]:
    """Historique sans messages d'outils : les moteurs cloud (texte seul pour l'instant) n'en veulent pas."""
    return [{"role": m["role"], "content": m["content"]} for m in history
            if m["role"] in ("user", "assistant") and m.get("content")]


def supports_tools(name: str) -> bool:
    return name == "local"


def stream(name: str, history: list[dict], tools: list[dict] | None = None) -> AsyncIterator[str | ToolCall]:
    if name == "local":
        return stream_local(history, tools)
    fn = {"demo": stream_demo, "openai": stream_openai, "cloud": stream_cloud}[name]
    return fn(_plain(history))
