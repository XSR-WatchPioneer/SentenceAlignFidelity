"""Document assembly helpers."""

from __future__ import annotations

from pathlib import Path

from .chapter_scheduler import ChapterTask
from .markdown_parser import DocumentAST
from .sentence_payload import SentencePayloadCodec


def assemble_document(
    ast: DocumentAST,
    chapter_tasks: list[ChapterTask],
    output_path: Path,
) -> str:
    """Assemble the translated chapter outputs back into a document."""
    chapter_results: dict[str, str] = {}
    for task in chapter_tasks:
        if task.result_text:
            chapter_results[task.chapter_id] = task.result_text.strip()

    output_parts: list[str] = []
    chapters = ast.get_chapters()

    for idx, chapter_elements in enumerate(chapters):
        chapter_id = f"chapter_{idx + 1:02d}"

        if chapter_id in chapter_results:
            output_parts.append(chapter_results[chapter_id])
        else:
            element_texts = [elem.source_text for elem in chapter_elements]
            output_parts.append("\n\n".join(element_texts))

    final_text = "\n\n".join(output_parts)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(final_text, encoding="utf-8")
    return final_text


def extract_translated_sentences(
    result_text: str,
    payload_codec: SentencePayloadCodec,
) -> list[str]:
    """Extract translated sentences from a YAML translation payload."""
    items = payload_codec.parse_items(
        result_text,
        normalize_text=True,
        require_non_empty_text=True,
    )
    return [item.text for item in items]
