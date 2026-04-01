"""Application entry points for PDF/Markdown translation."""

import argparse
import asyncio
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from src.assembler import assemble_document
from src.config import AppConfig, load_config
from src.heading_corrector import correct_headings
from src.input_handler import init_task
from src.llm_client import LLMClient
from src.markdown_parser import (
    find_reference_section_element_ids,
    mark_elements_to_skip_translation,
    parse_markdown,
)
from src.pdf_to_markdown import convert_pdfs_to_markdown
from src.pipeline import run_pipeline
from src.sentence_payload import SentencePayloadCodec
from src.sentence_splitter import (
    LLMSplitResult,
    build_llm_split_messages,
    parse_llm_split_response,
)
from src.stats_logger import StatsLogger
from src.translation_context import TranslationContextManager
from src.translation_executor import TranslationExecutor


def _resolve_pdf_log_base_dir(pdf_paths: list[Path]) -> Path:
    if not pdf_paths:
        return Path.cwd()

    resolved_parents = [path.resolve().parent for path in pdf_paths]
    try:
        common_parent = Path(os.path.commonpath([str(parent) for parent in resolved_parents]))
    except ValueError:
        return resolved_parents[0]

    return common_parent if common_parent.is_dir() else resolved_parents[0]


def _create_pdf_conversion_logger(
    app_config: AppConfig,
    pdf_paths: list[Path],
) -> StatsLogger:
    batch_id = f"pdf_convert_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    log_dir = _resolve_pdf_log_base_dir(pdf_paths) / f"中间结果_{batch_id}" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = StatsLogger(
        task_id=batch_id,
        log_dir=log_dir,
        level=app_config.logging.level,
    )
    logger.start()
    return logger


async def process_markdown_file(
    markdown_path: str | Path,
    config_path: str | None = None,
    config: AppConfig | None = None,
) -> Path:
    """Translate a Markdown file."""
    app_config = config or load_config(config_path)
    payload_codec = SentencePayloadCodec()
    translation_system_prompt = app_config.prompts.translation.system
    task_ctx = init_task(markdown_path, app_config)

    logger = StatsLogger(
        task_id=task_ctx.task_id,
        log_dir=task_ctx.log_dir,
        level=app_config.logging.level,
    )
    logger.start()
    logger.info(f"输入文件: {task_ctx.input_path}")
    logger.info(f"输出文件: {task_ctx.output_path}")

    llm_client = LLMClient(app_config)
    split_llm_client = (
        LLMClient(app_config, app_config.sentence_split.llm)
        if app_config.sentence_split.llm
        else llm_client
    )

    try:
        markdown_text = task_ctx.raw_content
        reference_element_ids: set[str] = set()

        if not app_config.translate_ref:
            reference_element_ids = find_reference_section_element_ids(parse_markdown(markdown_text))
            if reference_element_ids:
                logger.info(
                    f"Detected {len(reference_element_ids)} reference-section elements; "
                    "they will bypass translation"
                )

        if app_config.heading.enable_correction:
            logger.info("正在修正文档标题...")
            markdown_text = await correct_headings(
                markdown_text,
                llm_client,
                prompts=app_config.prompts.heading_correction,
                max_retries=app_config.retry.max_retries,
                logger=logger,
            )

        logger.info("正在解析 Markdown...")
        ast = parse_markdown(markdown_text)
        if reference_element_ids:
            mark_elements_to_skip_translation(ast, reference_element_ids)
        logger.info(
            f"解析完成: {len(ast.elements)} 个元素, {len(ast.get_chapters())} 个章节"
        )

        async def llm_split_func(text: str) -> LLMSplitResult:
            messages = build_llm_split_messages(
                text,
                app_config.prompts.sentence_split.system,
                app_config.prompts.sentence_split.user,
            )
            response, input_tokens, output_tokens = await split_llm_client.call(messages)
            logger.log_split_usage(input_tokens, output_tokens)
            return LLMSplitResult(
                sentences=parse_llm_split_response(response),
                messages=messages,
                raw_response=response,
                model=split_llm_client.model,
            )

        logger.info("正在执行翻译流水线...")
        ctx_manager = TranslationContextManager(
            system_prompt=translation_system_prompt,
            history_rounds=app_config.context.history_rounds,
        )
        executor = TranslationExecutor(
            llm_client=llm_client,
            context_manager=ctx_manager,
            config=app_config,
            payload_codec=payload_codec,
            logger=logger,
        )

        chapter_tasks = await run_pipeline(
            ast=ast,
            llm_split_func=llm_split_func,
            executor=executor,
            config=app_config,
            payload_codec=payload_codec,
            chapter_dir=task_ctx.chapter_dir,
            log=logger,
        )

        for task in chapter_tasks:
            if task.payload_preview and task.payload_preview.items:
                payload_file = task_ctx.chapter_dir / f"{task.chapter_id}_payload.yaml"
                payload_file.write_text(task.payload_preview.payload_text, encoding="utf-8")

        logger.info("正在组装最终文档...")
        final_text = assemble_document(ast, chapter_tasks, task_ctx.output_path)
        logger.info(f"输出文件已写入: {task_ctx.output_path}")
        logger.info(f"输出文本长度: {len(final_text)}")

        logger.stats.input_file = str(task_ctx.input_path)
        logger.stats.output_file = str(task_ctx.output_path)
        logger.stats.model = app_config.llm.model
    finally:
        await llm_client.close()
        if split_llm_client is not llm_client:
            await split_llm_client.close()

    logger.finish()
    print(f"\n翻译完成，输出文件: {task_ctx.output_path}")
    return task_ctx.output_path


