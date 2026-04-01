"""Structured runtime statistics and task logging."""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional


@dataclass
class BatchStats:
    """Snapshot of a single translation batch."""

    chapter_id: str = ""
    batch_id: str = ""
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    duration_seconds: float = 0.0
    retry_count: int = 0
    degraded: bool = False
    failed: bool = False
    failure_reason: str = ""

    def ensure_totals(self) -> None:
        if self.total_tokens <= 0:
            self.total_tokens = self.input_tokens + self.output_tokens


@dataclass
class TaskStats:
    """Aggregated stats for the whole task."""

    task_id: str = ""
    input_file: str = ""
    output_file: str = ""
    model: str = ""
    total_chapters: int = 0
    total_batches: int = 0
    total_api_calls: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_tokens: int = 0
    split_api_calls: int = 0
    split_input_tokens: int = 0
    split_output_tokens: int = 0
    split_total_tokens: int = 0
    translation_api_calls: int = 0
    translation_input_tokens: int = 0
    translation_output_tokens: int = 0
    translation_total_tokens: int = 0
    total_duration_seconds: float = 0.0
    total_retries: int = 0
    total_degraded: int = 0
    total_failed: int = 0
    batch_details: list[BatchStats] = field(default_factory=list)

    def recalculate_totals(self) -> None:
        self.split_total_tokens = self.split_input_tokens + self.split_output_tokens
        self.translation_total_tokens = (
            self.translation_input_tokens + self.translation_output_tokens
        )
        self.total_input_tokens = self.split_input_tokens + self.translation_input_tokens
        self.total_output_tokens = (
            self.split_output_tokens + self.translation_output_tokens
        )
        self.total_tokens = self.total_input_tokens + self.total_output_tokens
        self.total_api_calls = self.split_api_calls + self.translation_api_calls


@dataclass
class ValidationErrorRecord:
    """Structured log entry for one translation validation failure."""

    task_id: str
    chapter_id: str
    batch_id: str
    attempt: int
    model: str
    timestamp: str
    input_text: str
    messages: list[dict[str, str]] = field(default_factory=list)
    llm_response: str = ""
    failure_reason: str = ""
    input_sentence_count: int = 0
    output_sentence_count: int = 0
    failure_stage: str = ""


