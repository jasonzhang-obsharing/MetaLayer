"""笔记间的确定性关系：事件包、更新链、近重复、显式引用。零模型，只读向量索引与结构快照。

事件包：材料日期相差 ≤ WINDOW_DAYS 且向量相似度 ≥ SIM_MIN 的笔记连成连通分量。日更/日记类笔记（按 sources.classify）
不参与连边，事后把窗口内与包内任一篇相似的日更挂到包上；否则它们和什么都像，会把整月串成一包。
更新链：去掉日期与期别后同名的笔记按材料日期排成一串。近重复：相似度 ≥ DUP_SIM。显式引用：正文 wikilink 指向另一篇笔记的标题。
只用文件名/frontmatter 给出的材料日期；修改时间推出的日期不参与事件包与更新链。
"""
import collections
import os
import re
import sqlite3
from datetime import date, timedelta

import numpy as np

from doc_date import is_trusted

WINDOW_DAYS, SIM_MIN, DUP_SIM, MAX_NOTES, MIN_BUNDLE, ATTACH_DAYS = 7, 0.68, 0.93, 400, 3, 2
INC_STEPS, INC_NEW_SIM = 3, 0.70            # 更新链增量：看最近几步；段落与前一篇最像的一段相似度低于它算新增
RE_D = re.compile(r"(?<!\d)(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?!\d)")
RE_PERIOD = re.compile(r"\b\d[QH]\d{2}\b|\bFY\d{2,4}\b|\b20\d{2}\b|\b[1-4]Q\b", re.I)
SRC_CN = {"sellside": "卖方", "primary": "一手", "expert": "专家", "indep": "独立媒体", "internal": "内部", "update": "日更",
          "diary": "日记", "arxiv": "论文", "unknown": "未识别"}
FIELDS = ("id", "path", "title", "mtime", "doc_date", "doc_date_src")


def series_key(path):
    """同一系列的键：目录（去掉 3Q25、2025、202503 这类日期段）+ 去掉日期、季度/财年记号后的标题前 40 个字符。
    财报笔记按季度分目录存放，目录原样参与比较的话，跨季度的同名系列永远连不成链。"""
    from semantic_web import dir_key
    base = os.path.basename(path)
    base = base[:-3] if base.endswith(".md") else base
    base = RE_PERIOD.sub("", RE_D.sub("", base))
    base = re.sub(r"[\s\-–—_]+", " ", base).strip(" -")
    return dir_key(path) + "::" + base[:40].lower()


