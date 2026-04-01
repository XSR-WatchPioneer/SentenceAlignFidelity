# 逐句对照翻译

## 项目介绍

这是一个面向英文 PDF / Markdown 文档的逐句对照翻译工具。它会先把 PDF 转成 Markdown，再把正文按句子切开，最后调用大模型逐句翻译，并重新组装成中英对照的 Markdown 文件。

这个项目的目标不是做“整段机翻”，而是尽量保留原文结构，让你在阅读学术论文、技术文档时可以同时看到：

- 原句
- 对应中文译文
- 原始 Markdown 结构（标题、段落、公式、表格等）

适合的使用场景：

- 阅读英文论文
- 制作中英对照学习材料
- 把 PDF 论文整理成更容易二次编辑的 Markdown
- 在 Obsidian 等笔记工具里继续加工内容

---

## 快速开始

### 1. 准备环境

建议使用 Python 3.9 或更高版本。

项目依赖：

```bash
pip install openai pyyaml pysbd
```

### 2. 配置 `config.yaml`

至少完成下面两类配置：

1. `llm`：用于逐句翻译的大模型
2. `pdf_to_markdown`：用于 PDF 转 Markdown 的服务
	1. 若使用MinerU，参考[MinerU Token获取](https://mineru.net/apiManage/token)
	2. 若使用GLM OCR，参考[快速开始 - 智谱AI开放文档](https://docs.bigmodel.cn/cn/guide/start/quick-start)

你需要把其中的 `api_key`、`base_url`、`model` 改成你自己的配置。不要把真实密钥提交到公开仓库。

常用LLM提供商参考

| 平台/服务名称  | 厂商        | `base_url` (兼容 OpenAI 格式)                                  | 典型 `model_name` 示例                                      |
| :------- | :-------- | :--------------------------------------------------------- | :------------------------------------------------------ |
| 通义千问     | 阿里云       | `https://dashscope.aliyuncs.com/compatible-mode/v1`        | `qwen3.5-flash`, `qwen3.5-plus`                         |
| DeepSeek | 深度求索      | `https://api.deepseek.com/v1`                              | `deepseek-chat`                                         |
| 智谱清言     | 智谱 AI     | `https://open.bigmodel.cn/api/paas/v4`                     | `glm-4.5-flash`, `glm-5`                                |
| Kimi     | 月之暗面      | `https://api.moonshot.cn/v1`                               | `moonshot-v1-8k`, `moonshot-v1-32k`, `moonshot-v1-128k` |
| MiniMax  | MiniMax   | `https://api.minimaxi.com/v1`                              | `MiniMax-M2.5`                                          |
| ChatGPT  | OpenAI    | `https://api.openai.com/v1`                                |                                                         |
| Claude   | Anthropic | `https://api.anthropic.com/v1`                             |                                                         |
| Gemini   | Google    | `https://generativelanguage.googleapis.com/v1beta/openai/` |                                                         |

### 3. 运行项目

直接运行`main.py`，会弹出文件对话框让你选择要翻译的文件，支持PDF与Markdown，支持多选，会逐个处理

### 4. 查看输出结果

程序运行后，会生成以下内容：

- `原文件名_translated.md`：最终的逐句对照翻译结果
- `中间结果_原文件名/chapters/`：按章节拆分后的中间结果，==分章节实时输出==
- `中间结果_原文件名/`：中间产物目录
- `中间结果_原文件名/logs/`：日志

如果输入是 PDF，还会先在原 PDF 同目录生成一个同名 `.md` 文件，再继续进入翻译流程。

---

## 配置参数说明

下面解释最常用的重要参数。

### ==`llm`==

用于“翻译”这一步调用的大模型。

- `api_key`：模型服务的密钥
- `base_url`：模型服务地址。这里填对应地址，如`https://api.deepseek.com/v1`
- `model`：模型名称
- `temperature`：温度参数。建议为0。

### `parallel`

控制并发和每批翻译大小。

- `max_parallel_chapters`：最多同时处理多少个章节
- `batch_word_limit`：每个翻译批次最多包含多少单词

这两个值越大，速度可能越快，但也更容易增加接口压力、报错概率。

### ==`sentence_split`==

控制“分句”阶段。

- `max_parallel_splits`：最多同时进行多少个分句任务
- `split_max_retries`：LLM 分句失败时最多重试几次
- `min_word_count`：低于这个词数的段落不分句，直接当成一个整体处理
- `llm`：给分句阶段单独指定模型；如果不填，就复用主翻译模型

如果文档里有很多公式、引用编号、括号嵌套，LLM 分句通常比本地分句更稳。

### ==`pdf_to_markdown`==

控制 PDF 转 Markdown。

- `provider`：使用哪个 PDF 解析服务，目前支持 `mineru` 和 `glm_ocr`
- `overwrite_existing_md`：如果已经存在同名 Markdown，是否覆盖
- `continue_on_error`：某个文件失败后是否继续处理后面的文件
- `poll_interval_seconds`：轮询 PDF 解析任务状态的间隔
- `poll_timeout_seconds`：等待 PDF 解析完成的超时时间

下面还有两组子配置：

- `mineru`：MinerU 相关参数
- `glm_ocr`：GLM OCR 相关参数

你只需要重点配置自己正在使用的那一组。

### `context`

控制翻译时保留多少历史上下文。

- `history_rounds`：每个章节保留多少轮历史翻译结果

这个参数的作用是让同一章节前后术语更统一。

### `retry`

控制失败重试。

- `max_retries`：失败后最多重试几次
- `retry_delay`：第一次重试前等待多久
- `backoff_factor`：每次重试等待时间的放大倍数

如果你的接口偶尔超时或返回格式不稳定，可以适当调大。

### `heading`

控制标题处理。

- `enable_correction`：是否启用标题校正

开启后，程序会先让大模型整理 Markdown 标题层级，并把标题翻译成中文，建议开启。

### `translate_ref`

- `false`：默认不翻译参考文献部分
- `true`：连参考文献也一起翻译

一般建议保持 `false`，因为参考文献多数情况下没有必要翻译。

### `logging`

- `level`：日志级别，可选 `DEBUG`、`INFO`、`WARNING`、`ERROR`

新手建议先用 `INFO`。

### `timeout`

- `llm_call`：单次大模型调用超时时间
- `stream_read`：流式读取超时时间

### `prompts`

这里存放提示词模板，包括：

- `translation`：翻译提示词
- `sentence_split`：分句提示词
- `heading_correction`：标题校正提示词

如果你只是想先跑通项目，通常不需要改这里。等你熟悉后，再微调提示词改善效果。

---

## 原理介绍

这个项目的整体流程可以概括为：

`PDF / Markdown 输入 -> 解析 -> 分句 -> 分批翻译 -> 按原结构组装 -> 输出中英对照 Markdown`

下面按三个关键环节分别说明。

### PDF转Markdown

如果输入的是 PDF，程序不会直接拿 PDF 去翻译，而是会先把它转换成 Markdown。

这样做的好处是：

- 更容易保留标题、段落、列表等结构
- 后续更方便按章节、按段落处理
- 输出结果也更方便继续编辑

当前代码支持两种 PDF 转 Markdown 方案：

- `mineru`
- `glm_ocr`

程序会根据 `config.yaml` 里的 `pdf_to_markdown.provider` 选择对应实现。转换成功后，会得到一个同名 Markdown 文件，后续流程就统一按 Markdown 来处理。

简单理解就是：

> PDF 只是输入格式，真正进入翻译流水线的是 Markdown。

### 分句

分句阶段的目标，是把一个段落拆成多条更短、更稳定的句子，再逐句翻译。

项目里用了两种分句策略：

1. 本地分句
2. LLM 分句

默认情况下：

- 如果段落很短，就不分句，整段直接处理
- 如果段落结构比较普通，就用本地分句工具 `pysbd`
- 如果段落里有公式、引用编号、复杂括号、特殊符号较多，就切换到 LLM 分句

这样设计的原因是：

- 本地分句速度快、成本低
- LLM 分句更适合复杂学术文本
- 两者结合，可以在速度和准确性之间做平衡

另外，项目还会校验 LLM 分句结果是否和原文内容一致。如果发现分句后文本丢失或被改写，会重试；如果仍然失败，就降级为“不分句，整段处理”，保证流程尽量不中断。

### 逐句对照翻译

分句完成后，程序不会直接把整篇文章一次性发给模型，而是会：

1. 按章节组织内容
2. 把句子打包成多个批次
3. 每个批次以 YAML 的形式发送给大模型
4. 要求模型严格按原有 `id` 返回翻译结果
5. 再把“原句 + 译文”按原 Markdown 位置重新拼装

这样做有几个明显好处：

- 更容易定位哪一句翻译出了问题
- 输出结构更稳定，不容易整段错位
- 同一章节可以保留有限历史上下文，让术语更统一
- 某个批次失败时，可以重试或降级，不必整篇重来

最终输出时，每个句子通常会变成这样的对照形式：

```markdown
Original sentence.
对应的中文译文。
```

如果某一批翻译失败，程序会保留原文内容而不是直接中断，这样你至少还能拿到一个结构完整的结果，再决定是否二次处理。
