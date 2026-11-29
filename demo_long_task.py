#!/usr/bin/env python3
"""端到端演示：跨压缩点的多阶段长任务。
任务：分批生成一个知识库项目的执行文档，在历史膨胀触发压缩后继续。
"""
import json, time, urllib.request, os

URL = "http://127.0.0.1:11435/v1/chat/completions"
SESSION = "demo-qingluan-" + str(int(time.time()))
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "demo_output")
os.makedirs(OUT, exist_ok=True)


def call(messages, max_tokens=512):
    body = {"model": "qwen3.8:27B", "messages": messages,
            "max_tokens": max_tokens, "stream": False}
    req = urllib.request.Request(
        URL, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Session-Id": SESSION})
    with urllib.request.urlopen(req, timeout=1800) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    messages = [{"role": "system", "content":
                 "你是知识库项目负责人。项目：本地大模型知识库（代号青鸾）。"
                 "严格按要求分步产出，每步输出标注步骤编号。"}]
    steps = [
        "步骤1：写出知识库的三层分类体系（每层3-5类），用列表。",
        "步骤2：写出外部资料入库的脱敏检查清单（至少6条）。",
        "步骤3：写出每周运营节奏表（周一到周日各做什么）。",
        "步骤4：写出质量控制的三条红线。",
        "步骤5：把前面四步的内容浓缩成一段200字的执行摘要。",
    ]
    # 在步骤之间插入大量"背景资料"制造历史膨胀，逼出压缩
    NOISE = ("参考背景：某知识库项目已完成硬件自查（RTX5090 32GB）、"
             "Ollama部署（KV q8_0）、DSH接入、RAG检索（bge-m3）。"
             "分类体系要求MECE，版本管理用Git，检索走向量+关键词混合。") * 60

    print("会话:", SESSION)
    print("=" * 60)
    results = []
    for i, step in enumerate(steps, 1):
        # 每步前塞一份噪声，加速历史膨胀
        messages.append({"role": "user", "content": "项目背景资料（仅供记住）：" + NOISE})
        messages.append({"role": "user", "content": step})
        t0 = time.time()
        resp = call(messages)
        content = resp["choices"][0]["message"]["content"].strip()
        used = resp["usage"]["prompt_tokens"]
        cg = resp.get("context_guard", {})
        flag = " [压缩]" if cg.get("compacted") else ""
        print("步骤%d | tokens=%6d | %.1fs%s" % (i, used, time.time() - t0, flag))
        results.append("===== %s =====\n%s\n" % (step, content))
        messages.append({"role": "assistant", "content": content})

    outfile = os.path.join(OUT, "qingluan_plan_%s.md" % SESSION)
    with open(outfile, "w", encoding="utf-8") as f:
        f.write("# 青鸾项目执行文档\n\n" + "\n".join(results))
    print("=" * 60)
    print("文档已保存:", outfile)
    print("提示：查看 state/%s.md 可看到压缩摘要（任务记忆）" % SESSION)


if __name__ == "__main__":
    main()
