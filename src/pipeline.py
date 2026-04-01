"""Batch production and streaming write pipeline."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, Union

from .assembler import extract_translated_sentences
from .chapter_scheduler import (
    BatchTask,
    ChapterTask,
    IncrementalBatchBuilder,
    TaskStatus,
    create_chapter_tasks,
)
from .config import AppConfig
from .markdown_parser import DocumentAST, DocumentElement
from .sentence_payload import (
    SentencePayloadCodec,
    build_payload_preview,
    is_non_text_element,
)
from .sentence_splitter import split_element_sentences
from .stats_logger import BatchStats, StatsLogger
from .translation_executor import TranslationExecutor


_SENTINEL = object()


@dataclass(frozen=True)
class SentenceRenderSlot:
    """Placeholder for one translated sentence inside the render plan."""

    original_sentence: str


RenderFragment = Union[str, SentenceRenderSlot]


@dataclass(frozen=True)
class BatchRenderPlan:
    """Static and dynamic fragments used to render a batch output."""

    fragments: list[RenderFragment]
    sentence_count: int


@dataclass
class ChapterFileWriter:
    """Incremental file writer with per-batch rollback support."""

    file_path: Path
    _offset: int = 0
    _checkpoints: list[int] = field(default_factory=list)

    def init(self) -> None:
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.file_path.write_text("", encoding="utf-8")
        self._offset = 0
        self._checkpoints.clear()

    @property
    def has_content(self) -> bool:
        return self._offset > 0

    def begin_batch(self) -> None:
        self._checkpoints.append(self._offset)

    def append_fragment(self, text: str) -> None:
        if not text:
            return

        with open(self.file_path, "a", encoding="utf-8") as file_obj:
            file_obj.write(text)
        self._offset = self.file_path.stat().st_size

    def commit_batch(self) -> None:
        if self._checkpoints:
            self._checkpoints.pop()

    def rollback_batch(self) -> None:
        target_offset = self._checkpoints.pop() if self._checkpoints else 0
        with open(self.file_path, "r+b") as file_obj:
            file_obj.truncate(target_offset)
        self._offset = target_offset

    def write_batch(self, text: str) -> None:
        self.begin_batch()
        self.append_fragment(text + "\n")
        self.commit_batch()

    def rollback(self) -> None:
        self.rollback_batch()


@dataclass
class IncrementalBatchRenderer:
    """Render one batch sentence by sentence while preserving layout."""

    plan: BatchRenderPlan
    _cursor: int = 0
    _rendered_sentences: int = 0

    def flush_static_fragments(self) -> str:
        parts: list[str] = []
        while self._cursor < len(self.plan.fragments):
            fragment = self.plan.fragments[self._cursor]
            if isinstance(fragment, SentenceRenderSlot):
                break
            parts.append(fragment)
            self._cursor += 1
        return "".join(parts)

    def render_sentence(self, translated_sentence: str) -> str:
        if self._cursor >= len(self.plan.fragments):
            raise ValueError("Rendered more translated sentences than expected.")

        fragment = self.plan.fragments[self._cursor]
        if not isinstance(fragment, SentenceRenderSlot):
            raise ValueError("Render plan is out of sync with translated sentence writes.")

        self._cursor += 1
        self._rendered_sentences += 1

        parts = [f"{fragment.original_sentence}\n{translated_sentence}"]
        trailing_static = self.flush_static_fragments()
        if trailing_static:
            parts.append(trailing_static)
        return "".join(parts)

    def finish(self) -> str:
        if self._rendered_sentences != self.plan.sentence_count:
            raise ValueError("Rendered sentence count does not match the expected count.")
        return self.flush_static_fragments()


@dataclass
class ChapterBatchStreamSink:
    """Write one batch optimistically while the stream is being parsed."""

    writer: ChapterFileWriter
    task: ChapterTask
    batch: BatchTask
    _renderer: Optional[IncrementalBatchRenderer] = None

    def __post_init__(self) -> None:
        self.plan = _build_batch_render_plan(self.task, self.batch)
        self.degraded_text = _render_degraded_batch(self.task, self.batch)

    def start_attempt(self, _attempt_number: int) -> None:
        self._renderer = IncrementalBatchRenderer(self.plan)
        self.writer.begin_batch()

        if self.writer.has_content:
            self.writer.append_fragment("\n\n")

        self.writer.append_fragment(self._renderer.flush_static_fragments())

    def write_sentence(self, translated_sentence: str) -> None:
        if self._renderer is None:
            raise ValueError("Stream sink has not started a write attempt.")
        self.writer.append_fragment(self._renderer.render_sentence(translated_sentence))

    def commit_attempt(self, _attempt_number: int) -> None:
        if self._renderer is None:
            raise ValueError("Stream sink has not started a write attempt.")
        self.writer.append_fragment(self._renderer.finish())
        self.writer.commit_batch()
        self._renderer = None

    def rollback_attempt(self, _attempt_number: int, _reason: str) -> None:
        self.writer.rollback_batch()
        self._renderer = None

    def write_degraded(self, _result_text: str) -> None:
        self.writer.begin_batch()
        if self.writer.has_content:
            self.writer.append_fragment("\n\n")
        self.writer.append_fragment(self.degraded_text)
        self.writer.commit_batch()
        self._renderer = None


async def produce_batches(
    ast: DocumentAST,
    queue: asyncio.Queue,
    llm_split_func: Callable[[str], Awaitable[list[str] | Any]],
    config: AppConfig,
    payload_codec: SentencePayloadCodec,
    log: StatsLogger,
) -> list[ChapterTask]:
    """Split the AST and enqueue translation batches."""
    chapter_tasks = create_chapter_tasks(ast)
    split_semaphore = asyncio.Semaphore(config.sentence_split.max_parallel_splits)
    chapter_split_tasks: list[tuple[ChapterTask, list[tuple[DocumentElement, asyncio.Task]]]] = []

    for task in chapter_tasks:
        elem_tasks: list[tuple[DocumentElement, asyncio.Task]] = []
        for elem in task.elements:
            split_task = asyncio.create_task(
                split_element_sentences(
                    element=elem,
                    llm_split_func=llm_split_func,
                    semaphore=split_semaphore,
                    max_retries=config.sentence_split.split_max_retries,
                    min_word_count=config.sentence_split.min_word_count,
                    logger_inst=log,
                )
            )
            elem_tasks.append((elem, split_task))
        chapter_split_tasks.append((task, elem_tasks))

    for task, elem_tasks in chapter_split_tasks:
        log.info(f"[produce] splitting chapter: {task.chapter_title}")

        builder = IncrementalBatchBuilder(
            chapter_id=task.chapter_id,
            payload_codec=payload_codec,
            batch_word_limit=config.parallel.batch_word_limit,
        )

        for element_index, (_elem, split_task) in enumerate(elem_tasks):
            await split_task
            batch = builder.add_element(element_index, task.elements[element_index])
            if batch is not None:
                task.batches.append(batch)
                await queue.put((task, batch))
                log.info(f"[produce] queued batch {batch.batch_id}")

        last_batch = builder.flush()
        if last_batch is not None:
            task.batches.append(last_batch)
            await queue.put((task, last_batch))
            log.info(f"[produce] queued batch {last_batch.batch_id}")

        preview = build_payload_preview(task.elements, payload_codec)
        task.payload_preview = preview if preview.items else None
        log.info(f"[produce] chapter {task.chapter_title} -> {len(task.batches)} batches")

    await queue.put(_SENTINEL)
    log.info("[produce] finished queueing batches")
    return chapter_tasks


def _build_batch_render_plan(task: ChapterTask, batch: BatchTask) -> BatchRenderPlan:
    """Build the render plan for one batch."""
    elements = task.elements[batch.start_element_index:batch.end_element_index]
    fragments: list[RenderFragment] = []
    sentence_count = 0

    for element_index, elem in enumerate(elements):
        if element_index > 0:
            fragments.append("\n\n")

        if is_non_text_element(elem):
            fragments.append(elem.source_text)
            continue

        for sentence_index, original_sentence in enumerate(elem.sentences):
            if sentence_index > 0:
                fragments.append("\n")
            fragments.append(SentenceRenderSlot(original_sentence=original_sentence))
            sentence_count += 1

    return BatchRenderPlan(fragments=fragments, sentence_count=sentence_count)


def _render_batch_from_sentences(
    plan: BatchRenderPlan,
    translated_sentences: list[str],
) -> str:
    """Render a completed batch from translated sentences."""
    renderer = IncrementalBatchRenderer(plan)
    parts = [renderer.flush_static_fragments()]
    for translated_sentence in translated_sentences:
        parts.append(renderer.render_sentence(translated_sentence))
    if translated_sentences:
        parts.append(renderer.finish())
    return "".join(parts)


def _render_degraded_batch(task: ChapterTask, batch: BatchTask) -> str:
    """Render the source text directly for a degraded batch."""
    elements = task.elements[batch.start_element_index:batch.end_element_index]
    return _render_elements(elements)


def _render_elements(elements: list[DocumentElement]) -> str:
    """Render a list of document elements back into Markdown."""
    return "\n\n".join(elem.source_text for elem in elements)


def _assemble_batch_result(
    task: ChapterTask,
    batch: BatchTask,
    payload_codec: SentencePayloadCodec,
) -> str:
    """Convert one batch result payload into bilingual Markdown."""
    if not batch.result:
        return ""

    if batch.status == TaskStatus.DEGRADED:
        return _render_degraded_batch(task, batch)

    translated_sentences = extract_translated_sentences(batch.result, payload_codec)
    plan = _build_batch_render_plan(task, batch)
    return _render_batch_from_sentences(plan, translated_sentences)


async def consume_batches(
    queue: asyncio.Queue,
    executor: TranslationExecutor,
    chapter_dir: Path,
    max_parallel_chapters: int,
    log: StatsLogger,
) -> None:
    """Consume queued batches, translate them, and write outputs."""
    chapter_semaphore = asyncio.Semaphore(max_parallel_chapters)
    writers: dict[str, ChapterFileWriter] = {}
    locks: dict[str, asyncio.Lock] = {}
    chapter_consume_tasks: dict[str, list[asyncio.Task]] = {}

    async def _translate_and_write(task: ChapterTask, batch: BatchTask) -> None:
        chapter_id = task.chapter_id
        writer = writers[chapter_id]
        sink = ChapterBatchStreamSink(writer=writer, task=task, batch=batch)

        async with chapter_semaphore:
            try:
                stats = await executor.execute_batch(batch, stream_sink=sink)
            except Exception as exc:
                failure_reason = str(exc) or exc.__class__.__name__
                log.warning(
                    f"[consume] batch {batch.batch_id} execution/write path raised unexpectedly; "
                    f"falling back to source text: {failure_reason}"
                )

                try:
                    sink.rollback_attempt(0, failure_reason)
                except Exception as rollback_exc:
                    log.warning(
                        f"[consume] rollback failed for {batch.batch_id}: "
                        f"{str(rollback_exc) or rollback_exc.__class__.__name__}"
                    )

                try:
                    sink.write_degraded(batch.input_text)
                except Exception as degraded_exc:
                    failure_reason = (
                        f"{failure_reason}; degraded write failed: "
                        f"{str(degraded_exc) or degraded_exc.__class__.__name__}"
                    )
                    log.warning(
                        f"[consume] degraded write failed for {batch.batch_id}: "
                        f"{str(degraded_exc) or degraded_exc.__class__.__name__}"
                    )

                batch.result = batch.input_text
                batch.status = TaskStatus.DEGRADED
                batch.error = failure_reason
                stats = BatchStats(
                    chapter_id=batch.chapter_id,
                    batch_id=batch.batch_id,
                    model=executor.config.llm.model,
                    degraded=True,
                    failure_reason=failure_reason,
                )
                executor.logger.log_batch(stats)

            log.info(
                f"[consume] completed {batch.batch_id}"
                f"{' (degraded)' if stats.degraded else ''}"
            )

    while True:
        item = await queue.get()

        if item is _SENTINEL:
            all_tasks: list[asyncio.Task] = []
            for tasks in chapter_consume_tasks.values():
                all_tasks.extend(tasks)
            if all_tasks:
                await asyncio.gather(*all_tasks)
            queue.task_done()
            log.info("[consume] finished writing all batches")
            break

        chapter_task, batch = item
        chapter_id = chapter_task.chapter_id

        if chapter_id not in writers:
            writer = ChapterFileWriter(file_path=chapter_dir / f"{chapter_id}_translated.md")
            writer.init()
            writers[chapter_id] = writer
            locks[chapter_id] = asyncio.Lock()
            chapter_consume_tasks[chapter_id] = []

        async def _sequential_translate(
            _task: ChapterTask,
            _batch: BatchTask,
            _lock: asyncio.Lock,
        ) -> None:
            async with _lock:
                await _translate_and_write(_task, _batch)

        consume_task = asyncio.create_task(
            _sequential_translate(chapter_task, batch, locks[chapter_id])
        )
        chapter_consume_tasks[chapter_id].append(consume_task)
        queue.task_done()


async def run_pipeline(
    ast: DocumentAST,
    llm_split_func: Callable[[str], Awaitable[list[str] | Any]],
    executor: TranslationExecutor,
    config: AppConfig,
    payload_codec: SentencePayloadCodec,
    chapter_dir: Path,
    log: StatsLogger,
) -> list[ChapterTask]:
    """Run the split, translate, and write pipeline."""
    queue: asyncio.Queue = asyncio.Queue()
    chapter_tasks_holder: list[ChapterTask] = []

    async def _produce() -> None:
        tasks = await produce_batches(
            ast,
            queue,
            llm_split_func,
            config,
            payload_codec,
            log,
        )
        chapter_tasks_holder.extend(tasks)

    async def _consume() -> None:
        await consume_batches(
            queue=queue,
            executor=executor,
            chapter_dir=chapter_dir,
            max_parallel_chapters=config.parallel.max_parallel_chapters,
            log=log,
        )

    await asyncio.gather(_produce(), _consume())

    for task in chapter_tasks_holder:
        result_file = chapter_dir / f"{task.chapter_id}_translated.md"
        if result_file.exists():
            task.result_text = result_file.read_text(encoding="utf-8")
        else:
            task.result_text = _render_elements(task.elements)
            result_file.write_text(task.result_text, encoding="utf-8")

        if not task.batches:
            task.status = TaskStatus.COMPLETED
            continue

        any_failed = any(batch.status == TaskStatus.FAILED for batch in task.batches)
        any_degraded = any(batch.status == TaskStatus.DEGRADED for batch in task.batches)
        if any_failed:
            task.status = TaskStatus.FAILED
        elif any_degraded:
            task.status = TaskStatus.DEGRADED
        else:
            task.status = TaskStatus.COMPLETED

    log.stats.total_chapters = len(chapter_tasks_holder)
    log.stats.total_batches = sum(len(task.batches) for task in chapter_tasks_holder)
    return chapter_tasks_holder
