"""全库审计：回答 关键词检索 在结构上答不了的六类问题。

每一类都是对全部概念或全部概念对做一次扫描，而不是查一个词。
产物写入 .cache/audit.json，供 CLI 与 Dashboard 使用。
"""
import sqlite3, collections, re, itertools, json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sources import classify, quarter_of

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.environ.get("METALAYER_STRUCTURE_CACHE") or os.path.join(ROOT, ".cache")
DB = os.path.join(CACHE, "index.sqlite")
OUT = os.path.join(CACHE, "audit.json")
GRAPH = os.path.join(CACHE, "graph.json")

GENERIC = re.compile(r'^(Technology|Investment|Financials|Healthcare|Semiconductors?|Analysis|Summary|Software|Hardware|Industry|Market|Company|Research|Strategy|Overview|Business|Product|Growth|Revenue|Data|Model|Models|System|Platform|Service|Services|Cloud|Energy|Media|Consumer|Retail|Finance|Fintech|Innovation|InvestmentStrategy|InvestmentAnalysis|InvestmentResearch|MachineLearning|DeepLearning|人工智能|美国|中国|科技|投资|分析|Expert|U\.S|USA|US)$', re.I)
NOISE = re.compile(r'[/\\]|synopsis|^images?[_ ]|^A\d_|未解决|_state$|_plan$|conflicted copy', re.I)
SELL_JARGON = re.compile(r'^(Overweight|Underweight|Outperform|Underperform|Neutral|Buy|Sell|Hold|BuyRating|SellRating|Consensus|Estimate|Forecast|Target Price|PriceTarget|.*Consensus Data|EPS.*|.*CAGR|FY\d+E?|Q[1-4].*|.*Season)$', re.I)
INDEX_LIKE = re.compile(r'(Index|指数|Composite|Average|S&P|Russell|NASDAQ|Nikkei|TOPIX|STOXX|Hang Seng|Dow Jones|Sector$|Staples$|Discretionary$|Utilities$|Financials$|Services$|Materials$|Industrials$|Energy$|Estate$|Care$)', re.I)


def load():
    cx = sqlite3.connect(DB)
    notes = {}
    for nid, path, folder, y, m, title, dsrc in cx.execute("SELECT id,path,folder,year,month,title,date_src FROM notes"):
        notes[nid] = dict(path=path, src=classify(path), q=quarter_of(y, m, dsrc), folder=folder or "",
                          title=title, dated=(dsrc == 'filename'))
    canon = dict(cx.execute("SELECT term,canon FROM terms WHERE kind='concept'"))
    kind = dict(cx.execute("SELECT canon,kind FROM terms"))
    per_note = collections.defaultdict(set)
    linkshare = collections.Counter(); anyshare = collections.Counter()
    for nid, term, k in cx.execute("SELECT note_id,term,kind FROM mentions WHERE kind IN ('link','tag')"):
        c = canon.get(term)
        if c:
            per_note[nid].add(c); anyshare[c] += 1
            if k == 'link': linkshare[c] += 1
    titles = {t.lower() for (t,) in cx.execute("SELECT title FROM notes")}
    cx.close()
    return notes, kind, per_note, linkshare, anyshare, titles


