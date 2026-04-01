"""异步LLM客户端封装。"""

from __future__ import annotations

from typing import AsyncIterator, Callable, Optional

from openai import AsyncOpenAI

from .config import AppConfig, LLMConfig


class LLMClient:
    """OpenAI 兼容聊天补全接口的轻量封装。"""

    def __init__(self, config: AppConfig, llm_config: Optional[LLMConfig] = None):
        self.config = config
        target_llm = llm_config if llm_config else config.llm

        kwargs = {
            "api_key": target_llm.api_key,
            "timeout": config.timeout.llm_call,
        }
        if target_llm.base_url:
            kwargs["base_url"] = target_llm.base_url

        self._client = AsyncOpenAI(**kwargs)
        self.model = target_llm.model
        self.temperature = target_llm.temperature

    async def call(
        self,
        messages: list[dict[str, str]],
        temperature: Optional[float] = None,
    ) -> tuple[str, int, int]:
        """执行一次非流式补全并返回文本与 token 用量。"""
        response = await self._client.chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=temperature or self.temperature,
            stream=False,
            extra_body={"enable_thinking": False},
        )

        content = response.choices[0].message.content or ""
        input_tokens = response.usage.prompt_tokens if response.usage else 0
        output_tokens = response.usage.completion_tokens if response.usage else 0
        return content, input_tokens, output_tokens

    async def call_stream(
        self,
        messages: list[dict[str, str]],
        temperature: Optional[float] = None,
        on_usage: Optional[Callable[[int, int], None]] = None,
    ) -> AsyncIterator[str]:
        """执行一次流式补全并逐块返回内容。

        如果服务端支持，最后一个流块会携带用量数据。
        """

        request_kwargs = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature or self.temperature,
            "stream": True,
            "extra_body": {"enable_thinking": False},
        }

        try:
            stream = await self._client.chat.completions.create(
                **request_kwargs,
                stream_options={"include_usage": True},
            )
        except Exception as exc:
            # 部分 OpenAI 兼容后端不接受 stream_options。
            if _is_stream_options_unsupported_error(exc):
                stream = await self._client.chat.completions.create(**request_kwargs)
            else:
                raise

        async for chunk in stream:
            if chunk.usage and on_usage:
                on_usage(
                    chunk.usage.prompt_tokens or 0,
                    chunk.usage.completion_tokens or 0,
                )

            if chunk.choices and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content

    async def close(self):
        """关闭底层异步 HTTP 客户端。"""
        await self._client.close()


def _is_stream_options_unsupported_error(exc: Exception) -> bool:
    """判断后端是否可能拒绝了 stream_options。"""
    message = str(exc).lower()
    return (
        "stream_options" in message
        or "unknown parameter" in message
        or "extra fields not permitted" in message
        or "unexpected keyword argument" in message
    )
