import asyncio
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from src.heading_corrector import correct_headings
from src.markdown_parser import DocumentElement, ElementType
from src.sentence_payload import SentencePayloadCodec
from src.sentence_splitter import LLMSplitResult, split_element_sentences
from src.stats_logger import StatsLogger
from src.validator import execute_stream_with_retry


PAYLOAD_CODEC = SentencePayloadCodec()


def payload(*texts: str) -> str:
    return PAYLOAD_CODEC.serialize_items(PAYLOAD_CODEC.build_items(list(texts)))


class ValidationLoggingTests(unittest.TestCase):
    def _artifact_dir(self, name: str) -> Path:
        artifact_dir = Path(__file__).resolve().parent / "_artifacts" / name
        artifact_dir.mkdir(parents=True, exist_ok=True)

        for file_path in artifact_dir.iterdir():
            if file_path.is_file():
                file_path.unlink()

        return artifact_dir

    def test_sentence_split_validation_failure_is_persisted(self):
        artifact_dir = self._artifact_dir("sentence_split_validation")
        logger = StatsLogger(task_id="split_validation_test", log_dir=artifact_dir, level="ERROR")
        element = DocumentElement(
            id="elem_0001",
            type=ElementType.PARAGRAPH,
            source_text="This paragraph cites [1] and should stay exactly the same.",
            chapter_id="chapter_01",
        )
        messages = [
            {"role": "system", "content": "split system"},
            {"role": "user", "content": "split user prompt"},
        ]

        async def bad_llm_split(_text: str) -> LLMSplitResult:
            return LLMSplitResult(
                sentences=["This paragraph was changed."],
                messages=messages,
                raw_response="This paragraph was changed.",
                model="split-model",
            )

        asyncio.run(
            split_element_sentences(
                element=element,
                llm_split_func=bad_llm_split,
                semaphore=asyncio.Semaphore(1),
                max_retries=0,
                min_word_count=1,
                logger_inst=logger,
            )
        )

        val_error_path = artifact_dir / "val_error.json"
        self.assertEqual(
            element.sentences,
            ["This paragraph cites [1] and should stay exactly the same."],
        )
        self.assertTrue(val_error_path.exists())

        data = json.loads(val_error_path.read_text(encoding="utf-8"))
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["messages"], messages)
        self.assertEqual(data[0]["llm_response"], "This paragraph was changed.")
        self.assertEqual(data[0]["failure_stage"], "sentence_split_validation")

    def test_heading_correction_validation_failure_is_persisted(self):
        artifact_dir = self._artifact_dir("heading_validation")
        logger = StatsLogger(task_id="heading_validation_test", log_dir=artifact_dir, level="ERROR")
        prompts = SimpleNamespace(
            system="heading system",
            user="Please adjust heading levels only.\n{headings}",
            rebalance_top_level_headings=False,
        )
        markdown_text = "# Title\n\n## Section"

        class FakeLLM:
            model = "heading-model"

            async def call(self, _messages, temperature=0.1):
                return "# Changed Title", 0, 0

        result = asyncio.run(
            correct_headings(
                markdown_text,
                FakeLLM(),
                prompts=prompts,
                max_retries=0,
                logger=logger,
            )
        )

        val_error_path = artifact_dir / "val_error.json"
        self.assertEqual(result, markdown_text)
        self.assertTrue(val_error_path.exists())

        data = json.loads(val_error_path.read_text(encoding="utf-8"))
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["messages"][0]["content"], "heading system")
        self.assertEqual(data[0]["llm_response"], "# Changed Title")
        self.assertEqual(data[0]["failure_stage"], "heading_correction_validation")

    def test_heading_correction_uses_configured_prompt_verbatim(self):
        artifact_dir = self._artifact_dir("heading_prompt_override")
        logger = StatsLogger(task_id="heading_prompt_override_test", log_dir=artifact_dir, level="ERROR")
        prompts = SimpleNamespace(
            system="custom heading system",
            user="Custom heading prompt.\n{headings}",
            preserve_original_title=False,
            rebalance_top_level_headings=False,
        )
        markdown_text = "# Title\n\n## Section"
        seen_messages = {}

        class FakeLLM:
            model = "heading-model"

            async def call(self, messages, temperature=0.1):
                seen_messages["messages"] = messages
                return "# Translated Title\n## Translated Section", 0, 0

        result = asyncio.run(
            correct_headings(
                markdown_text,
                FakeLLM(),
                prompts=prompts,
                max_retries=0,
                logger=logger,
            )
        )

        self.assertEqual(result, "# Translated Title\n\n## Translated Section")
        self.assertEqual(seen_messages["messages"][0]["content"], "custom heading system")
        self.assertTrue(seen_messages["messages"][1]["content"].startswith("Custom heading prompt.\n"))
        self.assertIn("# Title", seen_messages["messages"][1]["content"])

    def test_heading_correction_yaml_controls_output_strategy(self):
        artifact_dir = self._artifact_dir("heading_output_strategy")
        logger = StatsLogger(task_id="heading_output_strategy_test", log_dir=artifact_dir, level="ERROR")
        prompts = SimpleNamespace(
            system="custom heading system",
            user="Custom heading prompt.\n{headings}",
            preserve_original_title=True,
            rebalance_top_level_headings=False,
        )
        markdown_text = "# Title\n\n## Section"

        class FakeLLM:
            model = "heading-model"

            async def call(self, _messages, temperature=0.1):
                return "# Translated Title\n## Translated Section", 0, 0

        result = asyncio.run(
            correct_headings(
                markdown_text,
                FakeLLM(),
                prompts=prompts,
                max_retries=0,
                logger=logger,
            )
        )

        self.assertEqual(result, "# Translated Title Title\n\n## Translated Section Section")

    def test_split_and_translation_stream_failures_are_both_persisted(self):
        artifact_dir = self._artifact_dir("split_and_translation_validation")
        logger = StatsLogger(task_id="split_and_translation_test", log_dir=artifact_dir, level="ERROR")
        element = DocumentElement(
            id="elem_0001",
            type=ElementType.PARAGRAPH,
            source_text="This paragraph cites [1] and should stay exactly the same.",
            chapter_id="chapter_01",
        )

        async def bad_llm_split(_text: str) -> LLMSplitResult:
            return LLMSplitResult(
                sentences=["This paragraph was changed."],
                messages=[{"role": "user", "content": "split user prompt"}],
                raw_response="This paragraph was changed.",
                model="split-model",
            )

        asyncio.run(
            split_element_sentences(
                element=element,
                llm_split_func=bad_llm_split,
                semaphore=asyncio.Semaphore(1),
                max_retries=0,
                min_word_count=1,
                logger_inst=logger,
            )
        )

        async def bad_stream():
            yield payload("Only one translation")

        asyncio.run(
            execute_stream_with_retry(
                translate_func=lambda: bad_stream(),
                input_text=payload("A.", "B."),
                payload_codec=PAYLOAD_CODEC,
                on_sentence=lambda _sentence: None,
                max_retries=0,
                retry_delay=0,
                backoff_factor=1,
                logger=logger,
                batch_id="chapter_01_batch_01",
                chapter_id="chapter_01",
                model="translation-model",
                usage_getter=lambda: (10, 5),
                on_attempt_start=lambda _attempt: None,
                on_attempt_success=lambda _attempt: None,
                on_attempt_failure=lambda _attempt, _reason: None,
                on_degraded=lambda _text: None,
                llm_messages=[{"role": "user", "content": "translation user prompt"}],
            )
        )

        data = json.loads((artifact_dir / "val_error.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0]["failure_stage"], "sentence_split_validation")
        self.assertEqual(data[1]["failure_stage"], "stream_finalize")
        self.assertEqual(data[1]["batch_id"], "chapter_01_batch_01")

    def test_stream_render_exception_propagates_to_outer_pipeline(self):
        artifact_dir = self._artifact_dir("stream_render_exception")
        logger = StatsLogger(task_id="stream_render_exception", log_dir=artifact_dir, level="ERROR")
        seen = {"count": 0}

        async def two_sentence_stream():
            yield payload("CN A", "CN B")

        def on_sentence(_sentence: str) -> None:
            seen["count"] += 1
            if seen["count"] > 1:
                raise ValueError("renderer overflow")

        with self.assertRaisesRegex(ValueError, "renderer overflow"):
            asyncio.run(
                execute_stream_with_retry(
                    translate_func=lambda: two_sentence_stream(),
                    input_text=payload("A.", "B."),
                    payload_codec=PAYLOAD_CODEC,
                    on_sentence=on_sentence,
                    max_retries=0,
                    retry_delay=0,
                    backoff_factor=1,
                    logger=logger,
                    batch_id="chapter_02_batch_01",
                    chapter_id="chapter_02",
                    model="translation-model",
                    usage_getter=lambda: (12, 8),
                    on_attempt_start=lambda _attempt: None,
                    on_attempt_success=lambda _attempt: None,
                    on_attempt_failure=lambda _attempt, _reason: None,
                    on_degraded=lambda _text: None,
                    llm_messages=[{"role": "user", "content": "translation user prompt"}],
                )
            )

        self.assertFalse((artifact_dir / "val_error.json").exists())


if __name__ == "__main__":
    unittest.main()
