#!/usr/bin/env python3
"""MetaLayer MCP server（stdio，零依赖）。

启动：用装有依赖的 Python 解释器运行本文件，并让 MCP 客户端通过 stdin/stdout 与它通信。
工具：
  brief(concept)      研究脉络，库内调研的第一步
  evolve(concept)     按季度的同现与情绪变化
  neighbors(concept)  簇内近邻 / 跨簇近邻 / 结构双胞胎
  audit(section)      全库审计：stale / new / links / sellside / primary / holes / deps
  clusters()          主题簇一览
"""
import sys, json, os, io, contextlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
from version import SERVER_VERSION
from structure_api import TOOLS as STRUCTURE_TOOLS

TOOLS = [
  {"name": "evolve", "description": "某概念按季度的提及量、同现概念换血、情绪分布。",
   "inputSchema": {"type": "object", "properties": {"concept": {"type": "string"}}, "required": ["concept"]}},
  {"name": "audit", "description": "全库审计。section 可选：stale 注意力退潮 / new 本季新概念与入口来源 / links 老概念的新关联 / sellside 卖方依赖 / primary 一手基础 / holes 研究空洞 / deps 公司文件夹对外依赖（arg 填公司名）。",
   "inputSchema": {"type": "object", "properties": {"section": {"type": "string"}, "arg": {"type": "string"}}}},
  *STRUCTURE_TOOLS,
]


def capture(fn, *a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*a)
    return buf.getvalue()


def call(name, args):
    import brief, audit
    if name in {"brief", "neighbors", "clusters", "cluster"}:
        from structure_api import dispatch
        return dispatch(name, args)
    if name == "evolve":
        import subprocess
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "ml.py"), "evolve", args["concept"]], capture_output=True, text=True)
        return r.stdout or r.stderr
    if name == "audit":
        return capture(audit.show, args.get("section"), args.get("arg"))
    return f"unknown tool {name}"


def main():
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line: continue
        try: req = json.loads(line)
        except Exception: continue
        mid, method, params = req.get("id"), req.get("method"), req.get("params") or {}
        if method == "initialize":
            res = {"protocolVersion": params.get("protocolVersion", "2024-11-05"), "capabilities": {"tools": {}},
                   "serverInfo": {"name": "metalayer", "version": SERVER_VERSION}}
        elif method == "tools/list":
            res = {"tools": TOOLS}
        elif method == "tools/call":
            try: text = call(params["name"], params.get("arguments") or {}); err = False
            except Exception as e: text = f"error: {e}"; err = True
            res = {"content": [{"type": "text", "text": json.dumps(text, ensure_ascii=False) if isinstance(text, dict) else text}], "isError": err}
            if isinstance(text, dict): res["structuredContent"] = text
        elif method == "ping":
            res = {}
        elif mid is None:
            continue          # notifications
        else:
            out.write(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": method}}) + "\n"); out.flush(); continue
        if mid is not None:
            out.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}, ensure_ascii=False) + "\n"); out.flush()


if __name__ == "__main__":
    main()
