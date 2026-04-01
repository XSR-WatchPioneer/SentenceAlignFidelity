"""Validation and retry helpers for YAML-based translation output."""

from __future__ import annotations

import asyncio
import inspect
import re
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Optional

from .sentence_payload import SentencePayloadCodec, SentencePayloadItem
from .stats_logger import BatchStats, StatsLogger, log_validation_failure


_ITEM_START_RE = re.compile(r"^-\s+id\s*:")


@dataclass
class ValidationResult:
    """Validation result for one translation response."""

    passed: bool
    errors: list[str]
    input_sentence_count: int
    output_sentence_count: int


@dataclass
class StreamingParseResult:
    """Incremental parser state for streamed YAML translation output."""

    payload_codec: SentencePayloadCodec
    expected_items: list[SentencePayloadItem]
    parsed_items: list[SentencePayloadItem] = field(default_factory=list)
    raw_sentence_count: int = 0
    buffer: str = ""
    errors: list[str] = field(default_factory=list)
    pending_lines: list[str] = field(default_factory=list)
    saw_content: bool = False

    def feed(self, chunk: str) -> list[str]:
        """Consume one streamed chunk and return newly completed sentences."""
        if not chunk or self.errors:
            return []

        self.buffer += chunk.replace("\r\n", "\n").replace("\r", "\n")
        completed: list[str] = []

        while not self.errors:
            newline_index = self.buffer.find("\n")
            if newline_index < 0:
                break

            line = self.buffer[: newline_index + 1]
            self.buffer = self.buffer[newline_index + 1 :]
            completed.extend(self._consume_line(line))

        return completed

    def finalize(self) -> ValidationResult:
        """Validate the complete streamed output."""
        if not self.errors and self.buffer:
            self._consume_line(self.buffer)
            self.buffer = ""

        if not self.errors and self.pending_lines:
            item = self._finalize_pending_item()
            if item is not None:
                self.parsed_items.append(item)

        errors = list(self.errors)

        if not self.saw_content and not self.parsed_items:
            errors.append("LLM returned an empty response.")

        if self.raw_sentence_count != len(self.expected_items):
            errors.append(
                "Translated sentence count does not match input count: "
                f"expected={len(self.expected_items)}, actual={self.raw_sentence_count}"
            )

        return ValidationResult(
            passed=len(errors) == 0,
            errors=errors,
            input_sentence_count=len(self.expected_items),
            output_sentence_count=self.raw_sentence_count,
        )

    def build_result_text(self) -> str:
        """Rebuild normalized YAML output from parsed items."""
        return self.payload_codec.serialize_items(self.parsed_items)

    def _consume_line(self, line: str) -> list[str]:
        completed: list[str] = []
        stripped = line.strip()

        if not stripped:
            if self.pending_lines:
                self.pending_lines.append(line)
            return completed

        self.saw_content = True

        if not self.pending_lines:
            if not self._is_item_start(line):
                self.errors.append("LLM output must be a YAML array of items starting with `- id:`.")
                return completed
            self.pending_lines.append(line)
            return completed

        if self._is_item_start(line):
            item = self._finalize_pending_item()
            if item is None:
                return completed
            self.parsed_items.append(item)
            completed.append(item.text)
            self.pending_lines = [line]
            return completed

        self.pending_lines.append(line)
        return completed

    def _finalize_pending_item(self) -> Optional[SentencePayloadItem]:
        if self.raw_sentence_count >= len(self.expected_items):
            self.errors.append(
                "Translated sentence count exceeds the input count: "
                f"expected={len(self.expected_items)}, actual={self.raw_sentence_count + 1}"
            )
            return None

        try:
            item = self.payload_codec.parse_stream_item(
                "".join(self.pending_lines).rstrip("\n"),
                normalize_text=True,
                require_non_empty_text=True,
            )
        except ValueError as exc:
            self.errors.append(str(exc))
            return None
        finally:
            self.pending_lines = []

        expected_id = self.expected_items[self.raw_sentence_count].id
        if item.id != expected_id:
            self.errors.append(
                "Translated YAML item id does not match the input order: "
                f"expected={expected_id}, actual={item.id}"
            )
            return None

        self.raw_sentence_count += 1
        return item

    def _is_item_start(self, line: str) -> bool:
        return bool(_ITEM_START_RE.match(line))


def validate_translation(
    input_text: str,
    output_text: str,
    payload_codec: SentencePayloadCodec,
) -> ValidationResult:
    """Validate a complete non-streaming translation response."""
    expected_items = payload_codec.parse_items(
        input_text,
        normalize_text=False,
        require_non_empty_text=True,
    )
    parser = StreamingParseResult(
        payload_codec=payload_codec,
        expected_items=expected_items,
    )
    parser.feed(output_text)
    return parser.finalize()


