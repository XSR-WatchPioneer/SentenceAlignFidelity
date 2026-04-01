"""翻译上下文管理模块

职责：
- 为每个章节维护独立对话上下文
- 控制历史轮数和上下文长度
- 为每个批次生成最终翻译输入
"""

from dataclasses import dataclass, field
from typing import Optional




@dataclass
class HistoryEntry:
    """历史对话条目。"""

    user_content: str
    assistant_content: str


@dataclass
class ChapterContext:
    """章节对话上下文。"""

    chapter_id: str
    system_prompt: str
    history: list[HistoryEntry] = field(default_factory=list)
    max_rounds: int = 2

    def add_round(self, user_content: str, assistant_content: str):
        """添加一轮对话到历史。"""
        self.history.append(
            HistoryEntry(
                user_content=user_content,
                assistant_content=assistant_content,
            )
        )
        # 保留最近 N 轮
        if len(self.history) > self.max_rounds:
            self.history = self.history[-self.max_rounds:]

    def build_messages(self, current_text: str) -> list[dict[str, str]]:
        """构建最终请求消息。

        Args:
            current_text: 当前批次文本

        Returns:
            消息列表
        """
        messages: list[dict[str, str]] = [
            {"role": "system", "content": self.system_prompt}
        ]

        # 添加历史轮次
        for entry in self.history:
            messages.append({"role": "user", "content": entry.user_content})
            messages.append({"role": "assistant", "content": entry.assistant_content})

        # 添加当前批次
        messages.append({"role": "user", "content": current_text})

        return messages


class TranslationContextManager:
    """翻译上下文管理器。"""

    def __init__(self, system_prompt: str, history_rounds: int = 2):
        self.system_prompt = system_prompt
        self.history_rounds = history_rounds
        self._contexts: dict[str, ChapterContext] = {}

    def get_context(self, chapter_id: str) -> ChapterContext:
        """获取或创建章节上下文。"""
        if chapter_id not in self._contexts:
            self._contexts[chapter_id] = ChapterContext(
                chapter_id=chapter_id,
                system_prompt=self.system_prompt,
                max_rounds=self.history_rounds,
            )
        return self._contexts[chapter_id]

    def build_messages(
        self,
        chapter_id: str,
        current_text: str,
    ) -> list[dict[str, str]]:
        """构建指定章节的翻译请求消息。"""
        ctx = self.get_context(chapter_id)
        return ctx.build_messages(current_text)

    def update_history(
        self,
        chapter_id: str,
        user_content: str,
        assistant_content: str,
    ):
        """更新章节历史上下文。"""
        ctx = self.get_context(chapter_id)
        ctx.add_round(user_content, assistant_content)
