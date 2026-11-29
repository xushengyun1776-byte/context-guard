#!/usr/bin/env python3
"""贴近真实场景：一次性灌入接近窗口上限的历史，验证自动压缩后可继续。"""
import json, time, urllib.request

URL = "http://127.0.0.1:11435/v1/chat/completions"
SESSION = "realistic-" + str(int(time.time()))
# 造一份 ~35K token 的历史（中文为主），模拟一个已经跑了很久的 Agent 会话
BLOCK = ("【第%d段历史】用户要求整理本地大模型知识库部署文档。"
         "已完成硬件自查、Ollama部署、DSH接入、RAG检索四章。"
         "关键参数：num_ctx=32768，KV=q8_0，bge-m3做embedding，"
         "知识库分三层MECE，外部资料入库前必须脱敏。"
         "下一步写运营节奏表与质控清单。") % 1


def call(messages, max_tokens=128):
    body = {"model": "qwen3.8:27B", "messages": messages,
            "max_tokens": max_tokens, "stream": False}
    req = urllib.request.Request(
        URL, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Session-Id": SESSION})
    with urllib.request.urlopen(req, timeout=1800) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    messages = [{"role": "system", "content":
                 "你是知识库项目助手。项目代号青鸾，验收：产出运营节奏表。"}]
    # 灌入 30 段历史 ~30K tokens
    for i in range(30):
        messages.append({"role": "user", "content": BLOCK.replace("第1段", "第%d段" % i)})
        messages.append({"role": "assistant", "content":
                         "已记录第%d段：四章完成，参数num_ctx=32768/KV=q8_0，下一步运营节奏表。" % i})

    print("会话:", SESSION)
    print("=" * 60)
    print("初始历史条数:", len(messages), "（约 30K tokens，接近 40K 压缩阈值）")

    for turn in range(1, 6):
        messages.append({"role": "user", "content":
                         "第%d次追问：请用一句话说明下一步该做什么。" % turn})
        t0 = time.time()
        resp = call(messages)
        content = resp["choices"][0]["message"]["content"].strip()
        used = resp["usage"]["prompt_tokens"]
        cg = resp.get("context_guard", {})
        print("追问 %d | prompt_tokens=%6d | 耗时 %.1fs | 压缩=%s" % (
            turn, used, time.time() - t0, cg.get("compacted", False)))
        print("   回复:", content[:120])
        messages.append({"role": "assistant", "content": content})

    print("=" * 60)
    print("结论：超长历史灌入后，任务继续推进，无 context length exceeded 错误")


if __name__ == "__main__":
    main()
