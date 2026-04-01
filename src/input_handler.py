"""输入接入模块

职责：
- 接收 Markdown 文件路径
- 识别输入编码、规范化路径
- 初始化任务目录、日志目录和配置快照
- 生成本次任务的运行上下文
"""

import shutil
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .config import AppConfig


@dataclass
class TaskContext:
    """任务运行上下文。"""

    task_id: str
    input_path: Path
    output_path: Path
    intermediate_dir: Path
    log_dir: Path
    raw_content: str = ""
    created_at: str = ""

    @property
    def chapter_dir(self) -> Path:
        """章节临时文件目录。"""
        d = self.intermediate_dir / "chapters"
        d.mkdir(parents=True, exist_ok=True)
        return d


def init_task(input_file: str | Path, config: AppConfig) -> TaskContext:
    """初始化任务上下文。

    Args:
        input_file: 输入 Markdown 文件路径
        config: 应用配置

    Returns:
        TaskContext 对象

    Raises:
        FileNotFoundError: 输入文件不存在
        ValueError: 文件不是 Markdown 格式
    """
    input_path = Path(input_file).resolve()

    if not input_path.exists():
        raise FileNotFoundError(f"输入文件不存在: {input_path}")
    if input_path.suffix.lower() not in (".md", ".markdown"):
        raise ValueError(f"仅支持 Markdown 文件，当前文件后缀: {input_path.suffix}")

    # 输出路径：同级目录，后缀 _translated.md
    output_path = input_path.parent / f"{input_path.stem}_translated.md"

    # 中间结果目录
    intermediate_dir = input_path.parent / f"中间结果_{input_path.stem}"
    intermediate_dir.mkdir(parents=True, exist_ok=True)

    # 日志目录
    log_dir = intermediate_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    # 生成任务 ID
    task_id = f"task_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

    # 读取文件内容（自动检测编码）
    raw_content = _read_file(input_path)

    ctx = TaskContext(
        task_id=task_id,
        input_path=input_path,
        output_path=output_path,
        intermediate_dir=intermediate_dir,
        log_dir=log_dir,
        raw_content=raw_content,
        created_at=datetime.now().isoformat(),
    )

    return ctx


def _read_file(path: Path) -> str:
    """读取文件内容，尝试多种编码。"""
    for encoding in ("utf-8", "utf-8-sig", "gbk", "latin-1"):
        try:
            return path.read_text(encoding=encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    raise ValueError(f"无法识别文件编码: {path}")
