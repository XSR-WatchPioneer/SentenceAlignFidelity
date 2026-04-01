"""Markdown parser."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum


_HTML_TABLE_OPEN_PATTERN = re.compile(r"^\s*<table(?:\s|>)", re.IGNORECASE)
_HTML_TABLE_CLOSE_PATTERN = re.compile(r"</table>\s*$", re.IGNORECASE)
_HTML_BLOCK_START_PATTERN = re.compile(r"^\s*<([a-zA-Z][\w:-]*)(?:\s[^<>]*)?>")
_HTML_BLOCK_END_TEMPLATE = r"</{tag}\s*>"
_HTML_BLOCK_TAGS = {
    "article",
    "aside",
    "details",
    "div",
    "footer",
    "header",
    "main",
    "nav",
    "section",
}


class ElementType(Enum):
    HEADING = "heading"
    BLOCKQUOTE = "blockquote"
    CODE_BLOCK = "code_block"
    TABLE = "table"
    FORMULA_BLOCK = "formula_block"
    FIGURE = "figure"
    HTML_BLOCK = "html_block"
    RAW = "raw"
    PARAGRAPH = "paragraph"


TRANSLATABLE_TYPES = {ElementType.PARAGRAPH}
REFERENCE_SECTION_TITLES = {"reference", "references"}

NON_TEXT_TYPES = {
    ElementType.HEADING,
    ElementType.BLOCKQUOTE,
    ElementType.CODE_BLOCK,
    ElementType.TABLE,
    ElementType.FORMULA_BLOCK,
    ElementType.FIGURE,
    ElementType.HTML_BLOCK,
    ElementType.RAW,
}


@dataclass
class DocumentElement:
    id: str
    type: ElementType
    source_text: str
    chapter_id: str = ""
    sentences: list[str] = field(default_factory=list)
    heading_level: int = 0
    skip_translation: bool = False

    @property
    def is_translatable(self) -> bool:
        return not self.skip_translation and self.type in TRANSLATABLE_TYPES


@dataclass
class DocumentAST:
    elements: list[DocumentElement] = field(default_factory=list)

    def get_chapters(self) -> list[list[DocumentElement]]:
        chapters: list[list[DocumentElement]] = []
        current: list[DocumentElement] = []

        for elem in self.elements:
            if elem.type == ElementType.HEADING and elem.heading_level == 1:
                if current:
                    chapters.append(current)
                current = [elem]
            else:
                current.append(elem)

        if current:
            chapters.append(current)

        return chapters


def parse_markdown(text: str) -> DocumentAST:
    lines = text.split("\n")
    elements: list[DocumentElement] = []
    element_counter = 0
    i = 0

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if stripped == "":
            i += 1
            continue

        heading_match = re.match(r"^(#{1,6})\s+(.*)", line)
        if heading_match:
            level = len(heading_match.group(1))
            element_counter += 1
            elements.append(
                DocumentElement(
                    id=f"elem_{element_counter:04d}",
                    type=ElementType.HEADING,
                    source_text=line,
                    heading_level=level,
                )
            )
            i += 1
            continue

        if stripped.startswith("```") or stripped.startswith("~~~"):
            fence = stripped[:3]
            block_lines = [line]
            i += 1
            while i < len(lines):
                block_lines.append(lines[i])
                if lines[i].strip().startswith(fence) and len(block_lines) > 1:
                    i += 1
                    break
                i += 1
            element_counter += 1
            elements.append(
                DocumentElement(
                    id=f"elem_{element_counter:04d}",
                    type=ElementType.CODE_BLOCK,
                    source_text="\n".join(block_lines),
                )
            )
            continue

        if stripped == "$$":
            block_lines = [line]
            i += 1
            while i < len(lines):
                block_lines.append(lines[i])
                if lines[i].strip() == "$$" and len(block_lines) > 1:
                    i += 1
                    break
                i += 1
            element_counter += 1
            elements.append(
                DocumentElement(
                    id=f"elem_{element_counter:04d}",
                    type=ElementType.FORMULA_BLOCK,
                    source_text="\n".join(block_lines),
                )
            )
            continue

        if (
            stripped.startswith("$")
            and not stripped.startswith("$$")
            and stripped.endswith("$")
            and len(stripped) > 2
        ):
            element_counter += 1
            elements.append(
                DocumentElement(
                    id=f"elem_{element_counter:04d}",
                    type=ElementType.FORMULA_BLOCK,
                    source_text=line,
                )
            )
            i += 1
            continue

        if re.match(r"^!\[", stripped):
            element_counter += 1
            elements.append(
                DocumentElement(
                    id=f"elem_{element_counter:04d}",
                    type=ElementType.FIGURE,
                    source_text=line,
                )
            )
            i += 1
            continue

        if stripped.startswith("|"):
            block_lines = [line]
            i += 1
            while i < len(lines) and lines[i].strip().startswith("|"):
                block_lines.append(lines[i])
                i += 1
            element_counter += 1
            elements.append(
                DocumentElement(
                    id=f"elem_{element_counter:04d}",
                    type=ElementType.TABLE,
                    source_text="\n".join(block_lines),
                )
            )
            continue

        if _HTML_TABLE_OPEN_PATTERN.match(line):
            block_lines = [line]
            i += 1
            if not _HTML_TABLE_CLOSE_PATTERN.search(line):
                while i < len(lines):
                    block_lines.append(lines[i])
                    if _HTML_TABLE_CLOSE_PATTERN.search(lines[i]):
                        i += 1
                        break
                    i += 1
            element_counter += 1
            elements.append(
                DocumentElement(
                    id=f"elem_{element_counter:04d}",
                    type=ElementType.TABLE,
                    source_text="\n".join(block_lines),
                )
            )
            continue

        html_block_tag = _match_html_block_tag(line)
        if html_block_tag:
            block_lines = [line]
            depth = _count_html_open_tags(line, html_block_tag) - _count_html_close_tags(
                line, html_block_tag
            )
            i += 1
            while depth > 0 and i < len(lines):
                block_lines.append(lines[i])
                depth += _count_html_open_tags(lines[i], html_block_tag)
                depth -= _count_html_close_tags(lines[i], html_block_tag)
                i += 1
            element_counter += 1
            elements.append(
                DocumentElement(
                    id=f"elem_{element_counter:04d}",
                    type=ElementType.HTML_BLOCK,
                    source_text="\n".join(block_lines),
                )
            )
            continue

        if stripped.startswith(">"):
            block_lines = [line]
            i += 1
            while i < len(lines) and (
                lines[i].strip().startswith(">") or lines[i].strip() == ""
            ):
                if lines[i].strip() == "":
                    if i + 1 < len(lines) and lines[i + 1].strip().startswith(">"):
                        block_lines.append(lines[i])
                        i += 1
                    else:
                        break
                else:
                    block_lines.append(lines[i])
                    i += 1
            element_counter += 1
            elements.append(
                DocumentElement(
                    id=f"elem_{element_counter:04d}",
                    type=ElementType.BLOCKQUOTE,
                    source_text="\n".join(block_lines),
                )
            )
            continue

        element_counter += 1
        elements.append(
            DocumentElement(
                id=f"elem_{element_counter:04d}",
                type=ElementType.PARAGRAPH,
                source_text=line,
            )
        )
        i += 1

    ast = DocumentAST(elements=elements)
    _assign_chapter_ids(ast)
    return ast


def extract_heading_title(line: str) -> str:
    """Extract plain heading text from one Markdown heading line."""
    match = re.match(r"^\s*#{1,6}\s+(.*)", line)
    if not match:
        return line.strip()
    return match.group(1).strip()


def find_reference_section_element_ids(ast: DocumentAST) -> set[str]:
    """Find elements that belong to a top-level Reference/References section."""
    element_ids: set[str] = set()

    for chapter in ast.get_chapters():
        if not chapter:
            continue

        heading = next(
            (
                elem
                for elem in chapter
                if elem.type == ElementType.HEADING and elem.heading_level == 1
            ),
            None,
        )
        if heading is None:
            continue

        title = extract_heading_title(heading.source_text).strip().lower()
        if title not in REFERENCE_SECTION_TITLES:
            continue

        element_ids.update(elem.id for elem in chapter)

    return element_ids


def mark_elements_to_skip_translation(ast: DocumentAST, element_ids: set[str]) -> None:
    """Mark AST elements to bypass sentence splitting and translation."""
    if not element_ids:
        return

    for elem in ast.elements:
        if elem.id in element_ids:
            elem.skip_translation = True


def _is_structural_line(line: str) -> bool:
    stripped = line.strip()
    if re.match(r"^#{1,6}\s+", stripped):
        return True
    if stripped.startswith("```") or stripped.startswith("~~~"):
        return True
    if stripped == "$$":
        return True
    if re.match(r"^!\[", stripped):
        return True
    if stripped.startswith("|"):
        return True
    if _HTML_TABLE_OPEN_PATTERN.match(stripped):
        return True
    if _match_html_block_tag(stripped):
        return True
    if stripped.startswith(">"):
        return True
    return False


def _match_html_block_tag(line: str) -> str | None:
    match = _HTML_BLOCK_START_PATTERN.match(line)
    if not match:
        return None

    tag = match.group(1).lower()
    if tag not in _HTML_BLOCK_TAGS:
        return None

    return tag


def _count_html_open_tags(line: str, tag: str) -> int:
    pattern = re.compile(rf"<{re.escape(tag)}(?:\s[^<>]*)?>", re.IGNORECASE)
    return len(pattern.findall(line))


def _count_html_close_tags(line: str, tag: str) -> int:
    pattern = re.compile(_HTML_BLOCK_END_TEMPLATE.format(tag=re.escape(tag)), re.IGNORECASE)
    return len(pattern.findall(line))


def _assign_chapter_ids(ast: DocumentAST) -> None:
    chapter_counter = 0
    current_chapter_id = "chapter_00"

    for elem in ast.elements:
        if elem.type == ElementType.HEADING and elem.heading_level == 1:
            chapter_counter += 1
            current_chapter_id = f"chapter_{chapter_counter:02d}"
        elem.chapter_id = current_chapter_id

