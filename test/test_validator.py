import asyncio
import json
import unittest
from pathlib import Path

from src.sentence_payload import SentencePayloadCodec
from src.stats_logger import StatsLogger
from src.validator import execute_stream_with_retry, execute_with_retry


PAYLOAD_CODEC = SentencePayloadCodec()


def payload(*texts: str) -> str:
    return PAYLOAD_CODEC.serialize_items(PAYLOAD_CODEC.build_items(list(texts)))


class ValidatorTests(unittest.TestCase):
    def _artifact_dir(self, name: str) -> Path:
        artifact_dir = Path(__file__).resolve().parent / "_artifacts" / name
        artifact_dir.mkdir(parents=True, exist_ok=True)

        for file_path in artifact_dir.iterdir():
            if file_path.is_file():
                file_path.unlink()

        return artifact_dir

    def test_execute_with_retry_logs_validation_failure_context(self):
        artifact_dir = self._artifact_dir("validator_failure")
        logger = StatsLogger(task_id="validator_test", log_dir=artifact_dir, level="ERROR")
        messages = [
            {"role": "system", "content": "translation system"},
            {"role": "user", "content": payload("A.", "B.")},
        ]

        async def bad_translate():
            return payload("Only one sentence"), 12, 6

        result, stats = asyncio.run(
            execute_with_retry(
                translate_func=bad_translate,
                input_text=payload("A.", "B."),
                payload_codec=PAYLOAD_CODEC,
                max_retries=0,
                retry_delay=0,
                backoff_factor=1,
                logger=logger,
                batch_id="chapter_01_batch_01",
                chapter_id="chapter_01",
                model="test-model",
                llm_messages=messages,
            )
        )

        val_error_path = artifact_dir / "val_error.json"
        self.assertTrue(val_error_path.exists())
        data = json.loads(val_error_path.read_text(encoding="utf-8"))

        self.assertEqual(result, payload("A.", "B."))
        self.assertTrue(stats.degraded)
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["messages"], messages)
        self.assertEqual(data[0]["llm_response"], payload("Only one sentence"))
        self.assertIn("count", data[0]["failure_reason"])
        self.assertEqual(data[0]["failure_stage"], "validation")

    def test_execute_with_retry_does_not_log_plain_call_exception(self):
        artifact_dir = self._artifact_dir("validator_exception")
        logger = StatsLogger(task_id="validator_exception", log_dir=artifact_dir, level="ERROR")

        async def broken_translate():
            raise RuntimeError("network down")

        result, stats = asyncio.run(
            execute_with_retry(
                translate_func=broken_translate,
                input_text=payload("A."),
                payload_codec=PAYLOAD_CODEC,
                max_retries=0,
                retry_delay=0,
                backoff_factor=1,
                logger=logger,
                batch_id="chapter_01_batch_01",
                chapter_id="chapter_01",
                model="test-model",
                llm_messages=[{"role": "user", "content": payload("A.")}],
            )
        )

        self.assertEqual(result, payload("A."))
        self.assertTrue(stats.degraded)
        self.assertEqual(stats.failure_reason, "network down")
        self.assertFalse((artifact_dir / "val_error.json").exists())

    def test_execute_stream_with_retry_retries_until_success(self):
        artifact_dir = self._artifact_dir("stream_retry_success")
        logger = StatsLogger(task_id="stream_retry_success", log_dir=artifact_dir, level="ERROR")
        attempts = [
            [payload("Only one sentence")],
            ['- id: 1\n  text: "bad yaml"\n'],
            [payload("CN A", "CN B")],
        ]
        state = {"index": 0}

        async def translate():
            chunks = attempts[state["index"]]
            state["index"] += 1
            for chunk in chunks:
                yield chunk

        result, stats = asyncio.run(
            execute_stream_with_retry(
                translate_func=lambda: translate(),
                input_text=payload("A.", "B."),
                payload_codec=PAYLOAD_CODEC,
                on_sentence=lambda _sentence: None,
                max_retries=2,
                retry_delay=0,
                backoff_factor=1,
                logger=logger,
                batch_id="chapter_01_batch_01",
                chapter_id="chapter_01",
                model="test-model",
                usage_getter=lambda: (10, 5),
                on_attempt_start=lambda _attempt: None,
                on_attempt_success=lambda _attempt: None,
                on_attempt_failure=lambda _attempt, _reason: None,
                on_degraded=lambda _text: None,
                llm_messages=[{"role": "user", "content": payload("A.", "B.")}],
            )
        )

        self.assertEqual(result, payload("CN A", "CN B"))
        self.assertFalse(stats.degraded)
        self.assertEqual(stats.retry_count, 2)

        data = json.loads((artifact_dir / "val_error.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0]["attempt"], 1)
        self.assertEqual(data[1]["attempt"], 2)
        self.assertTrue(all(item["failure_stage"] == "stream_finalize" for item in data))

    def test_execute_stream_with_retry_degrades_only_after_exhausting_retries(self):
        artifact_dir = self._artifact_dir("stream_retry_exhausted")
        logger = StatsLogger(task_id="stream_retry_exhausted", log_dir=artifact_dir, level="ERROR")
        attempt_counter = {"count": 0}

        async def translate():
            attempt_counter["count"] += 1
            yield payload("Only one sentence")

        result, stats = asyncio.run(
            execute_stream_with_retry(
                translate_func=lambda: translate(),
                input_text=payload("A.", "B."),
                payload_codec=PAYLOAD_CODEC,
                on_sentence=lambda _sentence: None,
                max_retries=2,
                retry_delay=0,
                backoff_factor=1,
                logger=logger,
                batch_id="chapter_01_batch_02",
                chapter_id="chapter_01",
                model="test-model",
                usage_getter=lambda: (8, 4),
                on_attempt_start=lambda _attempt: None,
                on_attempt_success=lambda _attempt: None,
                on_attempt_failure=lambda _attempt, _reason: None,
                on_degraded=lambda _text: None,
                llm_messages=[{"role": "user", "content": payload("A.", "B.")}],
            )
        )

        self.assertEqual(attempt_counter["count"], 3)
        self.assertEqual(result, payload("A.", "B."))
        self.assertTrue(stats.degraded)
        self.assertEqual(stats.retry_count, 2)
        self.assertIn("count", stats.failure_reason)

        data = json.loads((artifact_dir / "val_error.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data), 3)
        self.assertEqual([item["attempt"] for item in data], [1, 2, 3])

    def test_execute_stream_with_retry_accepts_input_payload_with_control_character(self):
        artifact_dir = self._artifact_dir("stream_input_control_char")
        logger = StatsLogger(task_id="stream_input_control_char", log_dir=artifact_dir, level="ERROR")
        input_text = "- id: 1\n  text: |\n    Bad\x03 input.\n"

        async def translate():
            yield payload("CN ok")

        result, stats = asyncio.run(
            execute_stream_with_retry(
                translate_func=lambda: translate(),
                input_text=input_text,
                payload_codec=PAYLOAD_CODEC,
                on_sentence=lambda _sentence: None,
                max_retries=2,
                retry_delay=0,
                backoff_factor=1,
                logger=logger,
                batch_id="chapter_01_batch_03",
                chapter_id="chapter_01",
                model="test-model",
                usage_getter=lambda: (6, 4),
                on_attempt_start=lambda _attempt: None,
                on_attempt_success=lambda _attempt: None,
                on_attempt_failure=lambda _attempt, _reason: None,
                on_degraded=lambda _text: None,
                llm_messages=[{"role": "user", "content": "translate"}],
            )
        )

        self.assertEqual(result, payload("CN ok"))
        self.assertFalse(stats.degraded)
        self.assertEqual(stats.retry_count, 0)
        self.assertFalse((artifact_dir / "val_error.json").exists())


if __name__ == "__main__":
    unittest.main()
