"""Heading translation and hierarchy correction for Markdown documents."""

from __future__ import annotations

import re
from typing import Optional

from .llm_client import LLMClient
from .stats_logger import StatsLogger, log_validation_failure


HEADING_PATTERN = re.compile(r"^(#{1,6})\s+(.*)")
INLINE_HEADING_MARKER_PATTERN = re.compile(r"\s+#{1,6}\s+")
DEFAULT_HEADING_CORRECTION_SYSTEM = (
    "You are a bilingual Markdown heading editor for academic documents. "
    "Translate each heading into Chinese and adjust heading levels so the hierarchy is reasonable."
)
DEFAULT_HEADING_CORRECTION_USER = (
    "You will receive {heading_count} Markdown headings.\n"
    "Requirements:\n"
    "1. Keep the total number of output headings exactly the same as the input.\n"
    "2. Keep the heading order exactly the same as the input.\n"
    "3. Translate each heading into Chinese.\n"
    "4. Output only the translated heading text. Do not include the original text in the output.\n"
    "5. Do not include Markdown heading markers (#) inside the heading text; keep them only as the level prefix.\n"
    "6. Adjust heading levels to a reasonable academic hierarchy.\n"
    "7. Output one Markdown heading per line.\n"
    "8. Do not output explanations or code fences.\n\n"
    "{headings}"
)


def extract_headings(markdown_text: str) -> list[tuple[int, str, int]]:
    """Extract headings as (level, title, line_no)."""
    headings: list[tuple[int, str, int]] = []
    for line_no, line in enumerate(markdown_text.split("\n")):
        match = HEADING_PATTERN.match(line)
        if not match:
            continue
        headings.append((len(match.group(1)), match.group(2).strip(), line_no))
    return headings


def build_heading_correction_prompt(
    headings: list[tuple[int, str, int]],
    template: str,
) -> str:
    """Build the user prompt for heading translation and correction."""
    heading_lines = [f"{'#' * level} {title}" for level, title, _ in headings]
    return template.format(
        heading_count=len(headings),
        headings="\n".join(heading_lines),
    )


def parse_corrected_headings(response: str) -> list[tuple[int, str]]:
    """Parse Markdown headings from the LLM response."""
    headings: list[tuple[int, str]] = []
    for raw_line in response.strip().split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        match = HEADING_PATTERN.match(line)
        if not match:
            continue
        headings.append((len(match.group(1)), normalize_heading_title(match.group(2))))
    return headings


