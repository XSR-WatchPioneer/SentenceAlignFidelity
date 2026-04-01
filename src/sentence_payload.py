"""Helpers for YAML-based sentence payloads."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode

from .markdown_parser import DocumentElement


_UNSAFE_YAML_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass(frozen=True)
class SentencePayloadItem:
    """One sentence item exchanged with the translation model."""

    id: int
    text: str


@dataclass
class PayloadPreview:
    """Serialized YAML preview for one chapter."""

    chapter_id: str
    payload_text: str
    items: list[SentencePayloadItem] = field(default_factory=list)


class SentencePayloadCodec:
    """Encode and decode the YAML payload used for translation."""

    def normalize_output_text(self, text: str) -> str:
        """Collapse whitespace in translated text for stable rendering."""
        return " ".join(self._sanitize_text(text).split()).strip()

    def build_items(
        self,
        sentences: list[str],
        start_id: int = 1,
    ) -> list[SentencePayloadItem]:
        """Create payload items from sentence strings."""
        items: list[SentencePayloadItem] = []
        for offset, sentence in enumerate(sentences):
            if not isinstance(sentence, str):
                raise ValueError("Sentence text must be a non-empty string.")
            sanitized_sentence = self._sanitize_text(sentence)
            if not sanitized_sentence.strip():
                raise ValueError("Sentence text must be a non-empty string.")
            items.append(SentencePayloadItem(id=start_id + offset, text=sanitized_sentence))
        return items

    def serialize_items(self, items: list[SentencePayloadItem]) -> str:
        """Serialize payload items into canonical YAML."""
        if not items:
            return "[]"

        serialized_items = [self._serialize_item(self.coerce_item(item)) for item in items]
        return "\n".join(serialized_items)

    def parse_items(
        self,
        payload_text: str,
        *,
        normalize_text: bool = False,
        require_non_empty_text: bool = True,
    ) -> list[SentencePayloadItem]:
        """Parse a complete YAML payload into validated items."""
        payload_text = self._sanitize_text(payload_text)
        try:
            node = yaml.compose(payload_text)
            data = yaml.safe_load(payload_text)
        except yaml.YAMLError as exc:
            raise ValueError("Translation output must be valid YAML.") from exc

        if not isinstance(data, list) or not isinstance(node, SequenceNode):
            raise ValueError("Translation output must be a YAML array.")

        items: list[SentencePayloadItem] = []
        for raw_item, item_node in zip(data, node.value):
            self._validate_item_node(item_node)
            items.append(
                self.coerce_item(
                    raw_item,
                    normalize_text=normalize_text,
                    require_non_empty_text=require_non_empty_text,
                )
            )
        return items

    def parse_stream_item(
        self,
        payload_text: str,
        *,
        normalize_text: bool = False,
        require_non_empty_text: bool = True,
    ) -> SentencePayloadItem:
        """Parse one top-level YAML sequence item fragment."""
        items = self.parse_items(
            payload_text,
            normalize_text=normalize_text,
            require_non_empty_text=require_non_empty_text,
        )
        if len(items) != 1:
            raise ValueError("Each YAML array item must contain exactly one sentence object.")
        return items[0]

    def coerce_item(
        self,
        raw_item: Any,
        *,
        normalize_text: bool = False,
        require_non_empty_text: bool = True,
    ) -> SentencePayloadItem:
        """Validate one decoded YAML object and turn it into a payload item."""
        if isinstance(raw_item, SentencePayloadItem):
            item_id = raw_item.id
            text = self._sanitize_text(raw_item.text)
        else:
            if not isinstance(raw_item, dict):
                raise ValueError("Each YAML array item must be an object.")

            if set(raw_item.keys()) != {"id", "text"}:
                raise ValueError("Each YAML item must contain exactly `id` and `text`.")

            item_id = raw_item["id"]
            text = raw_item["text"]

        if not isinstance(item_id, int) or isinstance(item_id, bool):
            raise ValueError("Each YAML item `id` must be an integer.")

        if not isinstance(text, str):
            raise ValueError("Each YAML item `text` must be a string.")

        text = self._normalize_loaded_text(text)
        if normalize_text:
            text = self.normalize_output_text(text)

        if require_non_empty_text and not text.strip():
            raise ValueError("Each YAML item `text` must be a non-empty string.")

        return SentencePayloadItem(id=item_id, text=text)

    def sentence_count(self, payload_text: str) -> int:
        """Count sentences in a complete payload."""
        return len(self.parse_items(payload_text, require_non_empty_text=False))

    def _serialize_item(self, item: SentencePayloadItem) -> str:
        lines = [f"- id: {item.id}", "  text: |"]
        for text_line in item.text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            lines.append(f"    {text_line}" if text_line else "    ")
        return "\n".join(lines)

    def _normalize_loaded_text(self, text: str) -> str:
        normalized = self._sanitize_text(text).replace("\r\n", "\n").replace("\r", "\n")
        if normalized.endswith("\n"):
            normalized = normalized[:-1]
        return normalized

    def _sanitize_text(self, text: str) -> str:
        if not isinstance(text, str):
            return text
        return _UNSAFE_YAML_CONTROL_CHAR_RE.sub("", text)

    def _validate_item_node(self, item_node: Any) -> None:
        if not isinstance(item_node, MappingNode):
            raise ValueError("Each YAML array item must be an object.")

        keys = [key_node.value for key_node, _value_node in item_node.value]
        if set(keys) != {"id", "text"} or len(keys) != 2:
            raise ValueError("Each YAML item must contain exactly `id` and `text`.")

        for key_node, value_node in item_node.value:
            if key_node.value == "text":
                if not isinstance(value_node, ScalarNode) or value_node.style != "|":
                    raise ValueError(
                        "Each YAML item `text` must use the literal block indicator `|`."
                    )


def is_non_text_element(elem: DocumentElement) -> bool:
    """Return whether the element should not be translated."""
    return not elem.is_translatable


def build_payload_preview(
    elements: list[DocumentElement],
    payload_codec: SentencePayloadCodec,
) -> PayloadPreview:
    """Build a chapter-level YAML preview from already split sentences."""
    chapter_id = elements[0].chapter_id if elements else ""
    sentences: list[str] = []
    for elem in elements:
        if is_non_text_element(elem):
            continue
        for sentence in elem.sentences:
            if sentence.strip():
                sentences.append(sentence)

    items = payload_codec.build_items(sentences)
    return PayloadPreview(
        chapter_id=chapter_id,
        payload_text=payload_codec.serialize_items(items),
        items=items,
    )
