import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from src.assembler import extract_translated_sentences
from src.chapter_scheduler import (
    BatchTask,
    ChapterTask,
    TaskStatus,
    build_chapter_payload_preview,
    split_into_batches,
)
from src.markdown_parser import (
    DocumentElement,
    ElementType,
    find_reference_section_element_ids,
    mark_elements_to_skip_translation,
    parse_markdown,
)
from src.pipeline import (
    ChapterBatchStreamSink,
    ChapterFileWriter,
    _assemble_batch_result,
    run_pipeline,
)
from src.sentence_payload import SentencePayloadCodec, SentencePayloadItem
from src.translation_executor import TranslationExecutor
from src.validator import StreamingParseResult, validate_translation


PAYLOAD_CODEC = SentencePayloadCodec()


def payload(*texts: str, ids: list[int] | None = None) -> str:
    if ids is None:
        items = PAYLOAD_CODEC.build_items(list(texts))
    else:
        items = [
            SentencePayloadItem(id=item_id, text=text)
            for item_id, text in zip(ids, texts)
        ]
    return PAYLOAD_CODEC.serialize_items(items)


class FakeStreamLLM:
    def __init__(self, attempts, usages=None):
        self.attempts = attempts
        self.usages = usages or [(0, 0) for _ in attempts]
        self.call_count = 0

    def call_stream(self, _messages, on_usage=None):
        chunks = self.attempts[self.call_count]
        usage = self.usages[self.call_count]
        self.call_count += 1

        async def _gen():
            for chunk in chunks:
                await asyncio.sleep(0)
                yield chunk
            if on_usage is not None:
                on_usage(usage[0], usage[1])

        return _gen()


class FakeContextManager:
    def __init__(self):
        self.history = []

    def build_messages(self, chapter_id, current_text):
        return [{"role": "user", "content": f"{chapter_id}:{current_text}"}]

    def update_history(self, chapter_id, user_content, assistant_content):
        self.history.append((chapter_id, user_content, assistant_content))


class FakeLogger:
    def __init__(self):
        self.messages = []
        self.batch_stats = []
        self.stats = SimpleNamespace(total_chapters=0, total_batches=0)

    def info(self, message):
        self.messages.append(("info", message))

    def warning(self, message):
        self.messages.append(("warning", message))

    def log_batch(self, stats):
        self.batch_stats.append(stats)


class FakeConfig:
    class Retry:
        max_retries = 1
        retry_delay = 0
        backoff_factor = 1

    class LLM:
        model = "fake-model"

    class Parallel:
        max_parallel_chapters = 2
        batch_word_limit = 800

    class SentenceSplit:
        max_parallel_splits = 2
        split_max_retries = 1
        min_word_count = 50

    retry = Retry()
    llm = LLM()
    parallel = Parallel()
    sentence_split = SentenceSplit()


class BrokenExecutor:
    def __init__(self):
        self.config = FakeConfig()
        self.logger = FakeLogger()

    async def execute_batch(self, _batch, stream_sink=None):
        raise RuntimeError()


