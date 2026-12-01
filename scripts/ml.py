#!/usr/bin/env python3
"""MetaLayer 统一入口。

  build [--full]     扫描 → 归一 → 图计算 → 审计 → API 命名 → Dashboard → 发布（默认增量）
  brief <概念> [--json] 研究脉络：规模/住处/来源/时间线/结构邻居/结构双胞胎/锚点笔记（研究前先跑这个）
  audit [节] [参数]   全库审计：stale 退潮 / new 新概念 / links 新关联 / sellside 卖方依赖 /
                     primary 一手基础 / holes 研究空洞 / deps <公司> 文件夹对外依赖；不带节则全部
  clusters           列出主题簇
  concept <名>       某个概念的同现、所属簇、出现的笔记
  evolve <名> [--kind concept|lens|folder|cluster] [--window quarter|month|year] [--since 2024Q1] [--json]
                     演变 v2：份额、突发、来源/视角/情绪/领域分面、本期独有同现、首次同现、阶段
  relations [簇引用] [--other 簇引用] [--rising] [--limit N] [--json]
                     簇间定量关系（桥接笔记、lift、走势、证据）；--rising 列全库正在变强的簇对
  company [公司] [--aspect 侧面] [--view new|trend|rank|compare|correlates|concepts|peers|homepage|nearby] [--scope folder|core|mention|all]
          [--window quarter|month] [--period 2026Q2] [--axis tone] [--with 公司 …] [--json]
                     公司清单（不给公司名）或一家公司的概览、侧面取材、走势、与别的公司并排、同涨同跌、概念热度、同业、主页链接；--view rank 是各家公司的排行
  bridge [簇A 簇B]   跨主题桥接概念；给两个簇号则只看这两簇之间
  search <关键词>    在概念表里模糊搜索
  notes <名>         列出提到该概念的笔记路径
"""
import os, sys, sqlite3, json, collections, subprocess
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from structure_snapshot import load_paths

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, ".cache", "index.sqlite")
GJ = os.path.join(ROOT, ".cache", "graph.json")
PY = sys.executable
_PATHS = None


def paths():
    global _PATHS
    if _PATHS is None:
        _PATHS = load_paths(Path(ROOT) / ".cache")
    return _PATHS


def sh(script, *args):
    r = subprocess.run([PY, os.path.join(ROOT, "scripts", script), *args])
    if r.returncode:
        sys.exit(r.returncode)


def graph():
    path = paths()["graph"]
    if not path.is_file():
        sys.exit("还没有图数据，先跑：ml.py build")
    return json.loads(path.read_text(encoding="utf-8"))


def database():
    path = paths()["index"]
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)


def canon_of(cx, name):
    r = cx.execute("SELECT canon FROM terms WHERE term=? COLLATE NOCASE", (name,)).fetchone()
    return r[0] if r else name


def cmd_build(args):
    sh("structure_build.py", *args)


def cmd_hierarchy(args):
    sh("structure_build.py", "--from-current", *args)


def cmd_brief(args):
    if not args: sys.exit("用法：ml.py brief <概念> [--json]")
    import brief
    b = brief.concept_brief(args[0])
    print(json.dumps(b, ensure_ascii=False, indent=1) if "--json" in args else brief.render(b))


def cmd_audit(args):
    import audit
    snapshot = paths()
    if snapshot["audit"] is None:
        sys.exit("还没有审计数据，先跑：ml.py build")
    audit.OUT = str(snapshot["audit"])
    audit.GRAPH = str(snapshot["graph"]) if snapshot.get("graph") else None
    audit.show(args[0] if args else None, args[1] if len(args) > 1 else None)


def cmd_clusters(args):
    return cmd_structure("clusters", args)


def cmd_concept(args):
    if not args:
        sys.exit("用法：ml.py concept <概念名>")
    g = graph(); NM = g["names"]; idx = {n: i for i, n in enumerate(NM)}
    cx = database()
    name = canon_of(cx, args[0])
    if name not in idx:
        hits = [n for n in NM if args[0].lower() in n.lower()][:12]
        sys.exit(f"「{args[0]}」不在图里。相近的：" + (" / ".join(hits) if hits else "无"))
    i = idx[name]
    df, c = g["nd"][i][0], g["nd"][i][1]
    lab = " · ".join(NM[x] for x in g["comms"][c]["top"][:6])
    print(f"\n{name}   出现 {df} 篇   所属簇 [{c}] {lab}\n")
    nb = []
    for a, b, w, n in g["ed"]:
        if a == i: nb.append((w, n, b))
        elif b == i: nb.append((w, n, a))
    nb.sort(reverse=True)
    print(f"{'最强同现':<30}{'共现篇数':>8}{'Jaccard':>9}  簇")
    for w, n, j in nb[:25]:
        print(f"{NM[j]:<30}{n:>8}{w:>9.3f}  [{g['nd'][j][1]}]")
    cross = [(w, n, j) for w, n, j in nb if g["nd"][j][1] != c][:10]
    if cross:
        print("\n跨簇连接：" + " · ".join(f"{NM[j]}[{g['nd'][j][1]}]" for _, _, j in cross))


def cmd_evolve(args):
    import argparse
    import brief, evolve2
    parser = argparse.ArgumentParser(prog="ml.py evolve")
    parser.add_argument("name"); parser.add_argument("--kind", default="concept", choices=evolve2.KINDS)
    parser.add_argument("--window", default="quarter", choices=sorted(evolve2.WINDOWS)); parser.add_argument("--since")
    parser.add_argument("--json", action="store_true")
    p = parser.parse_args(args)
    r = evolve2.evolve(brief.load(), kind=p.kind, name=p.name, window=p.window, since=p.since)
    print(json.dumps(r, ensure_ascii=False, indent=1) if p.json else evolve2.render(r))


