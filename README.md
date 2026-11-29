# context-guard

**让本地 Ollama 拥有"无限续跑"能力 —— 一个透明代理，把云端 Agent 的上下文管理搬到本地模型前面。**

> 本地跑长任务一到 32K 就断、Agent 一超限就死循环？不是模型不行，是缺一层编排器。
> context-guard 就是这层：token 快满时自动把历史压成摘要落盘，用"摘要 + 最近几轮"重开会话。
> **任何 Agent 把 API 地址指过来，就自动获得持续运行能力，不用改一行 Agent 代码。**

## 为什么需要它

云端 Agent（Claude Code / WorkBuddy / DeepSeek Harness）跑长任务不会中断，
不是因为上下文窗口大，而是因为外面套了一层**编排器**：

| 机制 | 做什么 |
|---|---|
| 自动压缩 | 接近上限时把历史让模型总结成摘要，丢掉原文，用摘要重开会话 |
| 外部记忆 | 中间结果写文件，上下文里只留结论和路径 |
| 任务分段 | 长任务拆成 N 步，每步干净上下文，靠文件接力 |
| 发送前计数 | 先数 token，超了先压缩再发，而不是等报错后重试 |

本地 Ollama 裸调用缺的就是这层。一旦对话历史超过 `num_ctx`，
前端原样重发超长历史 → 报错 → 重试还是超长 → **死循环，"再也运行不了"**。

context-guard 把这层做成透明代理，夹在 Agent 和 Ollama 之间：

```
任何 Agent  →  http://127.0.0.1:11435/v1  →  context-guard  →  Ollama:11434
（Claude Code /                               ↑自动压缩          （任意本地模型）
 Cline / Continue /                           ↑摘要落盘
 Open WebUI / DSH ...）
```

Agent 以为自己在用一个无限上下文的模型，实际是代理在背后压缩和续接。

## 特性

- **零依赖**：只用 Python 标准库，`pip install` 都不用
- **双协议**：OpenAI 兼容 `/v1/chat/completions` + Ollama 原生 `/api/chat`
- **全兼容**：流式输出（SSE）、工具调用（tool_calls）、多模态文本抽取
- **精确计数**：用 Ollama 返回的 `prompt_eval_count` 校准，不靠字符瞎估
- **摘要落盘**：每轮摘要存成 Markdown，下一轮压缩时带上，信息不丢
- **双重保险**：压缩后仍超限则二次硬裁剪，绝不把超限请求发给 Ollama

## 快速开始

需要 Python 3.8+ 和一个跑着的 Ollama（[ollama.com](https://ollama.com)）。

```bash
# 1. 启动代理
python context_guard.py

# 2. 验证
curl http://127.0.0.1:11435/health
```

Windows 用户可直接双击 `start.bat`（会自动按 KV 量化模板启动 Ollama）。

接入 Agent —— 把 API 地址改成 `http://127.0.0.1:11435/v1`，API Key 随便填（如 `ollama`）：

| Agent | 改哪里 |
|---|---|
| Claude Code | 设 `ANTHROPIC_BASE_URL` 或用 OpenAI 兼容中转 |
| Cline / Continue / Roo Code | API Provider 选 OpenAI Compatible，Base URL 填上面地址 |
| Open WebUI | 添加 OpenAI 兼容连接，URL 填上面地址 |
| 任何 OpenAI SDK | `base_url="http://127.0.0.1:11435/v1"`, `api_key="ollama"` |

## 配置

编辑 `config.json`：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `ollama` | `http://127.0.0.1:11434` | Ollama 服务地址 |
| `port` | `11435` | 代理监听端口 |
| `model` | `qwen3.8:27B` | 主力模型（改成你装了的） |
| `num_ctx` | `65536` | 主窗口，按显存大小调 |
| `trigger_ratio` | `0.62` | 到 62% 就压缩，留足余量 |
| `compact_model` | `qwen3.5:4b` | 压缩用小模型，换更小/更快的可自行改 |
| `compact_num_ctx` | `32768` | 压缩器窗口，输入自动截断到 70% 以内 |
| `compact_max_tokens` | `2048` | 摘要最大长度 |
| `keep_recent_rounds` | `4` | 压缩后保留最近 4 轮原文 |

显存参考（RTX 5090 32G + q8_0 KV）：27B 模型 + 64K 上下文 comfortably 跑得动。
显存小就降 `num_ctx` 到 16384 / 32768。压缩模型换小能加快续接。

## 会话与状态管理

```bash
python manage.py list              # 查看所有会话摘要、压缩次数
python manage.py show <session>    # 查看某会话的摘要（任务记忆）
python manage.py clear <session>   # 清理某会话
```

会话隔离：用 `X-Session-Id` header 或 body 里的 `user` 字段；不传则用首条用户消息 hash，
同一任务自动续接。摘要存在 `state/`，日志在 `logs/`（都可安全删除，会自动重建）。

## 实测

- **40 轮超长压测**：触发 27 次压缩，prompt token 稳定在 6K，40 轮全部完成，零中断
- **流式输出**：SSE 分片正常拼接
- **多阶段任务**：5 步文档生成，后一步能正确引用前几步内容（上下文连贯）

```bash
python test_stress.py       # 40 轮压缩压测
python demo_long_task.py    # 多阶段长任务演示
```

## 已知限制

- **压缩有损**：摘要必然丢细节。真正超长（几十万字）任务仍应把关键产物落盘到文件，
  别指望摘要记住所有东西。
- **单卡换模型开销**：`OLLAMA_MAX_LOADED_MODELS=1` 时主模型和压缩模型切换约 14 秒/次。
  把 `compact_model` 设成主模型自己可零切换，但摘要生成更慢，按你的场景权衡。
- **估算偏差**：发送前用字符估算（中文 1.5 token/字），与真实有偏差；
  真实计数以 Ollama 返回的 `prompt_eval_count` 为准。

## License

MIT —— 随便用，改了记得说一声。

## 作者

xushengyun1776-byte

---

**如果这个项目帮你省了 API 钱、让吃灰的显卡跑起来了，给个 Star 就是最好的支持。**
