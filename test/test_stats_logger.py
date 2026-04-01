import json
import unittest
from pathlib import Path

from src.stats_logger import BatchStats, StatsLogger, build_validation_error_record


class StatsLoggerTests(unittest.TestCase):
    def test_split_and_translation_tokens_are_tracked_separately(self):
        artifact_dir = Path(__file__).resolve().parent / "_artifacts"
        artifact_dir.mkdir(exist_ok=True)

        logger = StatsLogger(task_id="stats_test", log_dir=artifact_dir, level="ERROR")
        logger.start()

        logger.log_split_usage(10, 2)
        logger.log_split_usage(5, 1)

        logger.log_batch(
            BatchStats(
                chapter_id="chapter_01",
                batch_id="chapter_01_batch_01",
                input_tokens=20,
                output_tokens=30,
                retry_count=1,
            )
        )

        logger.finish()

        self.assertEqual(logger.stats.split_input_tokens, 15)
        self.assertEqual(logger.stats.split_output_tokens, 3)
        self.assertEqual(logger.stats.split_total_tokens, 18)

        self.assertEqual(logger.stats.translation_input_tokens, 20)
        self.assertEqual(logger.stats.translation_output_tokens, 30)
        self.assertEqual(logger.stats.translation_total_tokens, 50)

        self.assertEqual(logger.stats.total_input_tokens, 35)
        self.assertEqual(logger.stats.total_output_tokens, 33)
        self.assertEqual(logger.stats.total_tokens, 68)
        self.assertEqual(logger.stats.split_api_calls, 2)
        self.assertEqual(logger.stats.translation_api_calls, 2)
        self.assertEqual(logger.stats.total_api_calls, 4)

    def test_validation_errors_are_persisted_to_json_array(self):
        artifact_dir = Path(__file__).resolve().parent / "_artifacts"
        artifact_dir.mkdir(exist_ok=True)
        val_error_path = artifact_dir / "val_error.json"
        if val_error_path.exists():
            val_error_path.unlink()

        logger = StatsLogger(task_id="stats_test", log_dir=artifact_dir, level="ERROR")

        logger.log_validation_error(
            build_validation_error_record(
                task_id=logger.task_id,
                chapter_id="chapter_01",
                batch_id="chapter_01_batch_01",
                attempt=1,
                model="test-model",
                input_text='[{"id":1,"text":"source"}]',
                messages=[
                    {"role": "system", "content": "translation system"},
                    {"role": "user", "content": "translation input"},
                ],
                llm_response='[{"id":1,"text":"bad"}]',
                failure_reason="validation failed",
                input_sentence_count=1,
                output_sentence_count=0,
                failure_stage="validation",
            )
        )
        logger.log_validation_error(
            build_validation_error_record(
                task_id=logger.task_id,
                chapter_id="chapter_01",
                batch_id="chapter_01_batch_01",
                attempt=2,
                model="test-model",
                input_text='[{"id":1,"text":"source"}]',
                messages=[{"role": "user", "content": "retry translation input"}],
                llm_response='[{"id":1,"text":"still bad"},{"id":2,"text":"extra"}]',
                failure_reason="stream validation failed",
                input_sentence_count=1,
                output_sentence_count=2,
                failure_stage="stream_finalize",
            )
        )

        self.assertTrue(val_error_path.exists())
        data = json.loads(val_error_path.read_text(encoding="utf-8"))
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0]["messages"][0]["content"], "translation system")
        self.assertEqual(data[1]["llm_response"], '[{"id":1,"text":"still bad"},{"id":2,"text":"extra"}]')
        self.assertEqual(data[1]["failure_stage"], "stream_finalize")


if __name__ == "__main__":
    unittest.main()