def build(verbose=True):
    notes, kind, per_note, linkshare, anyshare, titles = load()
    df = collections.Counter(); bysrc = collections.defaultdict(collections.Counter)
    byq = collections.defaultdict(collections.Counter); byq_sure = collections.defaultdict(collections.Counter)
    first_note = {}; srcs_of = collections.defaultdict(set); home = collections.defaultdict(collections.Counter)
    for nid in sorted(per_note, key=lambda n: notes[n]['q']):
        n = notes[nid]
        for c in per_note[nid]:
            df[c] += 1; bysrc[c][n['src']] += 1
            if n['q']: byq[c][n['q']] += 1              # 只靠修改时间定日期的笔记不进季度统计
            srcs_of[c].add(n['src']); home[c][n['folder']] += 1
            if n['dated']:
                byq_sure[c][n['q']] += 1
                if c not in first_note: first_note[c] = nid
    QS = sorted({n['q'] for n in notes.values() if '2023Q1' <= n['q'] <= time.strftime('%Y') + 'Q4'})
    last, prev = QS[-1], QS[-2]
    ok = lambda c: kind.get(c) == 'concept' and not GENERIC.match(c) and not re.match(r'^[A-Z]{1,3}$|^\d', c) and not NOISE.search(c)
    is_entity = lambda c: anyshare[c] and linkshare[c] / anyshare[c] >= 0.5
    multi_src = lambda c: len(srcs_of[c] - {'unknown', 'diary'}) >= 2

    def first_q(c):
        """进入视野的季度：文件名日期是材料日期，老笔记会被回填新概念，所以取累计达 3 篇的季度"""
        qs = byq_sure[c] if byq_sure[c] else byq[c]
        need = max(3, int(sum(qs.values()) * 0.1)); acc = 0
        for q in sorted(qs):
            acc += qs[q]
            if acc >= need: return q
        return max(qs)

    def src_of_first(c):
        n = notes[first_note[c]]
        return n['src'], n['path'].rsplit('/', 1)[-1][:-3]

    out = {"quarters": QS, "last": last, "prev": prev}

    # 1 注意力退潮
    stale = []
    for c, qs in byq.items():
        if not ok(c) or df[c] < 25: continue
        pq, peak = max(qs.items(), key=lambda x: x[1]); rec = sum(qs.get(q, 0) for q in QS[-3:])
        if peak >= 10 and rec == 0:
            stale.append(dict(term=c, peak_q=pq, peak=peak, total=df[c], last_q=max(qs)))
    stale.sort(key=lambda x: -x['peak'])
    out['stale'] = stale[:80]

    # 2 新概念（本季 / 上季）与入口来源
    def newcomers(q, min_df):
        rows = []
        for c in df:
            if c in first_note and first_q(c) == q and df[c] >= min_df and ok(c) and multi_src(c):
                s, p = src_of_first(c)
                rows.append(dict(term=c, df=df[c], src=s, first=p))
        rows.sort(key=lambda x: -x['df'])
        dist = collections.Counter(r['src'] for r in rows)
        return rows[:80], dict(dist.most_common())
    out['new_last'], out['new_last_src'] = newcomers(last, 4)
    out['new_prev'], out['new_prev_src'] = newcomers(prev, 6)

    # 3 老概念的新关联（排除日报类笔记：它们把当天所有事放在一篇里）
    big = {c for c, v in df.items() if v >= 40 and ok(c) and multi_src(c)}
    pair_first = {}; pair_n = collections.Counter()
    for nid in sorted(per_note, key=lambda n: notes[n]['q']):
        n = notes[nid]
        if not n['dated'] or n['src'] == 'diary': continue
        cs = sorted(per_note[nid] & big)
        if len(cs) > 120: continue
        for a, b in itertools.combinations(cs, 2):
            pair_n[(a, b)] += 1
            if (a, b) not in pair_first: pair_first[(a, b)] = n['q']
    old_cut = QS[-5]
    links = []
    for (a, b), q in pair_first.items():
        if q not in (prev, last) or pair_n[(a, b)] < 6: continue
        if first_q(a) > old_cut or first_q(b) > old_cut: continue
        if a.lower() in b.lower() or b.lower() in a.lower(): continue
        if INDEX_LIKE.search(a) or INDEX_LIKE.search(b): continue
        links.append(dict(a=a, b=b, n=pair_n[(a, b)], first=q, a_since=first_q(a), b_since=first_q(b)))
    links.sort(key=lambda x: -x['n'])
    out['new_links'] = links[:80]

    # 4 卖方依赖：只看实体，排除卖方术语与指数名
    sell = []
    for c, v in df.items():
        if v < 30 or not ok(c) or not is_entity(c) or SELL_JARGON.match(c) or INDEX_LIKE.search(c): continue
        s = bysrc[c]; known = v - s['unknown'] - s['diary']
        if known < 15: continue
        ss = s['sellside'] / known; pri = s['primary'] + s['expert'] + s['arxiv']
        if ss >= 0.75 and pri == 0:
            sell.append(dict(term=c, df=v, share=round(ss, 2), indep=s['indep']))
    sell.sort(key=lambda x: -x['df'])
    out['sellside_only'] = sell[:80]

    # 5 一手基础：官方/专家/论文占比高
    prim = []
    for c, v in df.items():
        if v < 30 or not ok(c): continue
        s = bysrc[c]; known = v - s['unknown'] - s['diary']
        if known < 15: continue
        pr = (s['primary'] + s['expert'] + s['arxiv']) / known
        if pr >= 0.4:
            prim.append(dict(term=c, df=v, share=round(pr, 2), primary=s['primary'], expert=s['expert'], arxiv=s['arxiv']))
    prim.sort(key=lambda x: -x['df'])
    out['primary_heavy'] = prim[:80]

    # 6 研究空洞：反复出现却没有专门笔记
    holes = [dict(term=c, df=v) for c, v in df.items()
             if v >= 80 and c.lower() not in titles and ok(c) and is_entity(c)]
    holes.sort(key=lambda x: -x['df'])
    out['holes'] = holes[:80]

    # 7 文件夹的对外依赖：对笔记最多的公司文件夹各算一次
    folders = collections.Counter()
    for n in notes.values():
        m = re.search(r'Companies/[^/]+/([^/]+)', n['folder'])
        if m: folders[m.group(1)] += 1
    deps = {}
    for comp, _ in folders.most_common(10):
        inside = [nid for nid, n in notes.items() if f'/{comp}/' in n['folder'] + '/']
        cnt = collections.Counter()
        for nid in inside:
            for c in per_note.get(nid, ()): cnt[c] += 1
        rows = []
        for c, v in cnt.items():
            if v < 6 or not ok(c) or df[c] < 40: continue
            sh = v / df[c]
            if sh < 0.15:
                h = max(home[c].items(), key=lambda x: x[1])[0]
                rows.append(dict(term=c, inside=v, total=df[c], share=round(sh, 2), home=h))
        rows.sort(key=lambda x: -x['inside'])
        deps[comp] = dict(notes=len(inside), rows=rows[:30])
    out['folder_deps'] = deps

    json.dump(out, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    if verbose:
        print(f"审计完成：退潮 {len(stale)} | {last} 新概念 {len(out['new_last'])} | 新关联 {len(links)} | "
              f"卖方依赖 {len(sell)} | 一手基础 {len(prim)} | 空洞 {len(holes)} | 文件夹 {len(deps)} → {os.path.relpath(OUT, ROOT)}")
    return out


def month_periods(g, today=None):
    """graph.json 的 evo_m 里出现过的月份（YYYYMM），不晚于当月。"""
    import time
    t = today or time.localtime()
    cap = t.tm_year * 100 + t.tm_mon
    return sorted({row[0] for rows in (g.get("evo_m") or {}).values() for row in rows if row[0] <= cap})


def hot(g, quarters, last, top=40, min_recent=6, grain="quarter"):
    """升温：最近两期的期均提及比之前四期高出多少，与 Dashboard 图谱页“升温”峰高同一算法。期是季（默认）或月。
    每期提及来自 graph.json 的 evo / evo_m（只算有材料日期的笔记）；分数 = log2(倍数)/2.2 截到 [0,1]，再按最近两期篇数折算（ln(1+篇数)/ln(81)，截到 [0.25,1]）。"""
    import math
    if grain == "month":
        quarters = month_periods(g)
        last = quarters[-1] if quarters else None
        evo = {k: {row[0]: [row[1]] for row in rows} for k, rows in (g.get("evo_m") or {}).items()}
    else:
        evo = g.get("evo") or {}
    li = quarters.index(last) if last in quarters else -1
    if li < 5:
        return None
    recent_q, prev_q = quarters[li - 1:li + 1], quarters[li - 5:li - 1]
    names = g.get("names") or []
    h = g.get("hierarchy") or {}
    root_name = {n["id"]: n.get("display_name") for n in h.get("nodes", []) if n.get("level") == 1}
    paths = h.get("node_paths") or []
    rows = []
    for k, v in evo.items():
        i = int(k)
        if not 0 <= i < len(names): continue
        rec = sum(v[q][0] for q in recent_q if q in v); prv = sum(v[q][0] for q in prev_q if q in v)
        if rec < min_recent: continue
        ratio = (rec / 2 + .5) / (prv / 4 + .5)
        score = min(max(math.log2(ratio) / 2.2, 0.0), 1.0) * min(max(math.log1p(rec) / math.log1p(80), .25), 1.0)
        if score <= 0: continue
        root = paths[i][0] if i < len(paths) and paths[i] else None
        rows.append({"term": names[i], "recent": rec, "previous": prv, "ratio": round(ratio, 2), "score": round(score, 3),
                     "cluster": root_name.get(root) or "", "cluster_id": root})
    rows.sort(key=lambda r: (-r["score"], -r["recent"], r["term"]))
    label = (lambda p: f"{p // 100}-{p % 100:02d}") if grain == "month" else str
    return {"grain": grain, "recent_quarters": [label(p) for p in recent_q], "previous_quarters": [label(p) for p in prev_q], "count": len(rows), "rows": rows[:top]}


def show(section=None, arg=None):
    with open(OUT, encoding='utf-8') as f: d = json.load(f)
    def head(t): print("\n" + "=" * 92 + f"\n{t}\n" + "=" * 92)
    if section in (None, 'stale'):
        head(f"注意力退潮 · 曾单季 ≥10 篇、最近三季合计 0 篇（共 {len(d['stale'])}）")
        for r in d['stale'][:40]: print(f"  {r['term']:<36} 峰值 {r['peak_q']} {r['peak']:>3}篇  总 {r['total']:>3}篇  最后出现 {r['last_q']}")
    if section in (None, 'new'):
        head(f"{d['last']} 进入视野的新概念 · 已 ≥4 篇、≥2 种来源（共 {len(d['new_last'])}）；入口来源分布 {d['new_last_src']}")
        for r in d['new_last'][:40]: print(f"  {r['term']:<32}{r['df']:>3}篇  首见[{r['src']}] {r['first'][:70]}")
        head(f"{d['prev']} 进入视野、现已 ≥6 篇（共 {len(d['new_prev'])}）")
        print("  " + " · ".join(f"{r['term']}({r['df']})" for r in d['new_prev'][:45]))
    if section in (None, 'hot') and GRAPH and os.path.isfile(GRAPH):
        month = section == 'hot' and arg == 'month'
        with open(GRAPH, encoding='utf-8') as f: hr = hot(json.load(f), d.get('quarters') or [], d.get('last'), grain="month" if month else "quarter")
        if hr:
            rq, pq = hr['recent_quarters'], hr['previous_quarters']
            u, u2, avg = ("个月", "月", "月均") if month else ("季", "季", "季均")
            head(f"升温 · 最近两{u}（{'、'.join(rq)}）的{avg}提及比之前四{u}（{pq[0]}–{pq[-1]}）高出最多的概念（最近两{u} ≥6 篇；共 {hr['count']}，列前 {len(hr['rows'])}）")
            print(f"  排序与图谱页地形视图的“升温”峰高一致（时间粒度选“{u2}”时）：倍数取对数，再按最近两{u}篇数折算，篇数少的打折。倍数 =（最近两{u}篇数/2 + 0.5）÷（之前四{u}篇数/4 + 0.5）。" + ("" if month else "按月看：audit(section=\"hot\", arg=\"month\")。"))
            print(f"  最新一{u2} {rq[-1]} 可能还没结束，篇数偏少；只数有材料日期（文件名或 frontmatter）的笔记。")
            for r in hr['rows']: print(f"  {r['term']:<32} 最近两{u} {r['recent']:>4} 篇  之前四{u} {r['previous']:>4} 篇  {avg} {r['ratio']:>5.1f}×  所在大簇 {r['cluster'] or '—'}")
        elif month:
            print("\n按月的升温需要本代结构里的按月篇数（evo_m），等下一次结构构建。")
    if section in (None, 'links'):
        head(f"老概念的新关联 · 双方入库 ≥1 年，却在 {d['prev']}/{d['last']} 才第一次同现（共 {len(d['new_links'])}）")
        for r in d['new_links'][:40]: print(f"  {r['n']:>3}  {r['a']}  ×  {r['b']}   首次 {r['first']}（各自入库 {r['a_since']} / {r['b_since']}）")
    if section in (None, 'sellside'):
        head(f"卖方依赖 · ≥75% 来自卖方研报、一手/专家/论文为零的实体（共 {len(d['sellside_only'])}）")
        for r in d['sellside_only'][:40]: print(f"  {r['term']:<34}{r['df']:>5}篇  卖方 {r['share']:.0%}  独立媒体 {r['indep']}")
    if section in (None, 'primary'):
        head(f"一手基础 · 官方/专家/论文来源 ≥40%（共 {len(d['primary_heavy'])}）")
        for r in d['primary_heavy'][:40]: print(f"  {r['term']:<34}{r['df']:>5}篇  一手 {r['share']:.0%}  (官方 {r['primary']} / 专家 {r['expert']} / 论文 {r['arxiv']})")
    if section in (None, 'holes'):
        head(f"研究空洞 · 反复出现（≥80 篇）却没有专门笔记的实体（共 {len(d['holes'])}）")
        print("  " + " · ".join(f"{r['term']}({r['df']})" for r in d['holes'][:60]))
    if section in (None, 'deps'):
        comps = [arg] if arg else list(d['folder_deps'])[:3]
        for comp in comps:
            v = d['folder_deps'].get(comp)
            if not v: print(f"没有 {comp} 的数据，可选：{', '.join(d['folder_deps'])}"); continue
            head(f"{comp} 文件夹（{v['notes']} 篇）依赖、但 85% 以上笔记在别处的概念")
            for r in v['rows'][:25]: print(f"  {r['term']:<26} 内 {r['inside']:>3} / 全库 {r['total']:>4} ({r['share']:.0%})   主要在: {r['home'][:55]}")
    # 语义层栏目（structure_build 里 semantic_layer 写入；旧代没有就跳过）
    sc = d.get('semantic_contrast')
    if section in (None, 'semantic') and sc:
        ami = sc.get('ami') or {}
        head(f"语义视角对照 · 语义大簇 {sc['roots']} / 子簇 {sc['subs']}（{sc['notes']} 篇有向量）· 一致度 大簇vs链接簇 {ami.get('root_vs_link_leaf')} · 子簇vs链接簇 {ami.get('sub_vs_link_leaf')} · 大簇vs目录 {ami.get('root_vs_folder')} · 链接簇vs目录 {ami.get('link_leaf_vs_folder')}")
        print("  跨目录主题（语义子簇在链接簇与目录里都很分散）：")
        for s in sc['cross_cutting_subs'][:10]: print(f"    {s['id']:<8}{s['size']:>5}篇  链接簇最大一块 {s['link_purity']:.0%}  {' · '.join(s['concepts'])}  目录 {' / '.join(f'{f} {v}' for f, v in s['folders'][:2])}")
        print("  被语义视角拆开的链接簇（最大子簇占比越低越散）：")
        for g in sc['split_link_groups'][:10]: print(f"    {g['name'][:34]:<36}{g['notes']:>5}篇  ≥10 篇的子簇 {g['subclusters_10plus']}  最大一块 {g['largest_share']:.0%}")
    if section in (None, 'misfiled') and d.get('misfiled'):
        m = d['misfiled']
        head(f"疑似错放 · 前 10 近邻里 ≥8 篇在另一个目录（共 {m['count']}；只是线索，是否移动由使用者判断）")
        for r in m['rows'][:30]: print(f"  {r['title'][:46]:<48} 现在 {r['now'][:34]:<36} 近邻在 {r['neighbors_in'][:34]} ({r['count']}/10, sim5 {r['sim5']})")
    if section in (None, 'hubs') and d.get('hubs'):
        head("枢纽笔记 · 被最多其他笔记视为近邻（日记、长综述常在此；扩散网里它们会把很多主题连在一起）")
        for r in d['hubs'][:20]: print(f"  {r['in_degree']:>4}  [{r['source']}] {r['title'][:70]}")
    if section in (None, 'dups') and d.get('near_duplicates'):
        m = d['near_duplicates']
        head(f"近重复 · 向量相似度 ≥0.93 的笔记对（共 {m['count']}）")
        for r in m['rows'][:30]: print(f"  {r['score']:.3f}  {r['a'].rsplit('/', 1)[-1][:45]:<47} ≈ {r['b'].rsplit('/', 1)[-1][:45]}")
    ax = d.get('semantic_axes')
    if section in (None, 'axes') and isinstance(ax, dict):
        if ax.get('status') != 'ok':
            head(f"语义维度轴 · 本代结构没有算出来（{ax.get('status')}）；锚句在 scripts/semantic_axes.yaml，下一次构建重试")
        else:
            head(f"语义维度轴 · 锚句定方向、笔记向量投影；看同一对象前后的变化，不看绝对值（模型 {ax.get('model')}；锚句在 scripts/semantic_axes.yaml）")
            if ax.get('correlation'): print("  轴间相关（全库逐篇分数）：" + "；".join(f"{k} {v:+.2f}" for k, v in ax['correlation'].items()))
            for a in ax['axes']:
                v = a.get('validation')
                print(f"\n  [{a['id']}] {a['pos_label']} ↔ {a['neg_label']}  锚句 {a['anchors'][0]}+{a['anchors'][1]} 句  两极余弦 {a['pole_cosine']}  覆盖 {a['covered']} 篇  全库均值 {a['mean']} 标准差 {a['std']}")
                if v: print(f"    对{v['against']}的区分度 {v['auc']}（正面 {v['n_pos']} 篇均值 {v['mean_pos']}，中性 {v['mean_neu']}，负面 {v['n_neg']} 篇均值 {v['mean_neg']}）")
                print("    来源基准：" + "；".join(f"{k} {x:+.4f}" for k, x in sorted(a['baseline'].items(), key=lambda kv: -kv[1])))
                print(f"    最偏「{a['pos_label']}」：" + "；".join(f"{t['title'][:40]}({t['score']:+.3f})" for t in a['top'][:4]))
                print(f"    最偏「{a['neg_label']}」：" + "；".join(f"{t['title'][:40]}({t['score']:+.3f})" for t in a['bottom'][:4]))
    if section in (None, 'rising') and isinstance(d.get('rising_relations'), list):
        head("正在变强的簇间关系（近 4 季桥接笔记 ≥5 篇且 ≥ 前 4 季的 2 倍）")
        for r in d['rising_relations'][:20]:
            name = lambda b: (b.get('display_name') or ' · '.join(b['representatives'][:3]))
            print(f"  {name(r['a'])[:26]:<28} ⇄ {name(r['b'])[:26]:<28} 近 4 季 {r['recent_4']:>3} vs 前 4 季 {r['previous_4']:>3}  累计 {r['bridge_notes']}")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == 'show':
        show(sys.argv[2] if len(sys.argv) > 2 else None, sys.argv[3] if len(sys.argv) > 3 else None)
    else:
        build()
