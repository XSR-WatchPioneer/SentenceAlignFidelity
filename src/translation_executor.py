"""Execute translation batches through the configured LLM."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from .chapter_scheduler import BatchTask, ChapterTask, TaskStatus
from .config import AppConfig
from .llm_client import LLMClient
from .sentence_payload import SentencePayloadCodec
from .stats_logger import BatchStats, StatsLogger
from .translation_context import TranslationContextManager
from .validator import execute_stream_with_retry, execute_with_retry


class TranslationExecutor:
    """Translate one batch or chapter at a time."""

    def __init__(
        self,
        llm_client: LLMClient,
        context_manager: TranslationContextManager,
        config: AppConfig,
        payload_codec: SentencePayloadCodec,
        logger: StatsLogger,
    ) -> None:
        self.llm = llm_client
        self.ctx_manager = context_manager
        self.config = config
        self.payload_codec = payload_codec
        self.logger = logger

    async def execute_batch(
        self,
        batch: BatchTask,
        stream_sink: Optional[Any] = None,
    ) -> BatchStats:
        """Translate one batch with retries and optional optimistic streaming writes."""
        batch.status = TaskStatus.RUNNING
        messages = self.ctx_manager.build_messages(batch.chapter_id, batch.input_text)

        if stream_sink is None:

            async def do_translate() -> tuple[str, int, int]:
                return await self.llm.call(messages)

            result, stats = await execute_with_retry(
                translate_func=do_translate,
                input_text=batch.input_text,
                payload_codec=self.payload_codec,
                max_retries=self.config.retry.max_retries,
                retry_delay=self.config.retry.retry_delay,
                backoff_factor=self.config.retry.backoff_factor,
                logger=self.logger,
                batch_id=batch.batch_id,
                chapter_id=batch.chapter_id,
                model=self.config.llm.model,
                llm_messages=messages,
            )
        else:
            self.logger.info(
                f"[translate] batch {batch.batch_id} entering streaming retry loop "
                f"(max_retries={self.config.retry.max_retries})"
            )
            attempt_usage = {"input_tokens": 0, "output_tokens": 0}

            def on_usage(input_tokens: int, output_tokens: int) -> None:
                attempt_usage["input_tokens"] = max(attempt_usage["input_tokens"], input_tokens)
                attempt_usage["output_tokens"] = max(
                    attempt_usage["output_tokens"],
                    output_tokens,
                )

            def do_translate_stream():
                attempt_usage["input_tokens"] = 0
                attempt_usage["output_tokens"] = 0
                try:
                    return self.llm.call_stream(messages, on_usage=on_usage)
                except TypeError as exc:
                    if "on_usage" not in str(exc):
                        raise
                    return self.llm.call_stream(messages)

            result, stats = await execute_stream_with_retry(
                translate_func=do_translate_stream,
                input_text=batch.input_text,
                payload_codec=self.payload_codec,
                on_sentence=stream_sink.write_sentence,
                max_retries=self.config.retry.max_retries,
                retry_delay=self.config.retry.retry_delay,
                backoff_factor=self.config.retry.backoff_factor,
                logger=self.logger,
                batch_id=batch.batch_id,
                chapter_id=batch.chapter_id,
                model=self.config.llm.model,
                usage_getter=lambda: (
                    attempt_usage["input_tokens"],
                    attempt_usage["output_tokens"],
                ),
                on_attempt_start=stream_sink.start_attempt,
                on_attempt_success=stream_sink.commit_attempt,
                on_attempt_failure=stream_sink.rollback_attempt,
                on_degraded=stream_sink.write_degraded,
                llm_messages=messages,
            )
            self.logger.info(
                f"[translate] batch {batch.batch_id} finished streaming retry loop "
                f"(retries={stats.retry_count}, degraded={stats.degraded})"
            )

        batch.result = result
        batch.status = TaskStatus.DEGRADED if stats.degraded else TaskStatus.COMPLETED

        if not stats.degraded:
            self.ctx_manager.update_history(batch.chapter_id, batch.input_text, result)

        self.logger.log_batch(stats)
        return stats

    async def execute_chapter(self, chapter: ChapterTask) -> list[BatchStats]:
        """Translate all batches inside one chapter sequentially."""
        chapter.status = TaskStatus.RUNNING
        self.logger.info(
            f"Executing chapter {chapter.chapter_title} with {len(chapter.batches)} batches"
        )

        all_stats: list[BatchStats] = []
        for batch in chapter.batches:
            stats = await self.execute_batch(batch)
            all_stats.append(stats)

        chapter.result_text = "\n".join(batch.result for batch in chapter.batches if batch.result)

        any_failed = any(batch.status == TaskStatus.FAILED for batch in chapter.batches)
        any_degraded = any(batch.status == TaskStatus.DEGRADED for batch in chapter.batches)
        if any_failed:
            chapter.status = TaskStatus.FAILED
        elif any_degraded:
            chapter.status = TaskStatus.DEGRADED
        else:
            chapter.status = TaskStatus.COMPLETED

        self.logger.info(f"Finished chapter {chapter.chapter_title} with status {chapter.status.value}")
        return all_stats

    async def execute_all_chapters(
        self,
        chapters: list[ChapterTask],
        max_parallel: int = 3,
    ) -> list[list[BatchStats]]:
        """Translate multiple chapters concurrently."""
        semaphore = asyncio.Semaphore(max_parallel)
        results: list[list[BatchStats]] = [[] for _ in chapters]

        async def _limited_execute(idx: int, chapter: ChapterTask) -> None:
            async with semaphore:
                stats = await self.execute_chapter(chapter)
                results[idx] = stats

        tasks = [_limited_execute(idx, chapter) for idx, chapter in enumerate(chapters)]
        await asyncio.gather(*tasks)
        return results
