#!/usr/bin/env python3
"""压力测试：模拟超长任务，验证 context-guard 自动压缩与续跑。"""
import json
import sys
import urllib.request
import time

URL = "http://127.0.0.1:11435/v1/chat/completions"
SESSION = "stress-" + str(int(time.time()))
# 每轮塞入 ~2500 tokens 的假历史，制造快速膨胀
FILLER = ("背景资料：项目代号青鸾，目标是搭建本地大模型长任务续跑系统。"
          "关键约束包括单卡互斥、KV量化、上下文窗口管理。" * 40)


def call(messages, max_tokens=64):
    body = {
        "model": "qwen3.8:27B",
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": False,
    }
    req = urllib.request.Request(
        URL, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Session-Id": SESSION},
    )
    with urllib.request.urlopen(req, timeout=1200) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    messages = [{"role": "system",
                 "content": "你是一个任务执行助手。记住：项目代号=青鸾，验收标准=长任务不中断。"}]
    log_lines = []
    compact_count = 0
    print("会话:", SESSION)
    print("=" * 60)
    for turn in range(1, 25):
        user = "第%d轮：请只回答'第%d轮完成'四个字，不要多说。" % (turn, turn)
        messages.append({"role": "user", "content": user + "\n" + FILLER})
        t0 = time.time()
        resp = call(messages)
        content = resp["choices"][0]["message"]["content"].strip()
        used = resp["usage"]["prompt_tokens"]
        if resp.get("context_guard", {}).get("compacted"):
            compact_count += 1
        messages.append({"role": "assistant", "content": content})
        line = "轮次 %2d | prompt_tokens=%6d | 回复=%s | 耗时 %.1fs %s" % (
            turn, used, content[:20], time.time() - t0,
            "[压缩]" if resp.get("context_guard", {}).get("compacted") else "")
        print(line)
        log_lines.append(line)

    print("=" * 60)
    print("压缩触发次数:", compact_count)
    print("任务连续完成: 是" if compact_count > 0 else "未触发压缩（可能数据量不足）")
    with open("stress_result.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(log_lines))


if __name__ == "__main__":
    main()