async def execute_with_retry(
    translate_func: Callable[[], Awaitable[tuple[str, int, int]]],
    input_text: str,
    payload_codec: SentencePayloadCodec,
    max_retries: int = 3,
    retry_delay: float = 2.0,
    backoff_factor: float = 2.0,
    logger: Optional[StatsLogger] = None,
    batch_id: str = "",
    chapter_id: str = "",
    model: str = "",
    llm_messages: Optional[list[dict[str, str]]] = None,
) -> tuple[str, BatchStats]:
    """Execute a non-streaming translation with retries and validation."""
    stats = BatchStats(chapter_id=chapter_id, batch_id=batch_id, model=model)
    start_time = time.time()
    last_error = ""
    expected_items = payload_codec.parse_items(
        input_text,
        normalize_text=False,
        require_non_empty_text=True,
    )

    for attempt in range(1 + max_retries):
        attempt_number = attempt + 1
        try:
            result, input_tokens, output_tokens = await translate_func()
            stats.input_tokens += input_tokens
            stats.output_tokens += output_tokens
            stats.total_tokens = stats.input_tokens + stats.output_tokens

            parser = StreamingParseResult(
                payload_codec=payload_codec,
                expected_items=expected_items,
            )
            parser.feed(result)
            validation = parser.finalize()
            if validation.passed:
                stats.duration_seconds = time.time() - start_time
                return parser.build_result_text(), stats

            last_error = "; ".join(validation.errors)
            if logger:
                logger.warning(
                    f"Batch {batch_id} validation failed on attempt {attempt_number}: {last_error}"
                )
            _log_validation_failure(
                logger=logger,
                chapter_id=chapter_id,
                batch_id=batch_id,
                attempt=attempt_number,
                model=model,
                input_text=input_text,
                llm_messages=llm_messages,
                llm_response=result,
                failure_reason=last_error,
                validation=validation,
                failure_stage="validation",
            )

            if attempt < max_retries:
                stats.retry_count += 1
                delay = retry_delay * (backoff_factor ** attempt)
                await asyncio.sleep(delay)

        except Exception as exc:
            last_error = str(exc)
            if logger:
                logger.warning(
                    f"Batch {batch_id} failed on attempt {attempt_number}: {last_error}"
                )

            if attempt < max_retries:
                stats.retry_count += 1
                delay = retry_delay * (backoff_factor ** attempt)
                if "rate" in last_error.lower() or "429" in last_error:
                    delay = max(delay, 10.0)
                await asyncio.sleep(delay)

    if logger:
        logger.warning(f"Batch {batch_id} exhausted retries; using degraded output")

    stats.duration_seconds = time.time() - start_time
    stats.degraded = True
    stats.failure_reason = last_error
    degraded_result = _build_degraded_result(input_text)
    return degraded_result, stats


