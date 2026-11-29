#!/usr/bin/env python3
"""
context-guard —— 本地 Ollama 长任务续跑代理

夹在任何 Agent 和 Ollama 之间，提供 OpenAI 兼容(/v1)与 Ollama 原生(/api)接口。
Agent 以为自己在用一个无限上下文的模型；实际上代理在 token 接近阈值时
自动把历史压缩成结构化摘要落盘，用"摘要 + 最近几轮"重开会话继续。

支持：普通/流式输出、工具调用(tool_calls)、多模态文本抽取。
只依赖标准库，无需 pip install。

任何支持自定义 base_url 的 Agent（DSH / Hermes / WorkBuddy / Cline /
Continue / Open WebUI ...）把地址指向 http://127.0.0.1:11435/v1 即可。
"""
import json
import os
import time
import uuid
import hashlib
import threading
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
STATE_DIR = os.path.join(HERE, "state")
LOG_DIR = os.path.join(HERE, "logs")

COMPACT_PROMPT = """你是"上下文压缩器"。下面是一段即将超长的 AI 助手执行记录。
把它压成一份结构化摘要，让另一个 AI 读完后能无缝接着干，而不丢失任何关键信息。

【必须保留，一个都不能少】
1. 原始任务目标（用户到底要什么，验收标准是什么）
2. 已完成的具体事项（做了什么、产出什么、文件/路径/数字）
3. 关键决定与约束（定过的方案、用过的参数、用户的硬性要求）
4. 未完成 / 下一步（明确到可以立刻动手）
5. 关键数据、代码片段、错误信息、专有名词

【规则】
- 用中文，条目化，信息密度优先，不要客套话
- 不要复述闲聊；但用户表达的偏好/不满必须记下来
- 数字、路径、代码、报错原文照抄，不要改写
- 有工具调用结果的，保留结论和路径

执行记录：
---
{history}
---

结构化续接摘要："""


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(os.path.join(LOG_DIR, "guard.log"), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def count_tokens(text):
    if not text:
        return 0
    cjk = 0
    for ch in text:
        o = ord(ch)
        if 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF or \
           0xF900 <= o <= 0xFAFF or 0xFF00 <= o <= 0xFFEF:
            cjk += 1
    other = len(text) - cjk
    return max(1, int(cjk * 1.5 + other / 3.2)) if text else 0


def msg_tokens(messages):
    total = 0
    for m in messages:
        total += count_tokens(str(m.get("content", "")))
        if m.get("tool_calls"):
            total += count_tokens(json.dumps(m["tool_calls"], ensure_ascii=False))
    return total + 8 * len(messages)


def build_options(cfg, num_ctx, num_predict, extra=None):
    opt = {
        "num_ctx": num_ctx,
        "num_predict": num_predict,
        "temperature": cfg.get("temperature", 0.3),
        "top_p": cfg.get("top_p", 0.9),
    }
    if extra:
        opt.update(extra)
    return opt


def ollama_request(payload, cfg, stream=False):
    """返回 urlopen 响应对象（流式）或解析后的 dict（非流式），带重试。"""
    url = cfg["ollama"] + "/api/chat"
    last_err = None
    for attempt in range(cfg.get("retry", 3)):
        try:
            req = urllib.request.Request(
                url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            resp = urllib.request.urlopen(req, timeout=cfg.get("timeout", 1800))
            if stream:
                return resp
            data = json.loads(resp.read().decode("utf-8"))
            return data
        except Exception as e:
            last_err = e
            log("ollama 调用失败 (%d/%d): %s" % (attempt + 1, cfg.get("retry", 3), e))
            time.sleep(2 * (attempt + 1))
    raise last_err


def ollama_chat(messages, model, num_ctx, num_predict, cfg):
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "options": build_options(cfg, num_ctx, num_predict),
    }
    if cfg.get("think") is not None:
        payload["think"] = cfg["think"]
    if cfg.get("tools"):
        payload["tools"] = cfg["tools"]
    data = ollama_request(payload, cfg)
    text = (data.get("message") or {}).get("content", "") or ""
    return text, data.get("prompt_eval_count", 0), data


def history_to_text(messages):
    parts = []
    for m in messages:
        role = m.get("role", "?")
        content = m.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                c.get("text", "") for c in content
                if isinstance(c, dict) and c.get("type") == "text"
            )
        if m.get("tool_calls"):
            parts.append("[%s] %s\n[工具调用] %s" % (
                role, str(content)[:3000],
                json.dumps(m["tool_calls"], ensure_ascii=False)[:3000]))
        else:
            parts.append("[%s] %s" % (role, content))
    return "\n\n".join(parts)