async def main(input_file: str | Path, config_path: str | None = None) -> Path:
    """Process a single Markdown file."""
    return await process_markdown_file(input_file, config_path=config_path)


def process_input_files(
    input_paths: list[str | Path],
    config_path: str | None = None,
) -> dict[str, list[Path] | list[tuple[Path, str]]]:
    """Process PDF and Markdown inputs in serial order."""
    app_config = load_config(config_path)
    ordered_paths = [Path(path).resolve() for path in input_paths]
    markdown_inputs: list[Path] = []
    failures: list[tuple[Path, str]] = []
    translated_outputs: list[Path] = []

    for path in ordered_paths:
        if not path.exists():
            failures.append((path, "输入文件不存在"))
            if not app_config.pdf_to_markdown.continue_on_error:
                raise FileNotFoundError(f"输入文件不存在: {path}")
            continue

        suffix = path.suffix.lower()
        markdown_path: Path | None = None

        if suffix == ".pdf":
            pdf_logger: StatsLogger | None = None
            try:
                pdf_logger = _create_pdf_conversion_logger(app_config, [path])
                pdf_logger.info("准备将 1 个 PDF 转换为 Markdown")
                pdf_logger.info(f"  [1/1] 待处理: {path}")
                conversion_result = convert_pdfs_to_markdown(
                    [path],
                    app_config,
                    logger=pdf_logger,
                )
                for item in conversion_result.failures:
                    failures.append((item.source_pdf.resolve(), item.error))
                if conversion_result.successes:
                    markdown_path = conversion_result.successes[0].generated_md.resolve()
                    markdown_inputs.append(markdown_path)
                pdf_logger.info(
                    "PDF 转换完成: "
                    f"成功 {len(conversion_result.successes)} 个, "
                    f"失败 {len(conversion_result.failures)} 个"
                )
            except Exception as exc:
                failures.append((path, str(exc)))
                if not app_config.pdf_to_markdown.continue_on_error:
                    raise
            finally:
                if pdf_logger is not None:
                    pdf_logger.finish()
        elif suffix in {".md", ".markdown"}:
            markdown_path = path.resolve()
            markdown_inputs.append(markdown_path)
        else:
            failures.append((path, f"不支持的文件类型: {path.suffix}"))
            if not app_config.pdf_to_markdown.continue_on_error:
                raise ValueError(f"不支持的文件类型: {path.suffix}")
            continue

        if markdown_path is None:
            continue

        try:
            output_path = asyncio.run(process_markdown_file(markdown_path, config=app_config))
            translated_outputs.append(output_path)
        except Exception as exc:
            failures.append((markdown_path, str(exc)))
            if not app_config.pdf_to_markdown.continue_on_error:
                raise

    return {
        "translated_outputs": translated_outputs,
        "failures": failures,
        "markdown_inputs": markdown_inputs,
    }


def _select_input_files_from_dialog() -> list[str]:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)

    input_files = filedialog.askopenfilenames(
        title="选择要处理的 PDF / Markdown 文件",
        filetypes=[
            ("支持的文件", "*.pdf *.md *.markdown"),
            ("PDF 文件", "*.pdf"),
            ("Markdown 文件", "*.md *.markdown"),
            ("所有文件", "*.*"),
        ],
    )
    root.destroy()
    return list(input_files)


def cli() -> None:
    parser = argparse.ArgumentParser(
        description="支持 PDF 转 Markdown 后继续进行逐句对照翻译"
    )
    parser.add_argument(
        "input_files",
        nargs="*",
        help="输入 PDF / Markdown 文件路径；不传时会弹出文件选择框",
    )
    parser.add_argument(
        "--config",
        "-c",
        default=None,
        help="配置文件路径，默认读取项目根目录的 config.yaml",
    )
    args = parser.parse_args()

    input_files = list(args.input_files)
    if not input_files:
        input_files = _select_input_files_from_dialog()
        if not input_files:
            print("未选择任何输入文件，程序已退出。")
            sys.exit(0)

    summary = process_input_files(input_files, args.config)
    translated_outputs = summary["translated_outputs"]
    failures = summary["failures"]

    print("\n处理结果汇总")
    print(f"  成功输出: {len(translated_outputs)} 个")
    for output_path in translated_outputs:
        print(f"  - {output_path}")

    print(f"  失败文件: {len(failures)} 个")
    for failed_path, error in failures:
        print(f"  - {failed_path}: {error}")


if __name__ == "__main__":
    cli()
