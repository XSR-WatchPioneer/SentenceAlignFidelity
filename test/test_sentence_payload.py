import unittest

import yaml

from src.sentence_payload import SentencePayloadCodec, SentencePayloadItem


class SentencePayloadCodecTests(unittest.TestCase):
    def test_serialize_items_uses_literal_blocks_for_special_text(self):
        codec = SentencePayloadCodec()
        payload_text = codec.serialize_items(
            [
                SentencePayloadItem(
                    id=1,
                    text='He said "hi". Path C:\\tmp. Formula $x^2$.',
                ),
                SentencePayloadItem(
                    id=2,
                    text="Email: test@example.com\nSecond line stays separate.",
                ),
            ]
        )

        self.assertEqual(payload_text.count("text: |"), 2)
        parsed = codec.parse_items(payload_text)
        self.assertEqual(
            parsed,
            [
                SentencePayloadItem(
                    id=1,
                    text='He said "hi". Path C:\\tmp. Formula $x^2$.',
                ),
                SentencePayloadItem(
                    id=2,
                    text="Email: test@example.com\nSecond line stays separate.",
                ),
            ],
        )

        loaded = yaml.safe_load(payload_text)
        self.assertEqual(loaded[0]["text"], 'He said "hi". Path C:\\tmp. Formula $x^2$.\n')
        self.assertEqual(
            loaded[1]["text"],
            "Email: test@example.com\nSecond line stays separate.",
        )

    def test_serialize_items_strips_unsafe_control_characters(self):
        codec = SentencePayloadCodec()
        payload_text = codec.serialize_items(
            [
                SentencePayloadItem(
                    id=1,
                    text="Bad\x03 control.",
                )
            ]
        )

        self.assertNotIn("\x03", payload_text)
        self.assertEqual(
            codec.parse_items(payload_text),
            [SentencePayloadItem(id=1, text="Bad control.")],
        )

    def test_parse_items_tolerates_unsafe_control_characters_in_payload_text(self):
        codec = SentencePayloadCodec()
        payload_text = "- id: 1\n  text: |\n    Bad\x03 control.\n"

        parsed = codec.parse_items(payload_text)

        self.assertEqual(parsed, [SentencePayloadItem(id=1, text="Bad control.")])


if __name__ == "__main__":
    unittest.main()