class NoteRelations:
    def __init__(self, store, retriever, classify, structure_index=None):
        self.st, self.rt, self.classify = store, retriever, classify
        self.structure_index = structure_index      # callable() -> 结构扫描库路径（用于显式引用），可为 None

    # ---------- 范围 ----------
    def scope(self, path_prefix=None, date_after=None, date_before=None, limit=MAX_NOTES):
        q, args = "SELECT id,path,title,mtime,doc_date,doc_date_src FROM notes WHERE 1=1", []
        if path_prefix:
            prefix = path_prefix.rstrip("/") + "/"
            q += " AND substr(path,1,?)=?"
            args += [len(prefix), prefix]
        if date_after:
            q += " AND doc_date >= ?"
            args.append(date_after)
        if date_before:
            q += " AND doc_date <= ?"
            args.append(date_before)
        q += " ORDER BY doc_date DESC, path LIMIT ?"
        args.append(int(limit) + 1)
        rows = [dict(zip(FIELDS, r)) for r in self.st.cx.execute(q, args).fetchall()]
        return rows[:limit], len(rows) > limit

    def _prepare(self, rows):
        for r in rows:
            r["source"] = self.classify(r["path"])
            trusted = r.get("doc_date") and is_trusted(r.get("doc_date_src"))
            r["day"] = date.fromisoformat(r["doc_date"]) if trusted else None
        ids = [r["id"] for r in rows]
        vecs = self.st.note_vectors_means(ids) if ids else {}
        vec_rows = [r for r in rows if r["id"] in vecs]
        M = np.asarray([vecs[r["id"]] for r in vec_rows], dtype=np.float32) if vec_rows else np.zeros((0, 1), np.float32)
        return vec_rows, M @ M.T if len(vec_rows) else np.zeros((0, 0), np.float32)

    # ---------- 分析 ----------
    def analyse(self, rows, link_updates=False, window_days=WINDOW_DAYS, sim_min=SIM_MIN, dup_sim=DUP_SIM, max_bundles=12, max_items=12):
        rows = [dict(r) for r in rows]
        vec_rows, S = self._prepare(rows)
        idx = {r["id"]: i for i, r in enumerate(vec_rows)}
        dated = [r for r in vec_rows if r["day"]]
        core = [r for r in dated if link_updates or r["source"] not in ("update", "diary")]
        parent = {r["id"]: r["id"] for r in core}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        by_day = sorted(core, key=lambda r: (r["day"], r["path"]))
        n_edges = 0
        for i, a in enumerate(by_day):
            for b in by_day[i + 1:]:
                if (b["day"] - a["day"]).days > window_days:
                    break
                if S[idx[a["id"]], idx[b["id"]]] >= sim_min:
                    ra, rb = find(a["id"]), find(b["id"])
                    if ra != rb:
                        parent[ra] = rb
                    n_edges += 1
        comps = collections.defaultdict(list)
        for r in core:
            comps[find(r["id"])].append(r)
        sizes = collections.Counter(len(m) for m in comps.values())
        bundles = [sorted(m, key=lambda r: (r["day"], r["path"])) for m in comps.values() if len(m) >= MIN_BUNDLE]
        updates = [] if link_updates else [r for r in dated if r["source"] in ("update", "diary")]
        for m in bundles:
            lo, hi = m[0]["day"], m[-1]["day"]
            core_ids = [idx[r["id"]] for r in m]
            for u in updates:
                if (lo - u["day"]).days <= ATTACH_DAYS and (u["day"] - hi).days <= ATTACH_DAYS and max(S[idx[u["id"]], j] for j in core_ids) >= sim_min:
                    m.append({**u, "attached": True})
            m.sort(key=lambda r: (r["day"], r["path"]))
        bundles.sort(key=lambda m: (-len(m), m[0]["day"]))
        out_bundles = [self._bundle(m, S, idx) for m in bundles[:max_bundles]]

        dups = []
        n = len(vec_rows)
        if n:
            ii, jj = np.where(np.triu(S, 1) >= dup_sim)
            dups = sorted(({"a": vec_rows[i]["path"], "b": vec_rows[j]["path"], "score": round(float(S[i, j]), 4),
                            "a_date": vec_rows[i]["doc_date"], "b_date": vec_rows[j]["doc_date"]} for i, j in zip(ii, jj)),
                          key=lambda d: -d["score"])
        chains = collections.defaultdict(list)
        update_series = 0
        for r in rows:
            if r["day"]:
                key = series_key(r["path"])
                if not key.split("::", 1)[1]:                        # 纯日期文件名（日更）不成“系列”，单独计数
                    update_series += 1
                    continue
                chains[key].append(r)
        chain_rows = []
        for key, m in chains.items():
            if len(m) < 3 or len({r["day"] for r in m}) < 2:        # 同一天的多篇（如年报分章）不是更新链
                continue
            m.sort(key=lambda r: (r["day"], r["path"]))
            steps = []
            for a, b in zip(m, m[1:]):
                s = float(S[idx[a["id"]], idx[b["id"]]]) if a["id"] in idx and b["id"] in idx else None
                steps.append({"from": a["doc_date"], "to": b["doc_date"], "gap_days": (b["day"] - a["day"]).days, "score": round(s, 4) if s is not None else None})
            chain_rows.append({"series": key.split("::", 1)[1] or os.path.basename(key.split("::", 1)[0]), "dir": key.split("::", 1)[0], "n": len(m),
                               "span": [m[0]["doc_date"], m[-1]["doc_date"]], "notes": [self._note_out(r) for r in m], "steps": steps})
        chain_rows.sort(key=lambda c: (-c["n"], c["series"]))
        cites = self.cites(rows)
        return {"notes": len(rows), "with_vectors": n, "dated": len(dated), "undated": len(rows) - sum(1 for r in rows if r["day"]),
                "window_days": window_days, "sim_min": sim_min, "dup_sim": dup_sim, "link_updates": link_updates,
                "bundle_edges": n_edges, "bundle_count": len(bundles), "pair_count": sizes.get(2, 0),
                "notes_in_bundles": sum(len(m) for m in bundles), "bundles": out_bundles,
                "near_duplicates": dups[:max_items], "near_duplicate_count": len(dups),
                "chains": chain_rows[:max_items], "chain_count": len(chain_rows), "update_series_notes": update_series, "cites": cites}

    def _note_out(self, r):
        return {"path": r["path"], "title": r.get("title"), "doc_date": r.get("doc_date"), "source": r["source"], "attached": bool(r.get("attached"))}

    def _bundle(self, members, S, idx):
        core = [r for r in members if not r.get("attached")]
        anchor = max(core, key=lambda r: (float(np.mean([S[idx[r["id"]], idx[o["id"]]] for o in core if o is not r])) if len(core) > 1 else 0.0, r["path"]))
        return {"start": members[0]["doc_date"], "end": members[-1]["doc_date"], "n": len(members), "attached_updates": sum(1 for r in members if r.get("attached")),
                "sources": dict(collections.Counter(SRC_CN.get(r["source"], r["source"]) for r in members).most_common()),
                "anchor": anchor["path"], "notes": [self._note_out(r) for r in members]}

    # ---------- 单篇 ----------
    def for_note(self, rel, k=60):
        n = self.st.note_by_path(rel)
        if not n:
            return None
        meta = self.st.note_meta(n["id"])
        nb = self.rt.note_neighbors(n["id"], k) or []
        ids = {n["id"]} | {q for q, s in nb}
        if meta.get("doc_date") and is_trusted(meta.get("doc_date_src")):
            d = date.fromisoformat(meta["doc_date"])
            rows_dir, _ = self.scope(os.path.dirname(meta["path"]) or None, (d - timedelta(days=WINDOW_DAYS)).isoformat(),
                                     (d + timedelta(days=WINDOW_DAYS)).isoformat(), limit=150)
            ids |= {r["id"] for r in rows_dir}
        key = series_key(meta["path"])
        if key.split("::", 1)[1]:                          # 同系列的其他期：从第一个日期类目录段往上的目录里，找系列键相同的笔记
            from semantic_web import RE_DATE_SEG
            parts = meta["path"].split("/")[:-1]
            cut = next((i for i, seg in enumerate(parts) if RE_DATE_SEG.match(seg)), len(parts))
            prefix = "/".join(parts[:cut]) + "/" if cut else ""
            for nid, p in self.st.cx.execute("SELECT id, path FROM notes WHERE substr(path,1,?) = ? LIMIT 5000", (len(prefix), prefix)):
                if series_key(p) == key:
                    ids.add(nid)
        rows = list(self.st.notes_meta(ids).values())
        res = self.analyse(rows, max_bundles=50, max_items=50)
        me = meta["path"]
        bundle = next((b for b in res["bundles"] if any(x["path"] == me for x in b["notes"])), None)
        chain = next((c for c in res["chains"] if any(x["path"] == me for x in c["notes"])), None)
        dups = [d for d in res["near_duplicates"] if me in (d["a"], d["b"])]
        metas = self.st.notes_meta([q for q, s in nb[:10]])
        neighbors = [{"path": metas[q]["path"], "score": round(float(s), 4), "doc_date": metas[q].get("doc_date"), "source": self.classify(metas[q]["path"])}
                     for q, s in nb[:10] if q in metas]
        return {"note": {**meta, "source": self.classify(me)}, "bundle": bundle, "chain": chain, "near_duplicates": dups,
                "cites": self.cites_of(me, meta.get("title")), "neighbors": neighbors, "candidates": len(rows)}

    # ---------- 更新链的增量：相邻两篇之间新增了什么、少了什么 ----------
    def increments(self, chain, max_steps=INC_STEPS, top=3, new_sim=INC_NEW_SIM):
        """对更新链最近 max_steps 步，逐段比较后一篇与前一篇：后一篇里与前一篇任何一段的最高相似度都低于 new_sim 的段落算新增，
        反过来算消失。只比较向量，不调用模型；段落给出标题路径和开头一句，内容要回原文看。"""
        notes = chain["notes"]
        out = []
        for a, b in list(zip(notes, notes[1:]))[-max_steps:]:
            na, nb = self.st.note_by_path(a["path"]), self.st.note_by_path(b["path"])
            if not na or not nb:
                continue
            ra, va = self.st.note_chunk_vectors(na["id"])
            rb, vb = self.st.note_chunk_vectors(nb["id"])
            if not len(ra) or not len(rb):
                continue
            from retrieval import RE_FM
            def bodies(rows):                                  # 去掉 frontmatter；正文不足 120 字的段（文件头、结束语）不参与比较
                out_rows = []
                for row in rows:
                    ch = self.st.chunk(row[0])
                    text = (self.rt.chunk_text(ch) or "") if ch else ""
                    text = RE_FM.sub("", text, count=1) if text.lstrip().startswith("---") else text
                    text = re.sub(r"\s+", " ", text.strip())
                    out_rows.append((ch, text if len(text) >= 120 else None))
                return out_rows
            ba, bb = bodies(ra), bodies(rb)
            keep_a = np.asarray([t is not None for _, t in ba]); keep_b = np.asarray([t is not None for _, t in bb])
            if not keep_a.any() or not keep_b.any():
                continue
            sim = vb @ va.T
            best_b = np.where(keep_b, sim[:, keep_a].max(axis=1), 1.0)
            best_a = np.where(keep_a, sim[keep_b, :].max(axis=0), 1.0)
            def describe(rows, info, best, order):
                items = []
                for k in order:
                    if best[k] >= new_sim or len(items) >= top:
                        break
                    ch, text = info[k]
                    items.append({"heading": self.rt._heading_context(ch).strip().replace("\n", " › ")[:120], "snippet": text[:180],
                                  "closest": round(float(best[k]), 3), "chunk_index": rows[k][1]})
                return items
            out.append({"from": {"path": a["path"], "doc_date": a["doc_date"]}, "to": {"path": b["path"], "doc_date": b["doc_date"]},
                        "chunks": [int(keep_a.sum()), int(keep_b.sum())],
                        "new_share": round(float((best_b[keep_b] < new_sim).mean()), 3),
                        "dropped_share": round(float((best_a[keep_a] < new_sim).mean()), 3),
                        "new": describe(rb, bb, best_b, np.argsort(best_b)), "dropped": describe(ra, ba, best_a, np.argsort(best_a))})
        return {"new_sim": new_sim, "steps": out}

    # ---------- 显式引用（结构扫描库的 wikilink） ----------
    def _structure_cx(self):
        if self.structure_index is None:
            return None
        path = self.structure_index()
        if not path or not os.path.isfile(str(path)):
            return None
        uri = "file:" + str(path)
        try:
            return sqlite3.connect(uri + "?mode=ro", uri=True)
        except sqlite3.Error:
            return sqlite3.connect(uri + "?immutable=1", uri=True)

    def cites(self, rows):
        cx = self._structure_cx()
        if cx is None:
            return None
        try:
            title_to_path = {r["title"]: r["path"] for r in rows if r.get("title")}
            paths = [r["path"] for r in rows]
            out = []
            for i in range(0, len(paths), 400):
                chunk = paths[i:i + 400]
                marks = ",".join("?" * len(chunk))
                for src, term in cx.execute(f"SELECT n.path, m.term FROM mentions m JOIN notes n ON n.id=m.note_id WHERE m.kind='link' AND n.path IN ({marks})", chunk):
                    tgt = title_to_path.get(term)
                    if tgt and tgt != src:
                        out.append({"from": src, "to": tgt})
            return out
        except sqlite3.Error:
            return None
        finally:
            cx.close()

    def cites_of(self, path, title):
        cx = self._structure_cx()
        if cx is None:
            return None
        try:
            terms = [t for (t,) in cx.execute("SELECT m.term FROM mentions m JOIN notes n ON n.id=m.note_id WHERE m.kind='link' AND n.path=?", (path,))
                     if not re.fullmatch(r"\d{4}", t)]                 # 年份笔记（2024/2025）不算引用
            outgoing = []
            for i in range(0, len(terms), 400):
                chunk = terms[i:i + 400]
                marks = ",".join("?" * len(chunk))
                outgoing += [p for (p,) in self.st.cx.execute(f"SELECT path FROM notes WHERE title IN ({marks})", chunk) if p != path]
            incoming = [p for (p,) in cx.execute("SELECT n.path FROM mentions m JOIN notes n ON n.id=m.note_id WHERE m.kind='link' AND m.term=? AND n.path!=?", (title, path))] if title else []
            return {"outgoing": sorted(set(outgoing))[:40], "incoming": sorted(set(incoming))[:40]}
        except sqlite3.Error:
            return None
        finally:
            cx.close()

    # ---------- 文本 ----------
    @staticmethod
    def render(res, display=lambda p: p, scope_label=""):
        L = [f"范围 {scope_label}：{res['notes']} 篇（有向量 {res['with_vectors']}，有材料日期 {res['dated']}，无可信日期 {res['undated']}）"
             f"　事件包规则：日期差 ≤ {res['window_days']} 天且相似度 ≥ {res['sim_min']}，日更/日记{'参与' if res['link_updates'] else '不参与'}连边"]
        L.append(f"事件包 {res['bundle_count']} 个（≥{MIN_BUNDLE} 篇，共 {res['notes_in_bundles']} 篇），另有 {res['pair_count']} 对两篇成对；近重复 {res['near_duplicate_count']} 对；"
                 f"更新链 {res['chain_count']} 条（纯日期命名的日更 {res.get('update_series_notes', 0)} 篇不计入系列）")
        for b in res["bundles"]:
            L.append(f"\n事件包 {b['start']} → {b['end']}  {b['n']} 篇（挂上日更 {b['attached_updates']}）  {b['sources']}  锚点：{os.path.basename(b['anchor'])[:-3]}")
            for x in b["notes"][:10]:
                L.append(f"    {x['doc_date']}  [{SRC_CN.get(x['source'], x['source'])}]{'（挂上）' if x['attached'] else ''}  {display(x['path'])}")
            if len(b["notes"]) > 10:
                L.append(f"    … 共 {b['n']} 篇")
        if res["near_duplicates"]:
            L.append("\n近重复（相似度 ≥ %.2f）：" % res["dup_sim"])
            for d in res["near_duplicates"]:
                L.append(f"    {d['score']:.3f}  {display(d['a'])}  ≈  {display(d['b'])}")
        if res["chains"]:
            L.append("\n更新链（同系列按材料日期）：")
            for c in res["chains"]:
                sims = [s["score"] for s in c["steps"] if s["score"] is not None]
                L.append(f"    {c['n']} 篇  {c['span'][0]} → {c['span'][1]}  {c['series'][:40]}  相邻相似度中位 {np.median(sims):.2f}" if sims else f"    {c['n']} 篇  {c['span'][0]} → {c['span'][1]}  {c['series'][:40]}")
        if res["cites"]:
            L.append(f"\n显式引用（wikilink 指向范围内另一篇）{len(res['cites'])} 条：" + "；".join(f"{os.path.basename(c['from'])[:-3]} → {os.path.basename(c['to'])[:-3]}" for c in res["cites"][:8]))
        L.append("\n事件包只说明同一时间窗内内容相近，是否同一事件回正文核对；锚点 = 与包内其他笔记平均最相似的一篇，从它开始读。")
        return "\n".join(L)

    @staticmethod
    def render_note(res, display=lambda p: p):
        n = res["note"]
        L = [f"{display(n['path'])}  [{SRC_CN.get(n['source'], n['source'])}] 材料日期 {n.get('doc_date') or '—'}（{n.get('doc_date_src') or '未知'}）  候选 {res['candidates']} 篇"]
        b = res["bundle"]
        if b:
            L.append(f"所在事件包 {b['start']} → {b['end']}  {b['n']} 篇  {b['sources']}  锚点：{os.path.basename(b['anchor'])[:-3]}")
            for x in b["notes"][:12]:
                L.append(f"    {x['doc_date']}  [{SRC_CN.get(x['source'], x['source'])}]{'（挂上）' if x['attached'] else ''}  {display(x['path'])}")
        else:
            L.append("所在事件包：无（±%d 天内没有 ≥ %.2f 相似的其他材料，或本篇没有可信的材料日期）" % (WINDOW_DAYS, SIM_MIN))
        c = res["chain"]
        if c:
            L.append(f"所在更新链 {c['n']} 篇  {c['span'][0]} → {c['span'][1]}：" + "；".join(f"{x['doc_date']} {os.path.basename(x['path'])[:-3][:40]}" for x in c["notes"][:8]))
            for st in (c.get("increments") or {}).get("steps", []):
                L.append(f"  增量 {st['from']['doc_date']} → {st['to']['doc_date']}：后一篇 {st['chunks'][1]} 段里 {st['new_share']:.0%} 是新内容，前一篇 {st['chunks'][0]} 段里 {st['dropped_share']:.0%} 没有延续")
                for x in st["new"]:
                    L.append(f"    ＋ {x['heading'] or '（无标题）'}｜{x['snippet'][:110]}（与前一篇最近的一段相似度 {x['closest']}）")
                for x in st["dropped"][:2]:
                    L.append(f"    － {x['heading'] or '（无标题）'}｜{x['snippet'][:110]}")
        if res["near_duplicates"]:
            L.append("近重复：" + "；".join(f"{d['score']:.3f} {display(d['b'] if d['a'] == n['path'] else d['a'])}" for d in res["near_duplicates"]))
        cites = res.get("cites")
        if cites:
            L.append(f"引用它的笔记 {len(cites['incoming'])} 篇：" + "；".join(os.path.basename(p)[:-3] for p in cites["incoming"][:6]))
            L.append(f"它引用的笔记 {len(cites['outgoing'])} 篇：" + "；".join(os.path.basename(p)[:-3] for p in cites["outgoing"][:6]))
        L.append("语义近邻（前 10）：")
        for x in res["neighbors"]:
            L.append(f"    {x['score']:.3f}  {display(x['path'])}  [{SRC_CN.get(x['source'], x['source'])}] {x['doc_date'] or ''}")
        return "\n".join(L)