async def execute_stream_with_retry(
    translate_func: Callable[[], AsyncIterator[str]],
    input_text: str,
    payload_codec: SentencePayloadCodec,
    on_sentence: Callable[[str], Any],
    max_retries: int = 3,
    retry_delay: float = 2.0,
    backoff_factor: float = 2.0,
    logger: Optional[StatsLogger] = None,
    batch_id: str = "",
    chapter_id: str = "",
    model: str = "",
    usage_getter: Optional[Callable[[], tuple[int, int]]] = None,
    on_attempt_start: Optional[Callable[[int], Any]] = None,
    on_attempt_success: Optional[Callable[[int], Any]] = None,
    on_attempt_failure: Optional[Callable[[int, str], Any]] = None,
    on_degraded: Optional[Callable[[str], Any]] = None,
    llm_messages: Optional[list[dict[str, str]]] = None,
) -> tuple[str, BatchStats]:
    """Execute a streaming translation with optimistic writes and retries."""
    stats = BatchStats(chapter_id=chapter_id, batch_id=batch_id, model=model)
    start_time = time.time()
    last_error = ""
    expected_items = payload_codec.parse_items(
        input_text,
        normalize_text=False,
        require_non_empty_text=True,
    )

    for attempt in range(1 + max_retries):
        attempt_number = attempt + 1
        parser = StreamingParseResult(
            payload_codec=payload_codec,
            expected_items=expected_items,
        )
        raw_response_parts: list[str] = []
        emitted_sentence_count = 0

        try:
            await _maybe_await(on_attempt_start, attempt_number)
            try:
                async for chunk in translate_func():
                    raw_response_parts.append(chunk)
                    completed_sentences = parser.feed(chunk)
                    for sentence in completed_sentences:
                        await _maybe_await(on_sentence, sentence)
                        emitted_sentence_count += 1

                    if parser.errors:
                        break

                validation = parser.finalize()
            except Exception as exc:
                last_error = str(exc) or exc.__class__.__name__
                if logger:
                    logger.warning(
                        f"Batch {batch_id} stream raised on attempt {attempt_number}: {last_error}"
                    )
                _log_stream_exception_failure(
                    logger=logger,
                    chapter_id=chapter_id,
                    batch_id=batch_id,
                    attempt=attempt_number,
                    model=model,
                    input_text=input_text,
                    llm_messages=llm_messages,
                    llm_response="".join(raw_response_parts),
                    failure_reason=last_error,
                    input_sentence_count=len(expected_items),
                    output_sentence_count=parser.raw_sentence_count,
                    failure_stage="stream_exception",
                )
                await _maybe_await(on_attempt_failure, attempt_number, last_error)
                _record_usage(stats, usage_getter)

                if attempt < max_retries:
                    stats.retry_count += 1
                    delay = retry_delay * (backoff_factor ** attempt)
                    if "rate" in last_error.lower() or "429" in last_error:
                        delay = max(delay, 10.0)
                    await asyncio.sleep(delay)
                continue

            if validation.passed:
                for item in parser.parsed_items[emitted_sentence_count:]:
                    await _maybe_await(on_sentence, item.text)
                    emitted_sentence_count += 1
                await _maybe_await(on_attempt_success, attempt_number)
                _record_usage(stats, usage_getter)
                stats.duration_seconds = time.time() - start_time
                return parser.build_result_text(), stats

            last_error = "; ".join(validation.errors)
            if logger:
                logger.warning(
                    f"Batch {batch_id} stream validation failed on attempt {attempt_number}: {last_error}"
                )
            _log_validation_failure(
                logger=logger,
                chapter_id=chapter_id,
                batch_id=batch_id,
                attempt=attempt_number,
                model=model,
                input_text=input_text,
                llm_messages=llm_messages,
                llm_response="".join(raw_response_parts),
                failure_reason=last_error,
                validation=validation,
                failure_stage="stream_finalize",
            )
            await _maybe_await(on_attempt_failure, attempt_number, last_error)
            _record_usage(stats, usage_getter)

            if attempt < max_retries:
                stats.retry_count += 1
                delay = retry_delay * (backoff_factor ** attempt)
                await asyncio.sleep(delay)
        except Exception:
            raise

    if logger:
        logger.warning(f"Batch {batch_id} exhausted retries; using degraded output")

    stats.duration_seconds = time.time() - start_time
    stats.degraded = True
    stats.failure_reason = last_error

    degraded_result = _build_degraded_result(input_text)
    await _maybe_await(on_degraded, degraded_result)
    return degraded_result, stats


def _build_degraded_result(input_text: str) -> str:
    """Return the original YAML payload for degraded output."""
    return input_text


async def _maybe_await(func: Optional[Callable[..., Any]], *args: Any) -> None:
    """Call a callback that may be sync or async."""
    if func is None:
        return

    result = func(*args)
    if inspect.isawaitable(result):
        await result


def _record_usage(
    stats: BatchStats,
    usage_getter: Optional[Callable[[], tuple[int, int]]],
) -> None:
    """Record token usage for one streaming attempt."""
    if usage_getter is None:
        return

    input_tokens, output_tokens = usage_getter()
    stats.input_tokens += max(0, int(input_tokens or 0))
    stats.output_tokens += max(0, int(output_tokens or 0))
    stats.total_tokens = stats.input_tokens + stats.output_tokens


def _log_validation_failure(
    *,
    logger: Optional[StatsLogger],
    chapter_id: str,
    batch_id: str,
    attempt: int,
    model: str,
    input_text: str,
    llm_messages: Optional[list[dict[str, str]]],
    llm_response: str,
    failure_reason: str,
    validation: ValidationResult,
    failure_stage: str,
) -> None:
    """Persist a validation failure."""
    log_validation_failure(
        logger=logger,
        chapter_id=chapter_id,
        batch_id=batch_id,
        attempt=attempt,
        model=model,
        input_text=input_text,
        messages=llm_messages,
        llm_response=llm_response,
        failure_reason=failure_reason,
        input_sentence_count=validation.input_sentence_count,
        output_sentence_count=validation.output_sentence_count,
        failure_stage=failure_stage,
    )


def _log_stream_exception_failure(
    *,
    logger: Optional[StatsLogger],
    chapter_id: str,
    batch_id: str,
    attempt: int,
    model: str,
    input_text: str,
    llm_messages: Optional[list[dict[str, str]]],
    llm_response: str,
    failure_reason: str,
    input_sentence_count: int,
    output_sentence_count: int,
    failure_stage: str,
) -> None:
    """Persist a streaming exception failure."""
    log_validation_failure(
        logger=logger,
        chapter_id=chapter_id,
        batch_id=batch_id,
        attempt=attempt,
        model=model,
        input_text=input_text,
        messages=llm_messages,
        llm_response=llm_response,
        failure_reason=failure_reason,
        input_sentence_count=input_sentence_count,
        output_sentence_count=output_sentence_count,
        failure_stage=failure_stage,
    )
