"""Batch scheduling for chapter translation."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from .markdown_parser import DocumentAST, DocumentElement, ElementType
from .sentence_payload import (
    PayloadPreview,
    SentencePayloadCodec,
    SentencePayloadItem,
    build_payload_preview,
    is_non_text_element,
)


class TaskStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    DEGRADED = "degraded"


@dataclass
class BatchTask:
    """One translation batch inside a chapter."""

    batch_id: str
    chapter_id: str
    input_text: str
    start_element_index: int
    end_element_index: int
    payload_items: list[SentencePayloadItem] = field(default_factory=list)
    status: TaskStatus = TaskStatus.PENDING
    result: str = ""
    error: str = ""


@dataclass
class ChapterTask:
    """Translation work for one chapter."""

    chapter_id: str
    chapter_title: str
    elements: list[DocumentElement] = field(default_factory=list)
    payload_preview: Optional[PayloadPreview] = None
    batches: list[BatchTask] = field(default_factory=list)
    status: TaskStatus = TaskStatus.PENDING
    result_text: str = ""


def _create_batch_task(
    chapter_id: str,
    batch_index: int,
    payload_items: list[SentencePayloadItem],
    payload_codec: SentencePayloadCodec,
    start_element_index: int,
    end_element_index: int,
) -> BatchTask:
    """Create one batch task with canonical YAML input."""
    return BatchTask(
        batch_id=f"{chapter_id}_batch_{batch_index:02d}",
        chapter_id=chapter_id,
        input_text=payload_codec.serialize_items(payload_items),
        start_element_index=start_element_index,
        end_element_index=end_element_index,
        payload_items=payload_items,
    )


def create_chapter_tasks(ast: DocumentAST) -> list[ChapterTask]:
    """Split the parsed document into chapter-level tasks."""
    chapters = ast.get_chapters()
    tasks: list[ChapterTask] = []

    for idx, chapter_elements in enumerate(chapters):
        title = ""
        for elem in chapter_elements:
            if elem.type == ElementType.HEADING and elem.heading_level == 1:
                title = elem.source_text.lstrip("#").strip()
                break

        tasks.append(
            ChapterTask(
                chapter_id=f"chapter_{idx + 1:02d}",
                chapter_title=title or f"Chapter {idx + 1}",
                elements=chapter_elements,
            )
        )

    return tasks


def build_chapter_payload_preview(
    task: ChapterTask,
    payload_codec: SentencePayloadCodec,
) -> PayloadPreview:
    """Build a YAML preview for one chapter."""
    preview = build_payload_preview(task.elements, payload_codec)
    task.payload_preview = preview
    return preview


def split_into_batches(
    task: ChapterTask,
    payload_codec: SentencePayloadCodec,
    batch_word_limit: int = 800,
) -> list[BatchTask]:
    """Split one chapter into translation batches."""
    builder = IncrementalBatchBuilder(
        chapter_id=task.chapter_id,
        payload_codec=payload_codec,
        batch_word_limit=batch_word_limit,
    )

    batches: list[BatchTask] = []
    for index, elem in enumerate(task.elements):
        batch = builder.add_element(index, elem)
        if batch is not None:
            batches.append(batch)

    last_batch = builder.flush()
    if last_batch is not None:
        batches.append(last_batch)

    task.batches = batches
    return batches


def _count_words(text: str) -> int:
    """Count words in one source sentence."""
    return len(text.split())


class IncrementalBatchBuilder:
    """Build batches while keeping original element boundaries."""

    def __init__(
        self,
        chapter_id: str,
        payload_codec: SentencePayloadCodec,
        batch_word_limit: int = 800,
    ) -> None:
        self.chapter_id = chapter_id
        self.payload_codec = payload_codec
        self.batch_word_limit = batch_word_limit
        self._buffer_sentences: list[str] = []
        self._buffer_word_count = 0
        self._batch_counter = 0
        self._buffer_start_element_index: Optional[int] = None
        self._buffer_end_element_index = 0
        self._buffer_has_translatable = False

    def add_element(self, element_index: int, element: DocumentElement) -> Optional[BatchTask]:
        """Add one element to the current batch buffer."""
        sentences = [] if is_non_text_element(element) else [
            sentence for sentence in element.sentences if sentence.strip()
        ]
        sentence_word_count = sum(_count_words(sentence) for sentence in sentences)
        is_translatable = bool(sentences)

        if (
            is_translatable
            and self._buffer_has_translatable
            and self._buffer_word_count + sentence_word_count > self.batch_word_limit
        ):
            batch = self._flush_buffer()
        else:
            batch = None

        if self._buffer_start_element_index is None:
            self._buffer_start_element_index = element_index

        self._buffer_end_element_index = element_index + 1
        if is_translatable:
            self._buffer_sentences.extend(sentences)
            self._buffer_word_count += sentence_word_count
            self._buffer_has_translatable = True

        return batch

    def flush(self) -> Optional[BatchTask]:
        """Flush the current buffer if it contains translatable text."""
        if self._buffer_has_translatable:
            return self._flush_buffer()
        return None

    def _flush_buffer(self) -> BatchTask:
        """Create one batch from the current buffer and reset state."""
        self._batch_counter += 1
        payload_items = self.payload_codec.build_items(self._buffer_sentences)
        batch = _create_batch_task(
            self.chapter_id,
            self._batch_counter,
            payload_items,
            self.payload_codec,
            self._buffer_start_element_index or 0,
            self._buffer_end_element_index,
        )
        self._buffer_sentences = []
        self._buffer_word_count = 0
        self._buffer_start_element_index = None
        self._buffer_end_element_index = 0
        self._buffer_has_translatable = False
        return batch
