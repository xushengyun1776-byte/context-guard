#!/usr/bin/env python3
"""会话状态管理：查看摘要、时间线、清理。"""
import os, sys, json, glob

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state")


def list_sessions():
    files = sorted(glob.glob(os.path.join(STATE, "*.md")))
    if not files:
        print("暂无会话摘要")
        return
    print("%-16s %8s %s" % ("SESSION", "摘要字数", "最后活动"))
    print("-" * 60)
    for f in files:
        sid = os.path.basename(f)[:-3]
        size = len(open(f, encoding="utf-8").read())
        tl = os.path.join(STATE, sid + ".timeline.jsonl")
        last = ""
        if os.path.exists(tl):
            lines = open(tl, encoding="utf-8").read().strip().split("\n")
            if lines:
                d = json.loads(lines[-1])
                import time
                last = time.strftime("%m-%d %H:%M", time.localtime(d["ts"]))
                comp = sum(1 for l in lines if json.loads(l).get("event") == "compact")
                last += "  压缩%d次" % comp
        print("%-16s %8d %s" % (sid, size, last))


def show(sid):
    p = os.path.join(STATE, sid + ".md")
    if not os.path.exists(p):
        print("无此会话:", sid)
        return
    print(open(p, encoding="utf-8").read())


def clear(sid=None):
    if sid:
        for ext in (".md", ".timeline.jsonl"):
            p = os.path.join(STATE, sid + ext)
            if os.path.exists(p):
                os.remove(p)
        print("已清理:", sid)
    else:
        for p in glob.glob(os.path.join(STATE, "*")):
            os.remove(p)
        print("已清理全部会话状态")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    arg = sys.argv[2] if len(sys.argv) > 2 else None
    if cmd == "list":
        list_sessions()
    elif cmd == "show":
        show(arg)
    elif cmd == "clear":
        clear(arg)
    else:
        print("用法: manage.py [list|show <session>|clear [session]]")