class PipelineTests(unittest.TestCase):
    def _artifact_dir(self, name: str) -> Path:
        artifact_dir = Path(__file__).resolve().parent / "_artifacts" / name
        artifact_dir.mkdir(parents=True, exist_ok=True)
        for file_path in artifact_dir.iterdir():
            if file_path.is_file():
                file_path.unlink()
        return artifact_dir

    def _build_executor(self, llm, ctx_manager, logger):
        return TranslationExecutor(
            llm_client=llm,
            context_manager=ctx_manager,
            config=FakeConfig(),
            payload_codec=PAYLOAD_CODEC,
            logger=logger,
        )

    def test_build_chapter_payload_preview_serializes_sentences_as_yaml(self):
        task = ChapterTask(
            chapter_id="chapter_01",
            chapter_title="Chapter 1",
            elements=[
                DocumentElement(
                    id="elem_0001",
                    type=ElementType.PARAGRAPH,
                    source_text='He said "hi".',
                    sentences=['He said "hi".', r"Path C:\tmp"],
                )
            ],
        )

        preview = build_chapter_payload_preview(task, PAYLOAD_CODEC)
        parsed = yaml.safe_load(preview.payload_text)

        self.assertEqual(parsed[0]["id"], 1)
        self.assertEqual(parsed[0]["text"], 'He said "hi".\n')
        self.assertEqual(parsed[1]["id"], 2)
        self.assertEqual(parsed[1]["text"], "Path C:\\tmp")
        self.assertIn("text: |", preview.payload_text)

    def test_split_into_batches_resets_ids_for_each_batch(self):
        task = ChapterTask(
            chapter_id="chapter_01",
            chapter_title="Chapter 1",
            elements=[
                DocumentElement(
                    id="elem_0001",
                    type=ElementType.PARAGRAPH,
                    source_text="Alpha beta gamma.",
                    sentences=["Alpha beta gamma."],
                ),
                DocumentElement(
                    id="elem_0002",
                    type=ElementType.PARAGRAPH,
                    source_text="Delta epsilon zeta.",
                    sentences=["Delta epsilon zeta."],
                ),
            ],
        )

        batches = split_into_batches(task, PAYLOAD_CODEC, batch_word_limit=2)

        self.assertEqual(len(batches), 2)
        self.assertEqual(
            PAYLOAD_CODEC.parse_items(batches[0].input_text),
            [SentencePayloadItem(id=1, text="Alpha beta gamma.")],
        )
        self.assertEqual(
            PAYLOAD_CODEC.parse_items(batches[1].input_text),
            [SentencePayloadItem(id=1, text="Delta epsilon zeta.")],
        )

    def test_assemble_batch_result_uses_original_text_for_degraded_batch(self):
        heading = DocumentElement(
            id="elem_0000",
            type=ElementType.HEADING,
            source_text="# Heading",
            heading_level=1,
        )
        paragraph = DocumentElement(
            id="elem_0001",
            type=ElementType.PARAGRAPH,
            source_text="Hello world. Bye now.",
            sentences=["Hello world.", "Bye now."],
        )
        figure = DocumentElement(
            id="elem_0002",
            type=ElementType.FIGURE,
            source_text="![figure](x.png)",
        )
        task = ChapterTask(
            chapter_id="chapter_01",
            chapter_title="Chapter 1",
            elements=[heading, paragraph, figure],
        )
        batch = BatchTask(
            batch_id="chapter_01_batch_01",
            chapter_id="chapter_01",
            input_text=payload("Hello world.", "Bye now."),
            start_element_index=0,
            end_element_index=3,
            result=payload("Hello world.", "Bye now."),
            status=TaskStatus.DEGRADED,
        )

        assembled_text = _assemble_batch_result(task, batch, PAYLOAD_CODEC)

        self.assertEqual(
            assembled_text,
            "# Heading\n\nHello world. Bye now.\n\n![figure](x.png)",
        )

    def test_assemble_batch_result_pairs_translated_sentences_across_paragraphs(self):
        paragraph_one = DocumentElement(
            id="elem_0001",
            type=ElementType.PARAGRAPH,
            source_text="Hello world. Bye now.",
            sentences=["Hello world.", "Bye now."],
        )
        figure = DocumentElement(
            id="elem_0002",
            type=ElementType.FIGURE,
            source_text="![figure](x.png)",
        )
        paragraph_two = DocumentElement(
            id="elem_0003",
            type=ElementType.PARAGRAPH,
            source_text="Another paragraph.",
            sentences=["Another paragraph."],
        )
        task = ChapterTask(
            chapter_id="chapter_01",
            chapter_title="Chapter 1",
            elements=[paragraph_one, figure, paragraph_two],
        )
        batch = BatchTask(
            batch_id="chapter_01_batch_01",
            chapter_id="chapter_01",
            input_text=payload("Hello world.", "Bye now.", "Another paragraph."),
            start_element_index=0,
            end_element_index=3,
            result=payload("Hello CN.", "Bye CN.", "Another CN."),
            status=TaskStatus.COMPLETED,
        )

        assembled_text = _assemble_batch_result(task, batch, PAYLOAD_CODEC)

        self.assertEqual(
            assembled_text,
            "Hello world.\nHello CN.\nBye now.\nBye CN.\n\n![figure](x.png)\n\nAnother paragraph.\nAnother CN.",
        )

    def test_extract_translated_sentences_normalizes_whitespace(self):
        result = extract_translated_sentences(
            payload("One   translated\nline", "Second\tline"),
            PAYLOAD_CODEC,
        )
        self.assertEqual(result, ["One translated line", "Second line"])

    def test_validate_translation_requires_matching_yaml_items(self):
        validation = validate_translation(
            payload("A.", "B."),
            payload("CN A", "CN B"),
            PAYLOAD_CODEC,
        )
        self.assertTrue(validation.passed)
        self.assertEqual(validation.input_sentence_count, 2)
        self.assertEqual(validation.output_sentence_count, 2)

    def test_validate_translation_fails_when_sentence_count_differs(self):
        validation = validate_translation(
            payload("A.", "B."),
            payload("CN A"),
            PAYLOAD_CODEC,
        )
        self.assertFalse(validation.passed)
        self.assertIn("count", validation.errors[0])

    def test_validate_translation_fails_when_text_exists_outside_yaml(self):
        validation = validate_translation(
            payload("A."),
            payload("CN A") + "\ntrailing",
            PAYLOAD_CODEC,
        )
        self.assertFalse(validation.passed)
        self.assertTrue(any("YAML" in error for error in validation.errors))

    def test_validate_translation_fails_when_ids_do_not_match(self):
        validation = validate_translation(
            payload("A.", "B."),
            payload("CN A", "CN B", ids=[2, 1]),
            PAYLOAD_CODEC,
        )
        self.assertFalse(validation.passed)
        self.assertTrue(any("id does not match" in error for error in validation.errors))

    def test_validate_translation_fails_when_text_is_not_literal_block(self):
        validation = validate_translation(
            payload("A."),
            '- id: 1\n  text: "CN A"\n',
            PAYLOAD_CODEC,
        )
        self.assertFalse(validation.passed)
        self.assertTrue(any("literal block indicator" in error for error in validation.errors))

    def test_streaming_parse_emits_items_only_after_next_yaml_item_starts(self):
        expected_items = PAYLOAD_CODEC.parse_items(payload("A.", "B."))
        parser = StreamingParseResult(payload_codec=PAYLOAD_CODEC, expected_items=expected_items)
        translated = payload('CN "A"', r"Path C:\tmp")
        second_item_start = translated.index("- id: 2")
        second_item_line_end = translated.index("\n", second_item_start) + 1

        self.assertEqual(parser.feed(translated[:10]), [])
        self.assertEqual(parser.feed(translated[10:second_item_line_end]), ['CN "A"'])
        self.assertEqual(parser.feed(translated[second_item_line_end:]), [])
        self.assertTrue(parser.finalize().passed)

    def test_stream_sink_writes_incrementally_with_non_text_elements(self):
        artifact_dir = self._artifact_dir("stream_sink_incremental")
        file_path = artifact_dir / "stream_sink_incremental.md"
        writer = ChapterFileWriter(file_path=file_path)
        writer.init()

        task = ChapterTask(
            chapter_id="chapter_01",
            chapter_title="Chapter 1",
            elements=[
                DocumentElement(
                    id="elem_0000",
                    type=ElementType.HEADING,
                    source_text="# Heading",
                    heading_level=1,
                ),
                DocumentElement(
                    id="elem_0001",
                    type=ElementType.PARAGRAPH,
                    source_text="Hello. Bye.",
                    sentences=["Hello.", "Bye."],
                ),
                DocumentElement(
                    id="elem_0002",
                    type=ElementType.FIGURE,
                    source_text="![figure](x.png)",
                ),
                DocumentElement(
                    id="elem_0003",
                    type=ElementType.PARAGRAPH,
                    source_text="Another.",
                    sentences=["Another."],
                ),
            ],
        )
        batch = BatchTask(
            batch_id="chapter_01_batch_01",
            chapter_id="chapter_01",
            input_text=payload("Hello.", "Bye.", "Another."),
            start_element_index=0,
            end_element_index=4,
        )
        sink = ChapterBatchStreamSink(writer=writer, task=task, batch=batch)

        sink.start_attempt(1)
        self.assertEqual(file_path.read_text(encoding="utf-8"), "# Heading\n\n")

        sink.write_sentence("Hello CN.")
        self.assertEqual(file_path.read_text(encoding="utf-8"), "# Heading\n\nHello.\nHello CN.\n")

        sink.write_sentence("Bye CN.")
        self.assertEqual(
            file_path.read_text(encoding="utf-8"),
            "# Heading\n\nHello.\nHello CN.\nBye.\nBye CN.\n\n![figure](x.png)\n\n",
        )

        sink.write_sentence("Another CN.")
        sink.commit_attempt(1)
        self.assertEqual(
            file_path.read_text(encoding="utf-8"),
            "# Heading\n\nHello.\nHello CN.\nBye.\nBye CN.\n\n![figure](x.png)\n\nAnother.\nAnother CN.",
        )

    def test_execute_batch_rolls_back_failed_attempt_and_retries(self):
        artifact_dir = self._artifact_dir("execute_batch_retry")
        file_path = artifact_dir / "execute_batch_retry.md"
        writer = ChapterFileWriter(file_path=file_path)
        writer.init()

        task = ChapterTask(
            chapter_id="chapter_01",
            chapter_title="Chapter 1",
            elements=[
                DocumentElement(
                    id="elem_0001",
                    type=ElementType.PARAGRAPH,
                    source_text="A. B.",
                    sentences=["A.", "B."],
                )
            ],
        )
        batch = BatchTask(
            batch_id="chapter_01_batch_01",
            chapter_id="chapter_01",
            input_text=payload("A.", "B."),
            start_element_index=0,
            end_element_index=1,
        )
        sink = ChapterBatchStreamSink(writer=writer, task=task, batch=batch)
        llm = FakeStreamLLM(
            attempts=[
                [payload("CN A")],
                [payload("CN A", "CN B")[:18], payload("CN A", "CN B")[18:]],
            ]
        )
        ctx_manager = FakeContextManager()
        logger = FakeLogger()
        executor = self._build_executor(llm, ctx_manager, logger)

        stats = asyncio.run(executor.execute_batch(batch, stream_sink=sink))

        self.assertFalse(stats.degraded)
        self.assertEqual(stats.retry_count, 1)
        self.assertEqual(batch.status, TaskStatus.COMPLETED)
        self.assertEqual(file_path.read_text(encoding="utf-8"), "A.\nCN A\nB.\nCN B")
        self.assertEqual(len(ctx_manager.history), 1)
        self.assertEqual(batch.result, payload("CN A", "CN B"))

    def test_execute_batch_degraded_output_does_not_update_history(self):
        artifact_dir = self._artifact_dir("execute_batch_degraded")
        file_path = artifact_dir / "execute_batch_degraded.md"
        writer = ChapterFileWriter(file_path=file_path)
        writer.init()

        task = ChapterTask(
            chapter_id="chapter_01",
            chapter_title="Chapter 1",
            elements=[
                DocumentElement(
                    id="elem_0001",
                    type=ElementType.PARAGRAPH,
                    source_text="A. B.",
                    sentences=["A.", "B."],
                )
            ],
        )
        batch = BatchTask(
            batch_id="chapter_01_batch_01",
            chapter_id="chapter_01",
            input_text=payload("A.", "B."),
            start_element_index=0,
            end_element_index=1,
        )
        sink = ChapterBatchStreamSink(writer=writer, task=task, batch=batch)
        llm = FakeStreamLLM(attempts=[[payload("CN A")], [payload("CN A")]])
        ctx_manager = FakeContextManager()
        logger = FakeLogger()
        executor = self._build_executor(llm, ctx_manager, logger)

        stats = asyncio.run(executor.execute_batch(batch, stream_sink=sink))

        self.assertTrue(stats.degraded)
        self.assertEqual(batch.status, TaskStatus.DEGRADED)
        self.assertEqual(file_path.read_text(encoding="utf-8"), "A. B.")
        self.assertEqual(ctx_manager.history, [])

    def test_execute_batch_streaming_records_token_usage(self):
        artifact_dir = self._artifact_dir("execute_batch_usage")
        file_path = artifact_dir / "execute_batch_usage.md"
        writer = ChapterFileWriter(file_path=file_path)
        writer.init()

        task = ChapterTask(
            chapter_id="chapter_01",
            chapter_title="Chapter 1",
            elements=[
                DocumentElement(
                    id="elem_0001",
                    type=ElementType.PARAGRAPH,
                    source_text="A. B.",
                    sentences=["A.", "B."],
                )
            ],
        )
        batch = BatchTask(
            batch_id="chapter_01_batch_01",
            chapter_id="chapter_01",
            input_text=payload("A.", "B."),
            start_element_index=0,
            end_element_index=1,
        )
        sink = ChapterBatchStreamSink(writer=writer, task=task, batch=batch)
        llm = FakeStreamLLM(
            attempts=[[payload("CN A", "CN B")[:16], payload("CN A", "CN B")[16:]]],
            usages=[(12, 8)],
        )
        ctx_manager = FakeContextManager()
        logger = FakeLogger()
        executor = self._build_executor(llm, ctx_manager, logger)

        stats = asyncio.run(executor.execute_batch(batch, stream_sink=sink))

        self.assertEqual(stats.input_tokens, 12)
        self.assertEqual(stats.output_tokens, 8)
        self.assertEqual(stats.total_tokens, 20)

    def test_run_pipeline_writes_reference_chapter_without_translation(self):
        artifact_dir = self._artifact_dir("reference_passthrough")
        chapter_dir = artifact_dir / "chapters"
        ast = parse_markdown(
            "\n".join(
                [
                    "# Intro",
                    "A. B.",
                    "# References",
                    "[1] First reference.",
                ]
            )
        )
        mark_elements_to_skip_translation(ast, find_reference_section_element_ids(ast))

        llm = FakeStreamLLM(attempts=[[payload("CN A", "CN B")]])
        ctx_manager = FakeContextManager()
        logger = FakeLogger()
        executor = self._build_executor(llm, ctx_manager, logger)

        chapter_tasks = asyncio.run(
            run_pipeline(
                ast=ast,
                llm_split_func=lambda text: [text],
                executor=executor,
                config=FakeConfig(),
                payload_codec=PAYLOAD_CODEC,
                chapter_dir=chapter_dir,
                log=logger,
            )
        )

        self.assertEqual(llm.call_count, 1)
        self.assertEqual(len(chapter_tasks), 2)
        self.assertEqual(
            (chapter_dir / "chapter_02_translated.md").read_text(encoding="utf-8"),
            "# References\n\n[1] First reference.",
        )
        self.assertEqual(chapter_tasks[1].result_text, "# References\n\n[1] First reference.")
        self.assertEqual(chapter_tasks[1].status, TaskStatus.COMPLETED)

    def test_run_pipeline_degrades_when_executor_raises_unexpectedly(self):
        artifact_dir = self._artifact_dir("unexpected_executor_exception")
        chapter_dir = artifact_dir / "chapters"
        ast = parse_markdown("# Intro\nA. B.")
        executor = BrokenExecutor()
        logger = FakeLogger()

        chapter_tasks = asyncio.run(
            run_pipeline(
                ast=ast,
                llm_split_func=lambda text: [text],
                executor=executor,
                config=FakeConfig(),
                payload_codec=PAYLOAD_CODEC,
                chapter_dir=chapter_dir,
                log=logger,
            )
        )

        chapter_file = chapter_dir / "chapter_01_translated.md"
        self.assertTrue(chapter_file.exists())
        self.assertEqual(chapter_file.read_text(encoding="utf-8"), "# Intro\n\nA. B.")
        self.assertEqual(chapter_tasks[0].status, TaskStatus.DEGRADED)
        self.assertEqual(chapter_tasks[0].result_text, "# Intro\n\nA. B.")

    def test_run_pipeline_degrades_when_stream_sink_write_raises(self):
        artifact_dir = self._artifact_dir("stream_sink_write_exception")
        chapter_dir = artifact_dir / "chapters"
        ast = parse_markdown("# Intro\nA. B.")

        llm = FakeStreamLLM(attempts=[[payload("CN A", "CN B")]])
        ctx_manager = FakeContextManager()
        logger = FakeLogger()
        executor = self._build_executor(llm, ctx_manager, logger)

        original_append_fragment = ChapterFileWriter.append_fragment

        def broken_append_fragment(self, text: str) -> None:
            if "CN B" in text:
                raise RuntimeError("disk full")
            return original_append_fragment(self, text)

        with patch.object(ChapterFileWriter, "append_fragment", new=broken_append_fragment):
            chapter_tasks = asyncio.run(
                run_pipeline(
                    ast=ast,
                    llm_split_func=lambda text: [text],
                    executor=executor,
                    config=FakeConfig(),
                    payload_codec=PAYLOAD_CODEC,
                    chapter_dir=chapter_dir,
                    log=logger,
                )
            )

        chapter_file = chapter_dir / "chapter_01_translated.md"
        self.assertTrue(chapter_file.exists())
        self.assertEqual(chapter_file.read_text(encoding="utf-8"), "# Intro\n\nA. B.")
        self.assertEqual(chapter_tasks[0].status, TaskStatus.DEGRADED)
        self.assertEqual(chapter_tasks[0].result_text, "# Intro\n\nA. B.")


if __name__ == "__main__":
    unittest.main()
