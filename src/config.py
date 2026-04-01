"""Application configuration loading and validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml


@dataclass
class LLMConfig:
    api_key: str = ""
    base_url: str = ""
    model: str = ""
    temperature: float = 0.7


@dataclass
class ParallelConfig:
    max_parallel_chapters: int = 3
    batch_word_limit: int = 800


@dataclass
class ContextConfig:
    history_rounds: int = 2


@dataclass
class RetryConfig:
    max_retries: int = 3
    retry_delay: float = 2.0
    backoff_factor: float = 2.0


@dataclass
class HeadingConfig:
    enable_correction: bool = True


@dataclass
class SentenceSplitConfig:
    max_parallel_splits: int = 5
    split_max_retries: int = 2
    min_word_count: int = 50
    llm: Optional[LLMConfig] = None


@dataclass
class LoggingConfig:
    level: str = "INFO"


@dataclass
class MinerUPdfConfig:
    api_key: str = ""
    api_base_url: str = "https://mineru.net/api/v4"
    model_version: str = "vlm"
    is_ocr: bool = True
    enable_formula: bool = True
    enable_table: bool = True
    language: str = ""


@dataclass
class GLMOcrConfig:
    api_key: str = ""
    api_base_url: str = "https://open.bigmodel.cn/api/paas/v4"
    model: str = "glm-ocr"
    return_crop_images: bool = True
    need_layout_visualization: bool = False


@dataclass
class PdfToMarkdownConfig:
    provider: str = "mineru"
    overwrite_existing_md: bool = True
    continue_on_error: bool = True
    poll_interval_seconds: int = 3
    poll_timeout_seconds: int = 600
    mineru: MinerUPdfConfig = field(default_factory=MinerUPdfConfig)
    glm_ocr: GLMOcrConfig = field(default_factory=GLMOcrConfig)


@dataclass
class TimeoutConfig:
    llm_call: int = 120
    stream_read: int = 60


@dataclass
class TranslationPrompts:
    system: str = (
        "# Role\n"
        "你是一个专业的翻译专家，精通源语言与目标语言的文化背景与语言习惯。\n\n"
        "# Task\n"
        "我将为你提供一个包含多个对象的 YAML 数组。每个对象包含 id 和 text 两个字段。"
        "请你将 text 字段中的英文翻译成中文，并保持输出格式与输入完全一致。\n\n"
        "# Constraints\n"
        "1. **格式保持：** 必须返回合法的 YAML 格式，直接给出结果，不需要代码块等多余的回答。\n"
        "2. **字面量块：** 所有的 `text` 字段翻译后，必须继续使用 YAML 的字面量块标示符（`|`）来包裹文本。\n"
        "3. **ID 不变：** 请确保翻译后的 `id` 与原数据一一对应，不要遗漏或更改 ID。"
    )


@dataclass
class SentenceSplitPrompts:
    system: str = (
        "You are a professional paragraph splitting assistant. Split the user's paragraph "
        "into individual sentences, one sentence per line. Only split sentences. Do not "
        "modify the text. Do not output code fences or explanations."
    )
    user: str = "Please process the following paragraph.\n\n{text}"


@dataclass
class HeadingCorrectionPrompts:
    system: str = (
        "You are a bilingual Markdown heading editor for academic documents. "
        "Translate each heading into Chinese and adjust heading levels so the hierarchy is reasonable."
    )
    user: str = (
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
    preserve_original_title: bool = False
    rebalance_top_level_headings: bool = True


@dataclass
class PromptsConfig:
    translation: TranslationPrompts = field(default_factory=TranslationPrompts)
    sentence_split: SentenceSplitPrompts = field(default_factory=SentenceSplitPrompts)
    heading_correction: HeadingCorrectionPrompts = field(default_factory=HeadingCorrectionPrompts)


@dataclass
class AppConfig:
    llm: LLMConfig = field(default_factory=LLMConfig)
    parallel: ParallelConfig = field(default_factory=ParallelConfig)
    context: ContextConfig = field(default_factory=ContextConfig)
    retry: RetryConfig = field(default_factory=RetryConfig)
    heading: HeadingConfig = field(default_factory=HeadingConfig)
    translate_ref: bool = False
    sentence_split: SentenceSplitConfig = field(default_factory=SentenceSplitConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    pdf_to_markdown: PdfToMarkdownConfig = field(default_factory=PdfToMarkdownConfig)
    timeout: TimeoutConfig = field(default_factory=TimeoutConfig)
    prompts: PromptsConfig = field(default_factory=PromptsConfig)

    def validate(self) -> list[str]:
        """Validate configuration values."""
        errors: list[str] = []
        if not self.llm.api_key:
            errors.append("llm.api_key cannot be empty")
        if self.parallel.max_parallel_chapters < 1:
            errors.append("parallel.max_parallel_chapters must be >= 1")
        if self.parallel.batch_word_limit < 100:
            errors.append("parallel.batch_word_limit must be >= 100")
        if self.context.history_rounds < 0:
            errors.append("context.history_rounds must be >= 0")
        if self.retry.max_retries < 0:
            errors.append("retry.max_retries must be >= 0")
        if not isinstance(self.translate_ref, bool):
            errors.append("translate_ref must be a boolean")
        if self.sentence_split.max_parallel_splits < 1:
            errors.append("sentence_split.max_parallel_splits must be >= 1")
        if self.sentence_split.split_max_retries < 0:
            errors.append("sentence_split.split_max_retries must be >= 0")
        if self.sentence_split.min_word_count < 1:
            errors.append("sentence_split.min_word_count must be >= 1")
        if self.pdf_to_markdown.provider not in {"mineru", "glm_ocr"}:
            errors.append("pdf_to_markdown.provider must be either mineru or glm_ocr")
        if self.pdf_to_markdown.poll_interval_seconds < 1:
            errors.append("pdf_to_markdown.poll_interval_seconds must be >= 1")
        if self.pdf_to_markdown.poll_timeout_seconds < 1:
            errors.append("pdf_to_markdown.poll_timeout_seconds must be >= 1")
        if self.pdf_to_markdown.provider == "mineru":
            if not self.pdf_to_markdown.mineru.api_key:
                errors.append("pdf_to_markdown.mineru.api_key cannot be empty")
            if self.pdf_to_markdown.mineru.model_version != "vlm":
                errors.append("pdf_to_markdown.mineru.model_version must be vlm")
        if self.pdf_to_markdown.provider == "glm_ocr":
            if not self.pdf_to_markdown.glm_ocr.api_key:
                errors.append("pdf_to_markdown.glm_ocr.api_key cannot be empty")
            if self.pdf_to_markdown.glm_ocr.model != "glm-ocr":
                errors.append("pdf_to_markdown.glm_ocr.model must be glm-ocr")
        return errors


def _merge_dict(base: dict, override: dict) -> dict:
    """Merge nested dicts recursively."""
    merged = base.copy()
    for key, value in override.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _merge_dict(merged[key], value)
        else:
            merged[key] = value
    return merged


def _dict_to_config(data: dict) -> AppConfig:
    """Convert a dictionary loaded from YAML into AppConfig."""
    sentence_split_data = data.get("sentence_split", {}).copy()
    if "llm" in sentence_split_data and isinstance(sentence_split_data["llm"], dict):
        sentence_split_data["llm"] = LLMConfig(**sentence_split_data["llm"])

    pdf_to_markdown_data = data.get("pdf_to_markdown", {}).copy()
    if "mineru" in pdf_to_markdown_data and isinstance(pdf_to_markdown_data["mineru"], dict):
        pdf_to_markdown_data["mineru"] = MinerUPdfConfig(**pdf_to_markdown_data["mineru"])
    if "glm_ocr" in pdf_to_markdown_data and isinstance(pdf_to_markdown_data["glm_ocr"], dict):
        pdf_to_markdown_data["glm_ocr"] = GLMOcrConfig(**pdf_to_markdown_data["glm_ocr"])

    prompts_data = data.get("prompts", {})
    prompts = PromptsConfig()
    if "translation" in prompts_data:
        prompts.translation = TranslationPrompts(**prompts_data["translation"])
    if "sentence_split" in prompts_data:
        prompts.sentence_split = SentenceSplitPrompts(**prompts_data["sentence_split"])
    if "heading_correction" in prompts_data:
        prompts.heading_correction = HeadingCorrectionPrompts(**prompts_data["heading_correction"])

    return AppConfig(
        llm=LLMConfig(**data.get("llm", {})),
        parallel=ParallelConfig(**data.get("parallel", {})),
        context=ContextConfig(**data.get("context", {})),
        retry=RetryConfig(**data.get("retry", {})),
        heading=HeadingConfig(**data.get("heading", {})),
        translate_ref=data.get("translate_ref", False),
        sentence_split=SentenceSplitConfig(**sentence_split_data),
        logging=LoggingConfig(**data.get("logging", {})),
        pdf_to_markdown=PdfToMarkdownConfig(**pdf_to_markdown_data),
        timeout=TimeoutConfig(**data.get("timeout", {})),
        prompts=prompts,
    )


def load_config(
    config_path: Optional[str | Path] = None,
    overrides: Optional[dict] = None,
) -> AppConfig:
    """Load, merge, and validate configuration from YAML."""
    if config_path is None:
        project_root = Path(__file__).parent.parent
        xga_config_path = project_root / "config_XGA.yaml"
        default_config_path = project_root / "config.yaml"
        config_path = xga_config_path if xga_config_path.exists() else default_config_path
    else:
        config_path = Path(config_path)

    if not config_path.exists():
        raise FileNotFoundError(f"Configuration file does not exist: {config_path}")

    with open(config_path, "r", encoding="utf-8") as file_obj:
        file_data = yaml.safe_load(file_obj) or {}

    if overrides:
        file_data = _merge_dict(file_data, overrides)

    config = _dict_to_config(file_data)
    errors = config.validate()
    if errors:
        raise ValueError("Invalid configuration:\n" + "\n".join(f"  - {error}" for error in errors))

    return config
