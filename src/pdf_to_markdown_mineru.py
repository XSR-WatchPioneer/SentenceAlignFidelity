"""使用 MinerU 精准解析 API 将 PDF 转为 Markdown。"""

from __future__ import annotations

import io
import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from pathlib import PurePosixPath
from typing import Any

from .config import AppConfig
from .pdf_to_markdown import (
    PDFConversionBatchResult,
    markdown_output_path_for_pdf,
    resolve_pdf_paths,
)
from .stats_logger import StatsLogger


def convert_pdfs_with_mineru(
    pdf_paths: list[str | Path],
    config: AppConfig,
    logger: StatsLogger | None = None,
) -> PDFConversionBatchResult:
    resolved_paths = resolve_pdf_paths(pdf_paths)
    result = PDFConversionBatchResult()
    if not resolved_paths:
        return result

    _log_info(
        logger,
        f"MinerU 开始处理 {len(resolved_paths)} 个 PDF，正在创建批量任务...",
    )

    create_response = _request_json(
        url=f"{config.pdf_to_markdown.mineru.api_base_url}/file-urls/batch",
        method="POST",
        headers=_auth_headers(config.pdf_to_markdown.mineru.api_key),
        payload=_build_create_batch_payload(resolved_paths, config),
    )
    batch_id = _extract_batch_id(create_response)
    upload_items = _extract_upload_items(create_response, len(resolved_paths))

    uploaded_paths: list[Path] = []
    for pdf_path, upload_item in zip(resolved_paths, upload_items):
        try:
            upload_url = _extract_upload_url(upload_item)
            _log_info(logger, f"  正在上传: {pdf_path.name}")
            _upload_file(upload_url, pdf_path)
            uploaded_paths.append(pdf_path)
            _log_info(logger, f"  上传完成: {pdf_path.name}")
        except Exception as exc:
            result.add_failure(pdf_path, f"上传 PDF 到 MinerU 失败: {exc}")
            _log_warning(logger, f"  上传失败: {pdf_path.name} - {exc}")
            if not config.pdf_to_markdown.continue_on_error:
                raise

    completed_items = _poll_batch_results(
        batch_id,
        uploaded_paths,
        config,
        result,
        logger=logger,
    )
    for item in completed_items:
        pdf_path = _match_pdf_path(item, resolved_paths)
        if pdf_path is None:
            continue

        try:
            output_path = _write_markdown_result(item, pdf_path, config)
            result.add_success(pdf_path, output_path)
        except Exception as exc:
            result.add_failure(pdf_path, f"写入 MinerU Markdown 结果失败: {exc}")
            if not config.pdf_to_markdown.continue_on_error:
                raise

    return _deduplicate_results(result)


def _build_create_batch_payload(pdf_paths: list[Path], config: AppConfig) -> dict[str, Any]:
    mineru_config = config.pdf_to_markdown.mineru
    return {
        "enable_formula": mineru_config.enable_formula,
        "enable_table": mineru_config.enable_table,
        "language": mineru_config.language,
        "files": [
            {
                "name": pdf_path.name,
                "is_ocr": mineru_config.is_ocr,
                "data_id": str(index),
            }
            for index, pdf_path in enumerate(pdf_paths)
        ],
        "model_version": mineru_config.model_version,
    }