def session_id(req_body, headers):
    sid = headers.get("X-Session-Id") or req_body.get("user") or req_body.get("session_id")
    if sid:
        return hashlib.md5(str(sid).encode()).hexdigest()[:12]
    for m in req_body.get("messages", []):
        if m.get("role") == "user":
            return hashlib.md5(str(m.get("content", ""))[:300].encode()).hexdigest()[:12]
    return "default"


def summary_path(session):
    return os.path.join(STATE_DIR, session + ".md")


def load_summary(session):
    p = summary_path(session)
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            return f.read().strip()
    return ""


def save_summary(session, summary, n_old):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(summary_path(session), "w", encoding="utf-8") as f:
        f.write(summary)
    with open(os.path.join(STATE_DIR, session + ".timeline.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({
            "ts": time.time(), "event": "compact",
            "compressed_messages": n_old, "summary_len": len(summary),
        }, ensure_ascii=False) + "\n")


def clip_messages_to_budget(messages, budget_tokens):
    """从后往前保留消息，直到逼近预算。避免压缩器自己被撑爆。"""
    kept = []
    used = 0
    for m in reversed(messages):
        cost = msg_tokens([m])
        if used + cost > budget_tokens and kept:
            break
        kept.append(m)
        used += cost
    kept.reverse()
    dropped = len(messages) - len(kept)
    return kept, dropped


def do_compact(messages, cfg, session):
    keep = cfg.get("keep_recent_rounds", 4)
    system_msgs = [m for m in messages if m.get("role") == "system"]
    conv = [m for m in messages if m.get("role") != "system"]
    if len(conv) <= keep * 2:
        return messages, False

    old = conv[:-keep * 2]
    recent = conv[-keep * 2:]

    # ★ 关键：压缩器输入必须控制在它自己的窗口内，否则压缩请求直接 400
    compact_ctx = cfg.get("compact_num_ctx", 16384)
    prev = load_summary(session)
    prev_cost = count_tokens(prev) + 100
    input_budget = int(compact_ctx * cfg.get("compact_input_ratio", 0.72)) - prev_cost - 800
    old, dropped = clip_messages_to_budget(old, max(input_budget, 2000))

    old_text = history_to_text(old)
    if prev:
        old_text = "【上一轮摘要（已覆盖更早历史）】\n" + prev + "\n\n【本轮新增历史】\n" + old_text
    if dropped:
        old_text = "【提示：更早的 %d 条消息已省略，其内容应已在上一轮摘要中】\n" % dropped + old_text

    log("[%s] 触发压缩：%d 条旧消息(截断%d) -> 摘要（模型 %s，输入预算 %d）" % (
        session, len(old), dropped, cfg["compact_model"], input_budget))
    summary, _, _ = ollama_chat(
        [{"role": "user", "content": COMPACT_PROMPT.format(history=old_text)}],
        cfg["compact_model"],
        compact_ctx,
        cfg.get("compact_max_tokens", 4096),
        cfg,
    )
    if not summary.strip():
        log("[%s] 压缩返回空，跳过" % session)
        return messages, False
    save_summary(session, summary, len(old))
    log("[%s] 摘要落盘 %d 字 -> %s" % (session, len(summary), summary_path(session)))

    block = ("【历史工作摘要 —— 之前已完成的内容，据此继续，不要重复】\n" + summary +
             "\n【摘要结束 —— 以下是最近对话】")
    if system_msgs:
        new_sys = dict(system_msgs[0])
        new_sys["content"] = str(new_sys.get("content", "")) + "\n\n" + block
        news = [new_sys] + system_msgs[1:]
    else:
        news = [{"role": "system", "content": block}]
    return news + recent, True