def cmd_relations(args):
    import argparse
    import brief, relations
    parser = argparse.ArgumentParser(prog="ml.py relations")
    parser.add_argument("cluster_id", nargs="?"); parser.add_argument("--other"); parser.add_argument("--rising", action="store_true")
    parser.add_argument("--limit", type=int, default=20); parser.add_argument("--json", action="store_true")
    p = parser.parse_args(args)
    d = brief.load()
    if p.rising or not p.cluster_id:
        r = relations.rising(d, limit=p.limit)
    else:
        r = relations.relations_for(d, p.cluster_id, other=p.other, limit=p.limit)
    print(json.dumps(r, ensure_ascii=False, indent=1) if p.json else relations.render(r))


def cmd_company(args):
    import argparse
    import brief, company_api
    parser = argparse.ArgumentParser(prog="ml.py company")
    parser.add_argument("name", nargs="?"); parser.add_argument("--aspect"); parser.add_argument("--question")
    parser.add_argument("--view", choices=company_api.VIEWS); parser.add_argument("--scope", choices=company_api.SCOPES)
    parser.add_argument("--window", choices=("quarter", "month")); parser.add_argument("--since")
    parser.add_argument("--sort", choices=company_api.SORTS); parser.add_argument("--limit", type=int)
    parser.add_argument("--period"); parser.add_argument("--axis"); parser.add_argument("--with", dest="others", nargs="+")
    parser.add_argument("--tier"); parser.add_argument("--sector")
    parser.add_argument("--json", action="store_true")
    p = parser.parse_args(args)
    a = {k: v for k, v in vars(p).items() if v not in (None, False) and k not in ("json", "others")}
    if p.others:
        a["with"] = p.others
    if p.json:
        a["format"] = "json"
    try:
        r = company_api.dispatch(a, brief.load(), vault=os.environ.get("METALAYER_VAULT"))
    except company_api.CompanyError as exc:
        sys.exit(str(exc))
    print(json.dumps(r, ensure_ascii=False, indent=1) if not isinstance(r, str) else r)


def cmd_bridge(args):
    g = graph(); NM = g["names"]
    lab = lambda c: " · ".join(NM[i] for i in g["comms"][c]["top"][:4])
    rows = g["bridges"]
    if len(args) == 2:
        a, b = int(args[0]), int(args[1])
        rows = [r for r in rows if {r["c1"], r["c2"]} == {a, b}]
    for r in rows[:40]:
        print(f"{NM[r['i']]:<28}{r['df']:>5}篇  {int(r['p1']*100)}/{int(r['p2']*100)}%"
              f"   [{r['c1']}] {lab(r['c1'])}  ←→  [{r['c2']}] {lab(r['c2'])}")


def cmd_search(args):
    if not args:
        sys.exit("用法：ml.py search <关键词>")
    cx = database()
    q = f"%{args[0]}%"
    rows = cx.execute(
        "SELECT canon, SUM(df) s FROM terms WHERE term LIKE ? AND kind='concept' "
        "GROUP BY canon ORDER BY s DESC LIMIT 30", (q,)).fetchall()
    for c, s in rows:
        print(f"{s:>6}  {c}")


def cmd_notes(args):
    if not args:
        sys.exit("用法：ml.py notes <概念名>")
    cx = database()
    name = canon_of(cx, args[0])
    rows = cx.execute(
        "SELECT n.path, n.year, n.month, n.date_src FROM notes n JOIN mentions m ON m.note_id=n.id "
        "JOIN terms t ON t.term=m.term WHERE t.canon=? GROUP BY n.id "
        "ORDER BY n.date_src = 'mtime', n.year DESC, n.month DESC LIMIT 60", (name,)).fetchall()
    print(f"提到「{name}」的笔记（最近 {len(rows)} 篇；日期不详的排在最后）：")
    for p, y, m, src in rows:
        print(f"  {f'{y}-{m:02d}' if src != 'mtime' else '日期不详'}  {p}")


def cmd_structure(name, args):
    import argparse
    from structure_api import dispatch
    parser = argparse.ArgumentParser(prog=f"ml.py {name}")
    parser.add_argument("--params", default="{}", help="JSON tool arguments")
    parser.add_argument("--json", action="store_true")
    parsed = parser.parse_args(args)
    params = json.loads(parsed.params)
    if not isinstance(params, dict):
        parser.error("--params must be a JSON object")
    if parsed.json:
        params["format"] = "json"
    result = dispatch(name, params)
    print(json.dumps(result, ensure_ascii=False, indent=1) if not isinstance(result, str) else result)


CMDS = {"build": cmd_build, "hierarchy": cmd_hierarchy,
        "cluster": lambda args: cmd_structure("cluster", args),
        "neighbors": lambda args: cmd_structure("neighbors", args),
        "brief": cmd_brief, "audit": cmd_audit, "clusters": cmd_clusters, "concept": cmd_concept,
        "evolve": cmd_evolve, "relations": cmd_relations, "company": cmd_company, "bridge": cmd_bridge, "search": cmd_search, "notes": cmd_notes}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in CMDS:
        print(__doc__)
        sys.exit(0)
    CMDS[sys.argv[1]](sys.argv[2:])