def _poll_batch_results(
    batch_id: str,
    pdf_paths: list[Path],
    config: AppConfig,
    result: PDFConversionBatchResult,
    logger: StatsLogger | None = None,
) -> list[dict[str, Any]]:
    pending_by_path = {path.resolve(): path for path in pdf_paths}
    completed_items: list[dict[str, Any]] = []
    deadline = time.time() + config.pdf_to_markdown.poll_timeout_seconds
    if pending_by_path:
        _log_info(
            logger,
            f"MinerU 已提交任务，开始轮询解析结果，当前待完成 {len(pending_by_path)} 个 PDF...",
        )

    while pending_by_path and time.time() < deadline:
        response = _request_json(
            url=f"{config.pdf_to_markdown.mineru.api_base_url}/extract-results/batch/{batch_id}",
            method="GET",
            headers=_auth_headers(config.pdf_to_markdown.mineru.api_key),
        )
        for item in _extract_result_items(response):
            pdf_path = _match_pdf_path(item, list(pending_by_path.values()))
            if pdf_path is None:
                continue

            status = str(item.get("state") or item.get("status") or "").lower()
            if status == "done":
                completed_items.append(item)
                pending_by_path.pop(pdf_path.resolve(), None)
            elif status == "failed":
                error_message = (
                    item.get("err_msg")
                    or item.get("message")
                    or item.get("error")
                    or "MinerU 返回失败状态"
                )
                result.add_failure(pdf_path, f"MinerU 解析失败: {error_message}")
                pending_by_path.pop(pdf_path.resolve(), None)
                if not config.pdf_to_markdown.continue_on_error:
                    raise RuntimeError(f"{pdf_path.name} 解析失败: {error_message}")

        if pending_by_path:
            pending_names = ", ".join(path.name for path in pending_by_path.values())
            _log_info(
                logger,
                f"MinerU 仍在处理中，剩余 {len(pending_by_path)} 个 PDF: {pending_names}",
            )
            time.sleep(config.pdf_to_markdown.poll_interval_seconds)

    if pending_by_path:
        timeout_names = ", ".join(path.name for path in pending_by_path.values())
        raise TimeoutError(
            f"MinerU 轮询超时，以下 PDF 未在 {config.pdf_to_markdown.poll_timeout_seconds} 秒内完成: {timeout_names}"
        )

    return completed_items


def _write_markdown_result(item: dict[str, Any], pdf_path: Path, config: AppConfig) -> Path:
    output_path = markdown_output_path_for_pdf(pdf_path)
    if output_path.exists() and not config.pdf_to_markdown.overwrite_existing_md:
        raise FileExistsError(f"目标 Markdown 已存在: {output_path}")

    full_zip_url = (
        item.get("full_zip_url")
        or item.get("fullZipUrl")
        or (item.get("result") or {}).get("full_zip_url")
        or (item.get("result") or {}).get("fullZipUrl")
    )
    if not full_zip_url:
        raise ValueError("MinerU 结果中缺少 full_zip_url")

    zip_bytes = _request_bytes(full_zip_url, method="GET", headers={})
    markdown_text = _extract_markdown_from_zip(zip_bytes, output_path)
    output_path.write_text(markdown_text, encoding="utf-8")
    return output_path


def _extract_markdown_from_zip(zip_bytes: bytes, output_path: Path) -> str:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        member_name = next(
            (
                name
                for name in archive.namelist()
                if name.endswith("full.md")
            ),
            None,
        )
        if member_name is None:
            member_name = next(
                (name for name in archive.namelist() if name.lower().endswith(".md")),
                None,
            )
        if member_name is None:
            raise ValueError("压缩包中未找到 Markdown 结果文件")

        base_dir = PurePosixPath(member_name).parent
        _extract_companion_assets(archive, base_dir, output_path.parent)

        with archive.open(member_name) as file_obj:
            return file_obj.read().decode("utf-8")


def _extract_companion_assets(
    archive: zipfile.ZipFile,
    base_dir: PurePosixPath,
    destination_dir: Path,
) -> None:
    for member_name in archive.namelist():
        if member_name.endswith("/"):
            continue

        member_path = PurePosixPath(member_name)
        if member_path == base_dir / "full.md":
            continue

        try:
            relative_path = member_path.relative_to(base_dir)
        except ValueError:
            continue

        if not relative_path.parts:
            continue
        if any(part in {"..", ""} for part in relative_path.parts):
            continue
        if relative_path.parts[0] != "images":
            continue

        target_path = destination_dir.joinpath(*relative_path.parts)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(member_name) as source_file:
            target_path.write_bytes(source_file.read())


