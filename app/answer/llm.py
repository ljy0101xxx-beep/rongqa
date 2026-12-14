"""OpenAI 兼容生成接口：DeepSeek 等 /chat/completions 端点。"""

import json
from collections.abc import Iterator
from dataclasses import dataclass

import httpx

from app.config import Settings


class LLMError(RuntimeError):
    pass


LLM_TIMEOUT_SECONDS = 90.0


@dataclass
class StreamChunk:
    text: str = ""
    usage: dict | None = None


def _request(settings: Settings, messages: list[dict[str, str]], stream: bool) -> dict:
    payload = {
        "model": settings.llm_model,
        "messages": messages,
        "temperature": settings.llm_temperature,
        "max_tokens": settings.llm_max_tokens,
        "stream": stream,
    }
    if stream:
        payload["stream_options"] = {"include_usage": True}
    return payload


def _url(settings: Settings) -> str:
    return settings.llm_base_url.rstrip("/") + "/chat/completions"


def complete(messages: list[dict[str, str]], settings: Settings) -> tuple[str, dict | None]:
    try:
        response = httpx.post(
            _url(settings),
            headers={"Authorization": f"Bearer {settings.llm_api_key}"},
            json=_request(settings, messages, stream=False),
            timeout=LLM_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
        content = payload["choices"][0]["message"]["content"]
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise LLMError(f"生成服务响应异常：{exc}") from exc
    if not isinstance(content, str) or not content.strip():
        raise LLMError("生成服务返回了空答案")
    return content, payload.get("usage")


def stream(messages: list[dict[str, str]], settings: Settings) -> Iterator[StreamChunk]:
    try:
        with httpx.stream(
            "POST",
            _url(settings),
            headers={"Authorization": f"Bearer {settings.llm_api_key}"},
            json=_request(settings, messages, stream=True),
            timeout=LLM_TIMEOUT_SECONDS,
        ) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                if not data:
                    continue
                event = json.loads(data)
                choices = event.get("choices") or []
                text = ""
                if choices:
                    delta = choices[0].get("delta") or {}
                    text = delta.get("content") or ""
                if text or event.get("usage"):
                    yield StreamChunk(text=text, usage=event.get("usage"))
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise LLMError(f"生成服务流式响应异常：{exc}") from exc
