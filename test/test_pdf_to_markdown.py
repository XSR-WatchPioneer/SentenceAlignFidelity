import io
import shutil
import unittest
import zipfile
from base64 import b64encode
from pathlib import Path
from unittest.mock import patch

from src.config import load_config
from src.pdf_to_markdown_glm import convert_pdfs_with_glm_ocr
from src.pdf_to_markdown_mineru import convert_pdfs_with_mineru


def build_full_md_zip(markdown_text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("result/full.md", markdown_text)
    return buffer.getvalue()


def build_full_md_zip_with_assets(markdown_text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("result/full.md", markdown_text)
        archive.writestr("result/images/example.jpg", b"fake-image-bytes")
        archive.writestr("result/layout.json", '{"debug": true}')
    return buffer.getvalue()


class PdfToMarkdownTests(unittest.TestCase):
    def _artifact_dir(self, name: str) -> Path:
        artifact_dir = Path(__file__).resolve().parent / "_artifacts" / name
        artifact_dir.mkdir(parents=True, exist_ok=True)
        for path in artifact_dir.iterdir():
            if path.is_file():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
        return artifact_dir

    def _make_pdf(self, root: Path, name: str) -> Path:
        pdf_path = root / name
        pdf_path.write_bytes(b"%PDF-1.4\nfake pdf\n")
        return pdf_path

    def test_mineru_successfully_writes_full_md(self):
        root = self._artifact_dir("mineru_success")
        pdf_path = self._make_pdf(root, "paper.pdf")
        config = load_config(overrides={"pdf_to_markdown": {"provider": "mineru"}})

        with (
            patch(
                "src.pdf_to_markdown_mineru._request_json",
                side_effect=[
                    {
                        "data": {
                            "batch_id": "batch-1",
                            "file_urls": ["https://upload.example/1"],
                        }
                    },
                    {
                        "data": {
                            "extract_result": [
                                {
                                    "file_name": "paper.pdf",
                                    "state": "done",
                                    "full_zip_url": "https://download.example/1.zip",
                                }
                            ]
                        }
                    },
                ],
            ),
            patch("src.pdf_to_markdown_mineru._upload_file"),
            patch(
                "src.pdf_to_markdown_mineru._request_bytes",
                return_value=build_full_md_zip("# Parsed"),
            ),
        ):
            result = convert_pdfs_with_mineru([pdf_path], config)

        self.assertEqual(len(result.successes), 1)
        self.assertEqual(len(result.failures), 0)
        self.assertEqual(pdf_path.with_suffix(".md").read_text(encoding="utf-8"), "# Parsed")

    def test_mineru_also_extracts_images_next_to_markdown(self):
        root = self._artifact_dir("mineru_assets")
        pdf_path = self._make_pdf(root, "paper.pdf")
        config = load_config(overrides={"pdf_to_markdown": {"provider": "mineru"}})

        with (
            patch(
                "src.pdf_to_markdown_mineru._request_json",
                side_effect=[
                    {
                        "data": {
                            "batch_id": "batch-1",
                            "file_urls": ["https://upload.example/1"],
                        }
                    },
                    {
                        "data": {
                            "extract_result": [
                                {
                                    "file_name": "paper.pdf",
                                    "state": "done",
                                    "full_zip_url": "https://download.example/1.zip",
                                }
                            ]
                        }
                    },
                ],
            ),
            patch("src.pdf_to_markdown_mineru._upload_file"),
            patch(
                "src.pdf_to_markdown_mineru._request_bytes",
                return_value=build_full_md_zip_with_assets("![](images/example.jpg)"),
            ),
        ):
            result = convert_pdfs_with_mineru([pdf_path], config)

        self.assertEqual(len(result.successes), 1)
        self.assertTrue((root / "images" / "example.jpg").exists())
        self.assertFalse((root / "layout.json").exists())
        self.assertEqual(
            pdf_path.with_suffix(".md").read_text(encoding="utf-8"),
            "![](images/example.jpg)",
        )

    def test_mineru_keeps_processing_when_one_pdf_fails(self):
        root = self._artifact_dir("mineru_partial_failure")
        pdf_one = self._make_pdf(root, "a.pdf")
        pdf_two = self._make_pdf(root, "b.pdf")
        config = load_config(overrides={"pdf_to_markdown": {"provider": "mineru"}})

        with (
            patch(
                "src.pdf_to_markdown_mineru._request_json",
                side_effect=[
                    {
                        "data": {
                            "batch_id": "batch-1",
                            "file_urls": [
                                "https://upload.example/1",
                                "https://upload.example/2",
                            ],
                        }
                    },
                    {
                        "data": {
                            "extract_result": [
                                {
                                    "file_name": "a.pdf",
                                    "state": "failed",
                                    "err_msg": "解析失败",
                                },
                                {
                                    "file_name": "b.pdf",
                                    "state": "done",
                                    "full_zip_url": "https://download.example/2.zip",
                                },
                            ]
                        }
                    },
                ],
            ),
            patch("src.pdf_to_markdown_mineru._upload_file"),
            patch(
                "src.pdf_to_markdown_mineru._request_bytes",
                return_value=build_full_md_zip("B markdown"),
            ),
        ):
            result = convert_pdfs_with_mineru([pdf_one, pdf_two], config)

        self.assertEqual(len(result.successes), 1)
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(result.successes[0].source_pdf, pdf_two.resolve())
        self.assertIn("MinerU", result.failures[0].error)
        self.assertEqual(pdf_two.with_suffix(".md").read_text(encoding="utf-8"), "B markdown")

    def test_glm_ocr_successfully_writes_markdown(self):
        root = self._artifact_dir("glm_success")
        pdf_path = self._make_pdf(root, "paper.pdf")
        config = load_config(overrides={"pdf_to_markdown": {"provider": "glm_ocr"}})

        with patch(
            "src.pdf_to_markdown_glm._request_json",
            return_value={"data": {"md_results": "# OCR Markdown"}},
        ):
            result = convert_pdfs_with_glm_ocr([pdf_path], config)

        self.assertEqual(len(result.successes), 1)
        self.assertEqual(pdf_path.with_suffix(".md").read_text(encoding="utf-8"), "# OCR Markdown")

    def test_glm_ocr_sends_pdf_as_data_url(self):
        root = self._artifact_dir("glm_data_url")
        pdf_path = self._make_pdf(root, "paper.pdf")
        config = load_config(overrides={"pdf_to_markdown": {"provider": "glm_ocr"}})

        with patch(
            "src.pdf_to_markdown_glm._request_json",
            return_value={"data": {"md_results": "# OCR Markdown"}},
        ) as request_json:
            convert_pdfs_with_glm_ocr([pdf_path], config)

        payload = request_json.call_args.kwargs["payload"]
        self.assertEqual(
            payload["file"],
            f"data:application/pdf;base64,{b64encode(pdf_path.read_bytes()).decode('ascii')}",
        )

    def test_glm_ocr_marks_empty_markdown_as_failure(self):
        root = self._artifact_dir("glm_empty")
        pdf_path = self._make_pdf(root, "paper.pdf")
        config = load_config(overrides={"pdf_to_markdown": {"provider": "glm_ocr"}})

        with patch(
            "src.pdf_to_markdown_glm._request_json",
            return_value={"data": {"md_results": ""}},
        ):
            result = convert_pdfs_with_glm_ocr([pdf_path], config)

        self.assertEqual(len(result.successes), 0)
        self.assertEqual(len(result.failures), 1)
        self.assertIn("valid Markdown content", result.failures[0].error)


if __name__ == "__main__":
    unittest.main()
