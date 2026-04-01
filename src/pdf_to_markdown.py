"""PDF 转 Markdown 调度入口。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .config import AppConfig
from .stats_logger import StatsLogger


@dataclass
class PDFConversionSuccess:
    source_pdf: Path
    generated_md: Path


@dataclass
class PDFConversionFailure:
    source_pdf: Path
    error: str


@dataclass
class PDFConversionBatchResult:
    successes: list[PDFConversionSuccess] = field(default_factory=list)
    failures: list[PDFConversionFailure] = field(default_factory=list)

    def add_success(self, source_pdf: Path, generated_md: Path) -> None:
        self.successes.append(
            PDFConversionSuccess(source_pdf=source_pdf, generated_md=generated_md)
        )

    def add_failure(self, source_pdf: Path, error: str) -> None:
        self.failures.append(PDFConversionFailure(source_pdf=source_pdf, error=error))


def resolve_pdf_paths(pdf_paths: list[str | Path]) -> list[Path]:
    resolved_paths: list[Path] = []
    for pdf_path in pdf_paths:
        path = Path(pdf_path).resolve()
        if not path.exists():
            raise FileNotFoundError(f"PDF 文件不存在: {path}")
        if path.suffix.lower() != ".pdf":
            raise ValueError(f"仅支持 PDF 文件，当前文件后缀: {path.suffix}")
        resolved_paths.append(path)
    return resolved_paths


def markdown_output_path_for_pdf(pdf_path: str | Path) -> Path:
    return Path(pdf_path).resolve().with_suffix(".md")


def convert_pdfs_to_markdown(
    pdf_paths: list[str | Path],
    config: AppConfig,
    logger: StatsLogger | None = None,
) -> PDFConversionBatchResult:
    provider = config.pdf_to_markdown.provider
    if provider == "mineru":
        from .pdf_to_markdown_mineru import convert_pdfs_with_mineru

        return convert_pdfs_with_mineru(pdf_paths, config, logger=logger)
    if provider == "glm_ocr":
        from .pdf_to_markdown_glm import convert_pdfs_with_glm_ocr

        return convert_pdfs_with_glm_ocr(pdf_paths, config, logger=logger)

    raise ValueError(f"不支持的 PDF 转 Markdown provider: {provider}")
