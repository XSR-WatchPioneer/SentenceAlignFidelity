import unittest

from src.config import load_config


class ConfigTests(unittest.TestCase):
    def test_translate_ref_defaults_to_false(self):
        config = load_config()

        self.assertFalse(config.translate_ref)

    def test_translate_ref_can_be_overridden(self):
        config = load_config(overrides={"translate_ref": True})

        self.assertTrue(config.translate_ref)

    def test_pdf_to_markdown_provider_can_be_loaded(self):
        config = load_config(overrides={"pdf_to_markdown": {"provider": "glm_ocr"}})

        self.assertEqual(config.pdf_to_markdown.provider, "glm_ocr")
        self.assertEqual(config.pdf_to_markdown.glm_ocr.model, "glm-ocr")

    def test_pdf_to_markdown_provider_must_be_valid(self):
        with self.assertRaises(ValueError) as context:
            load_config(overrides={"pdf_to_markdown": {"provider": "invalid"}})

        self.assertIn(
            "pdf_to_markdown.provider must be either mineru or glm_ocr",
            str(context.exception),
        )

    def test_mineru_api_key_is_required_when_provider_is_mineru(self):
        with self.assertRaises(ValueError) as context:
            load_config(
                overrides={
                    "pdf_to_markdown": {
                        "provider": "mineru",
                        "mineru": {"api_key": ""},
                    }
                }
            )

        self.assertIn("pdf_to_markdown.mineru.api_key cannot be empty", str(context.exception))

    def test_glm_api_key_is_required_when_provider_is_glm_ocr(self):
        with self.assertRaises(ValueError) as context:
            load_config(
                overrides={
                    "pdf_to_markdown": {
                        "provider": "glm_ocr",
                        "glm_ocr": {"api_key": ""},
                    }
                }
            )

        self.assertIn("pdf_to_markdown.glm_ocr.api_key cannot be empty", str(context.exception))


if __name__ == "__main__":
    unittest.main()