class StatsLogger:
    """Runtime logger and JSON report writer."""

    def __init__(self, task_id: str, log_dir: Path, level: str = "INFO"):
        self.task_id = task_id
        self.log_dir = log_dir
        self.stats = TaskStats(task_id=task_id)
        self._start_time: Optional[float] = None
        self.validation_errors: list[ValidationErrorRecord] = []
        self.validation_error_path = log_dir / "val_error.json"
        self._validation_error_lock = threading.Lock()

        self.logger = logging.getLogger(f"translator.{task_id}")
        self.logger.setLevel(getattr(logging, level.upper(), logging.INFO))
        self.logger.propagate = False
        for handler in self.logger.handlers[:]:
            handler.close()
            self.logger.removeHandler(handler)

        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(logging.INFO)
        console_handler.setFormatter(
            logging.Formatter("[%(asctime)s] %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
        )
        self.logger.addHandler(console_handler)

        log_file = log_dir / f"{task_id}.log"
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(
            logging.Formatter("[%(asctime)s] %(levelname)-7s [%(name)s] %(message)s")
        )
        self.logger.addHandler(file_handler)

    def start(self) -> None:
        self._start_time = time.time()
        self.logger.info(f"任务 {self.task_id} 已开始")

    def log_split_usage(self, input_tokens: int, output_tokens: int) -> None:
        """Record a sentence-splitting LLM call."""
        self.stats.split_api_calls += 1
        self.stats.split_input_tokens += max(0, int(input_tokens or 0))
        self.stats.split_output_tokens += max(0, int(output_tokens or 0))
        self.stats.recalculate_totals()

    def log_batch(self, batch_stats: BatchStats) -> None:
        """Record one translation batch."""
        batch_stats.ensure_totals()
        self.stats.batch_details.append(batch_stats)

        attempts = 1 + batch_stats.retry_count
        self.stats.translation_api_calls += attempts
        self.stats.translation_input_tokens += batch_stats.input_tokens
        self.stats.translation_output_tokens += batch_stats.output_tokens
        self.stats.total_retries += batch_stats.retry_count

        if batch_stats.degraded:
            self.stats.total_degraded += 1
        if batch_stats.failed:
            self.stats.total_failed += 1

        self.stats.recalculate_totals()

        status = "成功" if not batch_stats.failed else "失败"
        extra = ""
        if batch_stats.retry_count > 0:
            extra += f"（重试次数={batch_stats.retry_count}）"
        if batch_stats.degraded:
            extra += " [已降级]"

        self.logger.info(
            f"  [{status}] 批次 {batch_stats.batch_id} "
            f"耗时={batch_stats.duration_seconds:.1f}秒，"
            f"token={batch_stats.input_tokens}+{batch_stats.output_tokens}"
            f"={batch_stats.total_tokens}{extra}"
        )

    def log_validation_error(self, record: ValidationErrorRecord) -> None:
        """Append and persist validation failure history."""
        with self._validation_error_lock:
            self.validation_errors.append(record)
            with open(self.validation_error_path, "w", encoding="utf-8") as file_obj:
                json.dump(
                    [asdict(item) for item in self.validation_errors],
                    file_obj,
                    ensure_ascii=False,
                    indent=2,
                )

    def finish(self) -> None:
        if self._start_time:
            self.stats.total_duration_seconds = time.time() - self._start_time

        self.stats.recalculate_totals()
        self.logger.info(
            f"任务 {self.task_id} 已完成："
            f"章节数={self.stats.total_chapters}，"
            f"批次数={self.stats.total_batches}，"
            f"API 调用次数={self.stats.total_api_calls}，"
            f"token={self.stats.total_input_tokens}+{self.stats.total_output_tokens}"
            f"={self.stats.total_tokens}，"
            f"分句 token={self.stats.split_input_tokens}+{self.stats.split_output_tokens}"
            f"={self.stats.split_total_tokens}，"
            f"翻译 token={self.stats.translation_input_tokens}+"
            f"{self.stats.translation_output_tokens}={self.stats.translation_total_tokens}，"
            f"总耗时={self.stats.total_duration_seconds:.1f}秒，"
            f"重试次数={self.stats.total_retries}，"
            f"降级批次数={self.stats.total_degraded}，"
            f"失败批次数={self.stats.total_failed}"
        )

        report_path = self.log_dir / f"{self.task_id}_report.json"
        with open(report_path, "w", encoding="utf-8") as file_obj:
            json.dump(asdict(self.stats), file_obj, ensure_ascii=False, indent=2)
        self.logger.info(f"统计报告已保存：{report_path}")

    def info(self, msg: str) -> None:
        self.logger.info(msg)

    def warning(self, msg: str) -> None:
        self.logger.warning(msg)

    def error(self, msg: str) -> None:
        self.logger.error(msg)

    def debug(self, msg: str) -> None:
        self.logger.debug(msg)


def build_validation_error_record(
    *,
    task_id: str,
    chapter_id: str,
    batch_id: str,
    attempt: int,
    model: str,
    input_text: str,
    messages: Optional[list[dict[str, str]]] = None,
    llm_response: str = "",
    failure_reason: str = "",
    input_sentence_count: int = 0,
    output_sentence_count: int = 0,
    failure_stage: str = "",
) -> ValidationErrorRecord:
    """Create a timestamped validation-failure record."""
    return ValidationErrorRecord(
        task_id=task_id,
        chapter_id=chapter_id,
        batch_id=batch_id,
        attempt=attempt,
        model=model,
        timestamp=datetime.now().isoformat(),
        input_text=input_text,
        messages=[dict(message) for message in (messages or [])],
        llm_response=llm_response,
        failure_reason=failure_reason,
        input_sentence_count=input_sentence_count,
        output_sentence_count=output_sentence_count,
        failure_stage=failure_stage,
    )


def log_validation_failure(
    *,
    logger: Optional["StatsLogger"],
    chapter_id: str,
    batch_id: str,
    attempt: int,
    model: str,
    input_text: str,
    messages: Optional[list[dict[str, str]]] = None,
    llm_response: str = "",
    failure_reason: str = "",
    input_sentence_count: int = 0,
    output_sentence_count: int = 0,
    failure_stage: str = "",
) -> None:
    """Persist one validation-failure record when a stats logger is available."""
    if logger is None or not hasattr(logger, "log_validation_error"):
        return

    record = build_validation_error_record(
        task_id=getattr(logger, "task_id", ""),
        chapter_id=chapter_id,
        batch_id=batch_id,
        attempt=attempt,
        model=model,
        input_text=input_text,
        messages=messages,
        llm_response=llm_response,
        failure_reason=failure_reason,
        input_sentence_count=input_sentence_count,
        output_sentence_count=output_sentence_count,
        failure_stage=failure_stage,
    )
    logger.log_validation_error(record)