def guard_messages(messages, cfg, session):
    """压缩 + 硬裁剪，返回 (messages, compacted)"""
    num_ctx = cfg.get("num_ctx", 65536)
    threshold = int(num_ctx * cfg.get("trigger_ratio", 0.62))
    est = msg_tokens(messages) + count_tokens(load_summary(session))
    log("[%s] 请求：%d 条消息，估算 %d tokens（阈值 %d）" % (session, len(messages), est, threshold))

    compacted = False
    if est >= threshold:
        messages, compacted = do_compact(messages, cfg, session)
        log("[%s] 压缩后：%d tokens，%d 条消息" % (session, msg_tokens(messages), len(messages)))

    hard_cap = int(num_ctx * 0.92)
    while msg_tokens(messages) > hard_cap and len(messages) > 3:
        sys = [m for m in messages if m.get("role") == "system"]
        conv = [m for m in messages if m.get("role") != "system"]
        if len(conv) <= 2:
            break
        conv = conv[2:]
        messages = sys + conv
        log("[%s] 二次裁剪：保留最近 %d 条对话消息" % (session, len(conv)))
    return messages, compacted


def record_usage(session, est, used, nmsg, compacted):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(os.path.join(STATE_DIR, session + ".timeline.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({
            "ts": time.time(), "event": "call", "est_tokens": est,
            "real_prompt_tokens": used, "messages": nmsg, "compacted": compacted,
        }, ensure_ascii=False) + "\n")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _headers(self, content_type="application/json; charset=utf-8"):
        self.send_header("Content-Type", content_type)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Cache-Control", "no-cache")

    def _send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._send_json({"ok": True})

    def do_GET(self):
        cfg = load_config()
        if "/models" in self.path:
            self._send_json({
                "object": "list",
                "data": [{"id": cfg["model"], "object": "model",
                          "created": int(time.time()), "owned_by": "context-guard"}],
            })
        elif "/health" in self.path:
            self._send_json({"status": "ok", "model": cfg["model"],
                             "state_dir": STATE_DIR,
                             "sessions": len([f for f in os.listdir(STATE_DIR)
                                              if f.endswith(".md")]) if os.path.isdir(STATE_DIR) else 0})
        else:
            self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        cfg = load_config()
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json({"error": "invalid json"}, 400)
            return

        is_native = self.path.startswith("/api/chat")
        if ("chat/completions" in self.path) or is_native:
            try:
                self.handle_chat(body, cfg, is_native)
            except (BrokenPipeError, ConnectionResetError):
                pass  # 客户端断开是正常的
            except Exception as e:
                log("处理异常: %s" % e)
                try:
                    self._send_json({"error": str(e)}, 500)
                except Exception:
                    pass
        else:
            self._send_json({"error": "unsupported path: " + self.path}, 404)

    def handle_chat(self, body, cfg, is_native):
        sid = session_id(body, self.headers)
        messages = body.get("messages", [])
        if not messages:
            self._send_json({"error": "empty messages"}, 400)
            return
        stream = bool(body.get("stream", False))
        num_ctx = cfg.get("num_ctx", 65536)
        want_predict = body.get("max_tokens") or body.get("num_predict") or cfg.get("num_predict", 4096)

        messages, compacted = guard_messages(messages, cfg, sid)
        est = msg_tokens(messages)

        payload = {
            "model": cfg["model"],
            "messages": messages,
            "stream": stream,
            "options": build_options(cfg, num_ctx, want_predict,
                                     body.get("options")),
        }
        if cfg.get("think") is not None:
            payload["think"] = cfg["think"]
        if body.get("tools"):
            payload["tools"] = body["tools"]

        if stream:
            self.stream_response(payload, cfg, sid, est, compacted, is_native, want_predict)
        else:
            data = ollama_request(payload, cfg)
            msg = data.get("message") or {}
            text = msg.get("content", "") or ""
            used = data.get("prompt_eval_count", 0)
            log("[%s] 完成：prompt_tokens=%s%s" % (
                sid, used, " [已压缩]" if compacted else ""))
            record_usage(sid, est, used, len(messages), compacted)

            if is_native:
                out = dict(data)
                if compacted:
                    out["context_guard"] = {"compacted": True, "session": sid}
                self._send_json(out)
            else:
                out_msg = {"role": "assistant", "content": text}
                if msg.get("tool_calls"):
                    out_msg["tool_calls"] = msg["tool_calls"]
                rid = body.get("request_id") or "chatcmpl-" + uuid.uuid4().hex[:12]
                resp = {
                    "id": rid, "object": "chat.completion",
                    "created": int(time.time()),
                    "model": body.get("model", cfg["model"]),
                    "choices": [{"index": 0, "message": out_msg, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": used,
                              "completion_tokens": count_tokens(text),
                              "total_tokens": used + count_tokens(text)},
                }
                if compacted:
                    resp["context_guard"] = {"compacted": True, "session": sid,
                                             "summary_file": summary_path(sid)}
                self._send_json(resp)

    def stream_response(self, payload, cfg, sid, est, compacted, is_native, want_predict):
        resp = ollama_request(payload, cfg, stream=True)
        self.send_response(200)
        if is_native:
            self._headers("application/x-ndjson; charset=utf-8")
        else:
            self._headers("text/event-stream; charset=utf-8")
        self.end_headers()

        used = 0
        rid = "chatcmpl-" + uuid.uuid4().hex[:12]
        try:
            for line in resp:
                if not line.strip():
                    continue
                chunk = json.loads(line.decode("utf-8"))
                if chunk.get("prompt_eval_count"):
                    used = chunk["prompt_eval_count"]
                msg = chunk.get("message") or {}
                content = msg.get("content", "") or ""

                if is_native:
                    out = dict(chunk)
                    if compacted and chunk.get("done"):
                        out["context_guard"] = {"compacted": True, "session": sid}
                    self.wfile.write(json.dumps(out, ensure_ascii=False).encode("utf-8") + b"\n")
                else:
                    delta = {"role": "assistant", "content": content}
                    if msg.get("tool_calls"):
                        delta["tool_calls"] = msg["tool_calls"]
                    obj = {
                        "id": rid, "object": "chat.completion.chunk",
                        "created": int(time.time()), "model": cfg["model"],
                        "choices": [{"index": 0, "delta": delta,
                                     "finish_reason": chunk.get("done") and "stop" or None}],
                    }
                    if chunk.get("done") and cfg.get("stream_include_usage", True):
                        obj["usage"] = {"prompt_tokens": used,
                                        "completion_tokens": chunk.get("eval_count", 0),
                                        "total_tokens": used + chunk.get("eval_count", 0)}
                    self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()
        finally:
            if not is_native:
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            try:
                resp.close()
            except Exception:
                pass
        log("[%s] 流式完成：prompt_tokens=%s%s" % (
            sid, used, " [已压缩]" if compacted else ""))
        record_usage(sid, est, used, 0, compacted)


def main():
    cfg = load_config()
    os.makedirs(STATE_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    port = cfg.get("port", 11435)
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    log("=" * 64)
    log("context-guard 启动")
    log("  监听:      http://127.0.0.1:%d/v1   (OpenAI 兼容)" % port)
    log("              http://127.0.0.1:%d/api/chat (Ollama 原生)" % port)
    log("  主模型:    %s  窗口 %d" % (cfg["model"], cfg.get("num_ctx", 65536)))
    log("  压缩阈值:  %d tokens (%.0f%%)" % (
        int(cfg.get("num_ctx", 65536) * cfg.get("trigger_ratio", 0.62)),
        cfg.get("trigger_ratio", 0.62) * 100))
    log("  压缩模型:  %s" % cfg["compact_model"])
    log("  状态目录:  %s" % STATE_DIR)
    log("=" * 64)
    log("把 Agent 的 API base_url 改成 http://127.0.0.1:%d/v1" % port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("已停止")
        srv.shutdown()


if __name__ == "__main__":
    main()