def normalize_heading_title(title: str) -> str:
    """Remove stray Markdown heading markers from the heading body."""
    cleaned = re.sub(r"^\s*#{1,6}\s*", "", title).strip()
    cleaned = INLINE_HEADING_MARKER_PATTERN.sub(" ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned.strip()


def validate_heading_correction(
    original: list[tuple[int, str, int]],
    corrected: list[tuple[int, str]],
) -> tuple[bool, str]:
    """Validate only the heading count consistency."""
    if len(original) != len(corrected):
        return (
            False,
            f"heading count mismatch: input={len(original)}, output={len(corrected)}",
        )
    return True, ""


def rebalance_top_level_headings(
    headings: list[tuple[int, str]],
) -> list[tuple[int, str]]:
    """Ensure multi-heading documents have more than one H1 when possible."""
    if len(headings) <= 1:
        return headings

    rebalanced = headings[:]
    while sum(1 for level, _ in rebalanced if level == 1) == 1:
        rebalanced = [
            (level if level == 1 else level - 1, title)
            for level, title in rebalanced
        ]
    return rebalanced


def rebalance_original_heading_levels(
    headings: list[tuple[int, str, int]],
) -> list[tuple[int, str, int]]:
    """Apply the same top-level rebalancing rule to extracted source headings."""
    if len(headings) <= 1:
        return headings

    rebalanced = headings[:]
    while sum(1 for level, _, _ in rebalanced if level == 1) == 1:
        rebalanced = [
            (level if level == 1 else level - 1, title, line_no)
            for level, title, line_no in rebalanced
        ]
    return rebalanced


def apply_heading_correction(
    markdown_text: str,
    original_headings: list[tuple[int, str, int]],
    corrected_headings: list[tuple[int, str]],
    preserve_original_title: bool = False,
) -> str:
    """Replace original headings with translated text plus original text."""
    lines = markdown_text.split("\n")
    for (_, original_title, line_no), (new_level, translated_title) in zip(
        original_headings,
        corrected_headings,
    ):
        final_title = (
            f"{translated_title} {original_title}".strip()
            if preserve_original_title
            else translated_title
        )
        lines[line_no] = f"{'#' * new_level} {final_title}"
    return "\n".join(lines)


def apply_heading_levels_only(
    markdown_text: str,
    original_headings: list[tuple[int, str, int]],
    updated_headings: list[tuple[int, str, int]],
) -> str:
    """Update only heading levels while preserving the original heading text."""
    lines = markdown_text.split("\n")
    for (_, _, line_no), (new_level, title, _) in zip(original_headings, updated_headings):
        lines[line_no] = f"{'#' * new_level} {title}"
    return "\n".join(lines)


def resolve_heading_correction_prompts(prompts: any) -> tuple[str, str]:
    """Return heading correction prompts from configuration when available."""
    if prompts is None:
        return DEFAULT_HEADING_CORRECTION_SYSTEM, DEFAULT_HEADING_CORRECTION_USER

    return getattr(prompts, "system", ""), getattr(prompts, "user", "")


async def correct_headings(
    markdown_text: str,
    llm_client: LLMClient,
    prompts: any,
    max_retries: int = 2,
    logger: Optional[StatsLogger] = None,
) -> str:
    """Translate headings and adjust their hierarchy with the LLM."""
    original_headings = extract_headings(markdown_text)
    if not original_headings:
        return markdown_text

    rebalanced_original_headings = rebalance_original_heading_levels(original_headings)
    preserve_original_title = bool(getattr(prompts, "preserve_original_title", False))
    rebalance_top_level = bool(getattr(prompts, "rebalance_top_level_headings", True))

    system_prompt, user_prompt = resolve_heading_correction_prompts(prompts)
    prompt = build_heading_correction_prompt(original_headings, user_prompt)
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": prompt},
    ]

    for attempt in range(max_retries + 1):
        try:
            response, _, _ = await llm_client.call(messages, temperature=0.1)
            corrected = parse_corrected_headings(response)
            passed, error = validate_heading_correction(original_headings, corrected)

            if passed:
                if rebalance_top_level:
                    corrected = rebalance_top_level_headings(corrected)
                result = apply_heading_correction(
                    markdown_text,
                    original_headings,
                    corrected,
                    preserve_original_title=preserve_original_title,
                )
                if logger:
                    logger.info("Heading translation and hierarchy correction completed")
                return result

            if logger:
                logger.warning(
                    f"Heading correction validation failed on attempt {attempt + 1}: {error}"
                )
            log_validation_failure(
                logger=logger,
                chapter_id="",
                batch_id="heading_correction",
                attempt=attempt + 1,
                model=getattr(llm_client, "model", ""),
                input_text=prompt,
                messages=messages,
                llm_response=response,
                failure_reason=error,
                input_sentence_count=len(original_headings),
                output_sentence_count=len(corrected),
                failure_stage="heading_correction_validation",
            )
        except Exception as exc:
            if logger:
                logger.warning(
                    f"Heading correction call failed on attempt {attempt + 1}: {exc}"
                )

    if logger:
        logger.warning(
            "Heading translation and hierarchy correction failed; applying top-level fallback to original headings"
        )
    if not rebalance_top_level:
        rebalanced_original_headings = original_headings
    return apply_heading_levels_only(
        markdown_text,
        original_headings,
        rebalanced_original_headings,
    )
