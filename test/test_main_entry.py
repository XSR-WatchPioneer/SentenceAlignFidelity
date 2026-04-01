import unittest
from pathlib import Path
from unittest.mock import patch

import main
from src.config import load_config
from src.pdf_to_markdown import PDFConversionBatchResult


class MainEntryTests(unittest.TestCase):
    def _artifact_dir(self, name: str) -> Path:
        artifact_dir = Path(__file__).resolve().parent / "_artifacts" / name
        artifact_dir.mkdir(parents=True, exist_ok=True)
        for path in artifact_dir.iterdir():
            if path.is_file():
                path.unlink()
        return artifact_dir

    def _write_file(self, root: Path, name: str, content: str | bytes) -> Path:
        file_path = root / name
        if isinstance(content, bytes):
            file_path.write_bytes(content)
        else:
            file_path.write_text(content, encoding="utf-8")
        return file_path

    def test_process_input_files_runs_serially_in_input_order(self):
        root = self._artifact_dir("serial_order")
        pdf_one = self._write_file(root, "paper_a.pdf", b"%PDF-1.4")
        pdf_one_md = self._write_file(root, "paper_a.md", "# parsed a")
        pdf_two = self._write_file(root, "paper_b.pdf", b"%PDF-1.4")
        pdf_two_md = self._write_file(root, "paper_b.md", "# parsed b")
        markdown_path = self._write_file(root, "note.md", "# note")
        config = load_config()

        translated_calls: list[Path] = []
        conversion_calls: list[list[Path]] = []

        def fake_convert(pdf_paths, cfg, logger=None):
            conversion_calls.append([Path(path).resolve() for path in pdf_paths])
            result = PDFConversionBatchResult()
            source_pdf = Path(pdf_paths[0]).resolve()
            if source_pdf == pdf_one.resolve():
                result.add_success(pdf_one, pdf_one_md)
            elif source_pdf == pdf_two.resolve():
                result.add_success(pdf_two, pdf_two_md)
            return result

        async def fake_process_markdown_file(markdown_file, config_path=None, config=None):
            translated_calls.append(Path(markdown_file).resolve())
            return Path(markdown_file).resolve().with_name(
                f"{Path(markdown_file).stem}_translated.md"
            )

        with (
            patch("main.load_config", return_value=config),
            patch("main.convert_pdfs_to_markdown", side_effect=fake_convert),
            patch("main.process_markdown_file", side_effect=fake_process_markdown_file),
        ):
            summary = main.process_input_files([pdf_one, pdf_two, markdown_path])

        self.assertEqual(conversion_calls, [[pdf_one.resolve()], [pdf_two.resolve()]])
        self.assertEqual(
            translated_calls,
            [pdf_one_md.resolve(), pdf_two_md.resolve(), markdown_path.resolve()],
        )
        self.assertEqual(len(summary["translated_outputs"]), 3)
        self.assertEqual(summary["failures"], [])
        self.assertEqual(
            summary["markdown_inputs"],
            [pdf_one_md.resolve(), pdf_two_md.resolve(), markdown_path.resolve()],
        )

    def test_process_input_files_records_conversion_failure_and_continues(self):
        root = self._artifact_dir("conversion_failure_continue")
        pdf_fail = self._write_file(root, "paper_fail.pdf", b"%PDF-1.4")
        pdf_ok = self._write_file(root, "paper_ok.pdf", b"%PDF-1.4")
        pdf_ok_md = self._write_file(root, "paper_ok.md", "# parsed ok")
        markdown_path = self._write_file(root, "note.md", "# note")
        config = load_config()
        config.pdf_to_markdown.continue_on_error = True

        translated_calls: list[Path] = []
        conversion_calls: list[list[Path]] = []

        def fake_convert(pdf_paths, cfg, logger=None):
            conversion_calls.append([Path(path).resolve() for path in pdf_paths])
            result = PDFConversionBatchResult()
            source_pdf = Path(pdf_paths[0]).resolve()
            if source_pdf == pdf_fail.resolve():
                result.add_failure(pdf_fail, "MinerU 解析失败")
            elif source_pdf == pdf_ok.resolve():
                result.add_success(pdf_ok, pdf_ok_md)
            return result

        async def fake_process_markdown_file(markdown_file, config_path=None, config=None):
            translated_calls.append(Path(markdown_file).resolve())
            return Path(markdown_file).resolve().with_name(
                f"{Path(markdown_file).stem}_translated.md"
            )

        with (
            patch("main.load_config", return_value=config),
            patch("main.convert_pdfs_to_markdown", side_effect=fake_convert),
            patch("main.process_markdown_file", side_effect=fake_process_markdown_file),
        ):
            summary = main.process_input_files([pdf_fail, pdf_ok, markdown_path])

        self.assertEqual(conversion_calls, [[pdf_fail.resolve()], [pdf_ok.resolve()]])
        self.assertEqual(
            translated_calls,
            [pdf_ok_md.resolve(), markdown_path.resolve()],
        )
        self.assertEqual(len(summary["failures"]), 1)
        self.assertIn("MinerU 解析失败", summary["failures"][0][1])


if __name__ == "__main__":
    unittest.main()