def _extract_batch_id(response: dict[str, Any]) -> str:
    data = response.get("data", response)
    batch_id = data.get("batch_id") or data.get("batchId")
    if not batch_id:
        raise ValueError("MinerU 创建任务响应中缺少 batch_id")
    return str(batch_id)


def _extract_upload_items(response: dict[str, Any], expected_count: int) -> list[Any]:
    data = response.get("data", response)
    candidates = (
        data.get("file_urls")
        or data.get("files")
        or data.get("items")
        or data.get("fileUrls")
    )
    if not isinstance(candidates, list):
        raise ValueError("MinerU 创建任务响应中缺少文件上传列表")
    if len(candidates) < expected_count:
        raise ValueError("MinerU 返回的上传链接数量不足")
    return list(candidates[:expected_count])


def _extract_upload_url(item: Any) -> str:
    if isinstance(item, str):
        return item
    upload_url = (
        item.get("upload_url")
        or item.get("uploadUrl")
        or item.get("presigned_url")
        or item.get("presignedUrl")
        or item.get("url")
    )
    if not upload_url:
        raise ValueError("MinerU 上传项中缺少 upload_url")
    return str(upload_url)


def _extract_result_items(response: dict[str, Any]) -> list[dict[str, Any]]:
    data = response.get("data", response)
    items = (
        data.get("extract_result")
        or data.get("extract_results")
        or data.get("files")
        or data.get("items")
    )
    if not isinstance(items, list):
        raise ValueError("MinerU 结果响应中缺少任务列表")
    return [dict(item) for item in items]


def _match_pdf_path(item: dict[str, Any], pdf_paths: list[Path]) -> Path | None:
    item_name = str(
        item.get("file_name")
        or item.get("filename")
        or item.get("name")
        or item.get("fileName")
        or ""
    )
    item_data_id = str(item.get("data_id") or item.get("dataId") or "").strip()

    if item_data_id.isdigit():
        index = int(item_data_id)
        if 0 <= index < len(pdf_paths):
            return pdf_paths[index]

    for pdf_path in pdf_paths:
        if item_name and pdf_path.name == item_name:
            return pdf_path
    return None


def _upload_file(upload_url: str, pdf_path: Path) -> None:
    file_bytes = pdf_path.read_bytes()
    parsed_url = urllib.parse.urlsplit(upload_url)
    connection_cls = (
        http.client.HTTPSConnection
        if parsed_url.scheme == "https"
        else http.client.HTTPConnection
    )
    request_path = parsed_url.path or "/"
    if parsed_url.query:
        request_path = f"{request_path}?{parsed_url.query}"

    connection = connection_cls(parsed_url.netloc, timeout=120)
    try:
        # MinerU 官方文档要求上传文件时不要携带 Content-Type。
        connection.request(
            "PUT",
            request_path,
            body=file_bytes,
            headers={"Content-Length": str(len(file_bytes))},
        )
        response = connection.getresponse()
        response.read()
        if response.status not in (200, 201):
            raise RuntimeError(f"HTTP {response.status}: {response.reason}")
    finally:
        connection.close()


def _deduplicate_results(result: PDFConversionBatchResult) -> PDFConversionBatchResult:
    success_map = {item.source_pdf.resolve(): item for item in result.successes}
    failure_map = {
        item.source_pdf.resolve(): item
        for item in result.failures
        if item.source_pdf.resolve() not in success_map
    }
    return PDFConversionBatchResult(
        successes=list(success_map.values()),
        failures=list(failure_map.values()),
    )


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


def _auth_headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


def _request_json(
    url: str,
    method: str,
    headers: dict[str, str],
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    response_bytes = _request_bytes(
        url=url,
        method=method,
        headers=headers,
        payload=payload,
    )
    return json.loads(response_bytes.decode("utf-8"))


def _request_bytes(
    url: str,
    method: str,
    headers: dict[str, str],
    payload: dict[str, Any] | None = None,
) -> bytes:
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")

    request = urllib.request.Request(url=url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {body}") from exc
