"""正文分句模块。

职责：
- 对正文元素中的文本内容进行分句
- 输出“段落 -> 句子序列”的中间结果
- 支持本地分句（快速路径）和 LLM 分句（复杂段落路径）
- LLM 分句支持并发、校验、重试和降级
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Literal, Optional

import pysbd

from .markdown_parser import DocumentElement
from .stats_logger import StatsLogger, log_validation_failure


logger = logging.getLogger(__name__)

# 本地分句器实例（全局单例，在异步环境中可安全使用，但不是线程安全的）
_local_splitter = pysbd.Segmenter(language="en", clean=False)

# 特殊符号正则：不包含普通标点 . , ? ! ; :
_SPECIAL_CHARS_PATTERN = re.compile(
    r"[\[\]\(\)\{\}<>\"\'\\\/\|@#\$%\^\&\*~`=\+]"
)


@dataclass
class LLMSplitResult:
    """可选的 LLM 分句元数据。"""

    sentences: list[str]
    messages: list[dict[str, str]] = field(default_factory=list)
    raw_response: str = ""
    model: str = ""


def needs_llm_splitting(text: str) -> bool:
    """判断段落是否需要 LLM 分句。"""
    if re.search(r"\$[^$]+\$", text):
        return True
    if re.search(r"\[\s*\d+\s*\]", text):
        return True
    if re.search(r"\([ivx]+\)", text, re.IGNORECASE):
        return True

    special_count = len(_SPECIAL_CHARS_PATTERN.findall(text))
    word_count = len(text.split())
    if word_count > 0 and special_count / word_count > 0.15:
        return True
    return False


def split_sentences_local(text: str) -> list[str]:
    """使用本地分句器分句。"""
    sentences = _local_splitter.segment(text)
    return [s.strip() for s in sentences if s.strip()]


def _get_split_mode(
    text: str,
    min_word_count: int,
) -> Literal["empty", "single", "local", "llm"]:
    """根据文本特征决定分句策略。"""
    if not text:
        return "empty"
    if len(text.split()) < min_word_count:
        return "single"
    if needs_llm_splitting(text):
        return "llm"
    return "local"


def validate_split_result(original: str, sentences: list[str]) -> bool:
    """校验 LLM 分句结果是否与原文内容一致。"""
    normalized_original = _normalize_text(original)
    normalized_joined = _normalize_text(" ".join(sentences))
    return normalized_original == normalized_joined


def _build_split_failure_reason(original: str, sentences: list[str]) -> str:
    """生成分句校验失败原因。"""
    if not sentences:
        return "LLM分句返回了空结果"

    normalized_original = _normalize_text(original)
    normalized_joined = _normalize_text(" ".join(sentences))
    if normalized_original != normalized_joined:
        return "LLM分句结果与原文不一致"

    return "LLM分句校验失败"


def _normalize_text(text: str) -> str:
    """归一化文本：去除多余空格和换行。"""
    return re.sub(r"\s+", " ", text).strip()


def build_llm_split_messages(
    text: str,
    system_template: str,
    user_template: str,
) -> list[dict[str, str]]:
    """构建 LLM 分句的消息列表。"""
    return [
        {"role": "system", "content": system_template},
        {"role": "user", "content": user_template.format(text=text)},
    ]


def parse_llm_split_response(response: str) -> list[str]:
    """解析 LLM 分句响应。"""
    lines = response.strip().split("\n")
    return [line.strip() for line in lines if line.strip()]


def _coerce_split_result(result: list[str] | LLMSplitResult) -> LLMSplitResult:
    """兼容旧接口和富结果接口。"""
    if isinstance(result, LLMSplitResult):
        return result

    sentences = list(result)
    return LLMSplitResult(
        sentences=sentences,
        raw_response="\n".join(sentences),
    )


async def _split_one_with_retry(
    element: DocumentElement,
    text: str,
    llm_split_func: Callable[[str], Awaitable[list[str] | LLMSplitResult]],
    semaphore: asyncio.Semaphore,
    max_retries: int,
    logger_inst: Optional[StatsLogger] = None,
) -> None:
    """对单个需要 LLM 分句的元素执行调用、校验、重试与降级。"""
    elem_id = element.id

    async with semaphore:
        for attempt in range(1, max_retries + 2):
            try:
                split_result = _coerce_split_result(await llm_split_func(text))
                sentences = split_result.sentences

                if sentences and validate_split_result(text, sentences):
                    element.sentences = sentences
                    logger.debug(
                        f"[分句] 元素 {elem_id} LLM分句成功（第 {attempt} 次尝试）："
                        f"{len(sentences)} 句"
                    )
                    return

                failure_reason = _build_split_failure_reason(text, sentences)
                logger.warning(
                    f"[分句] 元素 {elem_id} 第 {attempt} 次LLM分句校验失败 "
                    f"(sentences={sentences!r})"
                )
                log_validation_failure(
                    logger=logger_inst,
                    chapter_id=element.chapter_id,
                    batch_id=element.id,
                    attempt=attempt,
                    model=split_result.model,
                    input_text=text,
                    messages=split_result.messages,
                    llm_response=split_result.raw_response,
                    failure_reason=failure_reason,
                    input_sentence_count=1,
                    output_sentence_count=len(sentences),
                    failure_stage="sentence_split_validation",
                )
            except Exception as exc:
                logger.warning(
                    f"[分句] 元素 {elem_id} 第 {attempt} 次LLM分句异常：{exc}"
                )

            if attempt >= max_retries + 1:
                element.sentences = [text]
                logger.warning(
                    f"[分句] 元素 {elem_id} LLM分句重试耗尽（共 {max_retries} 次），"
                    "已降级为整段视作 1 句"
                )
                return


async def split_element_sentences(
    element: DocumentElement,
    llm_split_func: Callable[[str], Awaitable[list[str] | LLMSplitResult]],
    semaphore: asyncio.Semaphore,
    max_retries: int,
    min_word_count: int,
    logger_inst: Optional[StatsLogger] = None,
) -> None:
    """对单个元素执行分句，并就地写回 ``element.sentences``。"""
    if not element.is_translatable:
        return

    text = element.source_text.strip()
    split_mode = _get_split_mode(text, min_word_count)

    if split_mode == "empty":
        element.sentences = []
        return

    if split_mode == "single":
        element.sentences = [text]
        logger.debug(
            f"[分句] 元素 {element.id} 词数 {len(text.split())} < {min_word_count}，跳过分句"
        )
        return

    if split_mode == "local":
        element.sentences = split_sentences_local(text)
        return

    await _split_one_with_retry(
        element=element,
        text=text,
        llm_split_func=llm_split_func,
        semaphore=semaphore,
        max_retries=max_retries,
        logger_inst=logger_inst,
    )


async def split_all_elements_async(
    elements: list[DocumentElement],
    llm_split_func: Callable[[str], Awaitable[list[str] | LLMSplitResult]],
    max_parallel: int = 5,
    max_retries: int = 2,
    min_word_count: int = 50,
    logger_inst: Optional[Any] = None,
) -> int:
    """对所有可翻译元素执行分句，返回总句数。"""
    _log = logger_inst if logger_inst is not None else logger

    semaphore = asyncio.Semaphore(max_parallel)
    split_tasks: list[asyncio.Task] = []
    llm_task_count = 0

    for elem in elements:
        if not elem.is_translatable:
            continue

        text = elem.source_text.strip()
        if _get_split_mode(text, min_word_count) == "llm":
            llm_task_count += 1

        split_tasks.append(
            asyncio.create_task(
                split_element_sentences(
                    element=elem,
                    llm_split_func=llm_split_func,
                    semaphore=semaphore,
                    max_retries=max_retries,
                    min_word_count=min_word_count,
                    logger_inst=logger_inst,
                )
            )
        )

    if llm_task_count:
        _log.info(
            f"[分句] 共 {llm_task_count} 个段落需要LLM分句（并发度={max_parallel}）..."
        )

    if split_tasks:
        await asyncio.gather(*split_tasks)

    if llm_task_count:
        _log.info("[分句] LLM分句全部完成")

    total = sum(
        len(elem.sentences)
        for elem in elements
        if elem.is_translatable and hasattr(elem, "sentences")
    )
    return total
