import asyncio
import io
import sys
from pathlib import Path

from src.chapter_scheduler import build_chapter_payload_preview, create_chapter_tasks, split_into_batches
from src.markdown_parser import parse_markdown
from src.sentence_payload import SentencePayloadCodec
from src.sentence_splitter import split_all_elements_async


sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PAYLOAD_CODEC = SentencePayloadCodec()


async def _mock_llm_split(text: str) -> list[str]:
    return [text]


def main() -> None:
    test_file = Path(__file__).resolve().parent / "_artifacts" / "translate_smoke.md"
    test_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.write_text("# Title\n\nHello world.", encoding="utf-8")
    text = test_file.read_text(encoding="utf-8")

    ast = parse_markdown(text)
    asyncio.run(
        split_all_elements_async(
            elements=ast.elements,
            llm_split_func=_mock_llm_split,
            max_parallel=1,
            max_retries=0,
        )
    )

    chapter_tasks = create_chapter_tasks(ast)
    for task in chapter_tasks:
        preview = build_chapter_payload_preview(task, PAYLOAD_CODEC)
        batches = split_into_batches(task, PAYLOAD_CODEC, 800)
        print(task.chapter_title, len(preview.items), len(batches))
        print(preview.payload_text[:200])


if __name__ == "__main__":
    main()
