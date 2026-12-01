"""把 data/graph.json 和前端模板组装成自包含的单文件 Dashboard.html。"""
import os, json, argparse
from dashboard_layout import apply_layout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TPL = os.path.join(ROOT, "scripts", "tpl")
OUT = os.path.join(ROOT, "Dashboard.html")


def build(graph=None, output=None, audit=None):
    shell = open(os.path.join(TPL, "shell.html"), encoding="utf-8").read()
    app = open(os.path.join(TPL, "app.js"), encoding="utf-8").read()
    if graph is None:
        from structure_snapshot import load_paths
        paths = load_paths(os.path.join(ROOT, ".cache"))
        graph = paths["graph"]
        if audit is None:
            audit = paths.get("audit")
    elif audit is None:
        # An explicit graph belongs with its sibling audit, never another root's cache.
        audit = os.path.join(os.path.dirname(os.path.abspath(graph)), "audit.json")
    output = output or OUT
    with open(graph, encoding="utf-8") as f:
        source = json.load(f)
    if source.get("hierarchy"):
        from hierarchy import validate_hierarchy
        from hierarchy_layout import apply_hierarchy_layout
        validate_hierarchy(source)
        from cluster_labels import validate_labels
        validate_labels(source)
        data = apply_hierarchy_layout(source)
    else:
        data = apply_layout(source)
    data["audit"] = json.load(open(audit, encoding="utf-8")) if audit and os.path.exists(audit) else None
    data = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    # 内嵌 JSON 不能出现能提前闭合脚本块的字符序列
    data = data.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    html = shell.replace("/*DATA*/", data).replace("/*JS*/", app)
    open(output, "w", encoding="utf-8").write(html)
    print(f"{output}  {os.path.getsize(output)/1e6:.1f} MB")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", help="Input graph JSON; the input is never changed")
    parser.add_argument("--output", help="Dashboard HTML output path")
    parser.add_argument("--audit", help="Audit JSON paired with the input graph; defaults to its sibling")
    args = parser.parse_args()
    build(args.graph, args.output, args.audit)
