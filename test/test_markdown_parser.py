import unittest

from src.markdown_parser import (
    ElementType,
    find_reference_section_element_ids,
    mark_elements_to_skip_translation,
    parse_markdown,
)


class MarkdownParserTests(unittest.TestCase):
    def test_reference_section_detection_is_case_insensitive_for_h1_titles(self):
        text = "\n".join(
            [
                "# Intro",
                "Body",
                "#  References  ",
                "[1] First reference.",
                "Second line.",
            ]
        )

        ast = parse_markdown(text)
        reference_ids = find_reference_section_element_ids(ast)

        self.assertEqual(reference_ids, {"elem_0003", "elem_0004", "elem_0005"})

    def test_mark_elements_to_skip_translation_disables_reference_paragraph_translation(self):
        text = "\n".join(
            [
                "# Intro",
                "Body",
                "# Reference",
                "[1] First reference.",
            ]
        )

        ast = parse_markdown(text)
        mark_elements_to_skip_translation(ast, find_reference_section_element_ids(ast))

        self.assertTrue(ast.elements[2].skip_translation)
        self.assertTrue(ast.elements[3].skip_translation)
        self.assertFalse(ast.elements[3].is_translatable)

    def test_html_block_is_not_parsed_as_translatable_paragraph(self):
        text = "\n".join(
            [
                "# Title",
                '<div class="note">',
                "Wrapped html content",
                "</div>",
                "Normal paragraph",
            ]
        )

        ast = parse_markdown(text)

        self.assertEqual(len(ast.elements), 3)
        self.assertEqual(ast.elements[0].type, ElementType.HEADING)
        self.assertEqual(ast.elements[1].type, ElementType.HTML_BLOCK)
        self.assertFalse(ast.elements[1].is_translatable)
        self.assertEqual(
            ast.elements[1].source_text,
            '<div class="note">\nWrapped html content\n</div>',
        )
        self.assertEqual(ast.elements[2].type, ElementType.PARAGRAPH)
        self.assertTrue(ast.elements[2].is_translatable)

    def test_nested_html_blocks_are_grouped_into_one_element(self):
        text = "\n".join(
            [
                "<div>",
                "<section>",
                "Nested content",
                "</section>",
                "</div>",
            ]
        )

        ast = parse_markdown(text)

        self.assertEqual(len(ast.elements), 1)
        self.assertEqual(ast.elements[0].type, ElementType.HTML_BLOCK)
        self.assertEqual(ast.elements[0].source_text, text)

    def test_image_line_keeps_following_caption_as_paragraph(self):
        text = "\n".join(
            [
                "![](images/8440ff14dd3e02d9a0eb55f9e1f1d6a525c644134cfbe76fe1133ccc2870aaf0.jpg)",
                "Fig. 4. A CPU exhaustion fault incurs abnormal jitters and high values in “total CPU usage”.",
            ]
        )

        ast = parse_markdown(text)

        self.assertEqual(len(ast.elements), 2)
        self.assertEqual(ast.elements[0].type, ElementType.FIGURE)
        self.assertEqual(
            ast.elements[0].source_text,
            "![](images/8440ff14dd3e02d9a0eb55f9e1f1d6a525c644134cfbe76fe1133ccc2870aaf0.jpg)",
        )
        self.assertEqual(ast.elements[1].type, ElementType.PARAGRAPH)
        self.assertTrue(ast.elements[1].is_translatable)
        self.assertEqual(
            ast.elements[1].source_text,
            "Fig. 4. A CPU exhaustion fault incurs abnormal jitters and high values in “total CPU usage”.",
        )


if __name__ == "__main__":
    unittest.main()
