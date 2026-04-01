"""Use GLM OCR to convert PDF files into Markdown."""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .config import AppConfig
from .pdf_to_markdown import (
    PDFConversionBatchResult,
    markdown_output_path_for_pdf,
    resolve_pdf_paths,
)
from .stats_logger import StatsLogger


def convert_pdfs_with_glm_ocr(
    pdf_paths: list[str | Path],
    config: AppConfig,
    logger: StatsLogger | None = None,
) -> PDFConversionBatchResult:
    resolved_paths = resolve_pdf_paths(pdf_paths)
    result = PDFConversionBatchResult()

    total = len(resolved_paths)
    if total:
        _log_info(logger, f"GLM OCR is converting {total} PDF file(s)...")

    for index, pdf_path in enumerate(resolved_paths, start=1):
        try:
            _log_info(logger, f"  [{index}/{total}] processing: {pdf_path.name}")
            output_path = _convert_single_pdf(pdf_path, config)
            result.add_success(pdf_path, output_path)
            _log_info(logger, f"  [{index}/{total}] done: {output_path.name}")
        except Exception as exc:
            result.add_failure(pdf_path, str(exc))
            _log_warning(logger, f"  [{index}/{total}] failed: {pdf_path.name} - {exc}")
            if not config.pdf_to_markdown.continue_on_error:
                raise

    return result


def _convert_single_pdf(pdf_path: Path, config: AppConfig) -> Path:
    output_path = markdown_output_path_for_pdf(pdf_path)
    if output_path.exists() and not config.pdf_to_markdown.overwrite_existing_md:
        raise FileExistsError(f"Markdown output already exists: {output_path}")

    glm_config = config.pdf_to_markdown.glm_ocr
    payload = {
        "model": glm_config.model,
        "file": _build_data_url(pdf_path),
        # The official GLM OCR docs say image URLs are returned in layout_details.content
        # as crop results, so keep this enabled for Markdown export.
        "return_crop_images": True,
        "need_layout_visualization": glm_config.need_layout_visualization,
    }
    response = _request_json(
        url=f"{glm_config.api_base_url}/layout_parsing",
        method="POST",
        headers={
            "Authorization": f"Bearer {glm_config.api_key}",
            "Content-Type": "application/json",
        },
        payload=payload,
    )
    markdown_text = _extract_markdown(response)
    output_path.write_text(markdown_text, encoding="utf-8")
    return output_path


def _build_data_url(file_path: Path) -> str:
    mime_type = {
        ".pdf": "application/pdf",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
    }.get(file_path.suffix.lower())
    if mime_type is None:
        raise ValueError(f"GLM OCR unsupported file type: {file_path.suffix or file_path.name}")

    encoded = base64.b64encode(file_path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def _extract_markdown(response: dict[str, Any]) -> str:
    markdown = _find_key(response, "md_results")
    if markdown is None:
        markdown = _find_key(response, "markdown")
    if markdown is None:
        raise ValueError("GLM OCR response does not include md_results")
    if isinstance(markdown, list):
        markdown = "\n\n".join(
            str(item.get("content") if isinstance(item, dict) else item)
            for item in markdown
        ).strip()
    if not isinstance(markdown, str) or not markdown.strip():
        raise ValueError("GLM OCR did not return valid Markdown content")

    image_markdown = _build_image_markdown(_extract_image_urls(response))
    if image_markdown:
        markdown = _append_missing_image_markdown(markdown, image_markdown)
    return markdown


def _extract_image_urls(response: dict[str, Any]) -> list[tuple[int, int, str]]:
    layout_details = _find_key(response, "layout_details")
    if not isinstance(layout_details, list):
        return []

    images: list[tuple[int, int, str]] = []
    for page_index, page_items in enumerate(layout_details, start=1):
        if not isinstance(page_items, list):
            continue
        for item_index, item in enumerate(page_items, start=1):
            if not isinstance(item, dict):
                continue
            if str(item.get("label") or "").lower() != "image":
                continue
            content = item.get("content")
            if isinstance(content, str) and content.strip():
                images.append((page_index, item_index, content.strip()))
    return images


def _build_image_markdown(images: list[tuple[int, int, str]]) -> str:
    if not images:
        return ""

    lines = ["## Images"]
    for page_index, item_index, image_url in images:
        lines.append(f"![Page {page_index} Image {item_index}]({image_url})")
    return "\n\n".join(lines)


def _append_missing_image_markdown(markdown: str, image_markdown: str) -> str:
    image_lines = [
        line.strip()
        for line in image_markdown.splitlines()
        if line.strip().startswith("![") and "](" in line and line.endswith(")")
    ]
    missing_lines = [line for line in image_lines if line not in markdown]
    if not missing_lines:
        return markdown

    section = "## Images\n\n" + "\n\n".join(missing_lines)
    return markdown.rstrip() + "\n\n" + section + "\n"


def _find_key(data: Any, key: str) -> Any:
    if isinstance(data, dict):
        if key in data:
            return data[key]
        for value in data.values():
            found = _find_key(value, key)
            if found is not None:
                return found
    if isinstance(data, list):
        for item in data:
            found = _find_key(item, key)
            if found is not None:
                return found
    return None


def _request_json(
    url: str,
    method: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> dict[str, Any]:
    request = urllib.request.Request(
        url=url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GLM OCR request failed with HTTP {exc.code}: {body}") from exc


def _log_info(logger: StatsLogger | None, message: str) -> None:
    if logger is not None:
        logger.info(message)
    else:
        print(message, flush=True)


def _log_warning(logger: StatsLogger | None, message: str) -> None:
    if logger is not None:
        logger.warning(message)
    else:
        print(message, flush=True)
