"""别名归一：把同一实体的多种写法合并成一个规范名。全程零 LLM。

证据来源，全部取自本库自身：
  1. 库内 [[A|B]] 别名对（手工标注的等价关系，含中英对译与 ticker）
  2. 大小写 / 全角 / 排版折叠
人工覆盖写在 aliases.yaml 的 merge / split 两节，永远优先于自动推断；distinct 一节记录判为不同实体的别名对，
只用来把已裁决的对从待确认清单里去掉，不影响合并。
"""
import os, re, sqlite3, json, sys, collections

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(os.environ.get("METALAYER_STRUCTURE_CACHE") or os.path.join(ROOT, ".cache"), "index.sqlite")
DATA = os.environ.get("METALAYER_STRUCTURE_DATA") or os.path.join(ROOT, "data")
YAML = os.path.join(ROOT, "aliases.yaml")
# 默认完全自包含：只用本库自身的证据。如需引入外部实体表，显式设 METALAYER_EXT_REGISTRY。
REGISTRY = os.environ.get("METALAYER_EXT_REGISTRY", "")

MIN_PAIR = 3        # 别名对至少出现 3 次才采信，滤掉一次性笔误
MAX_COMP = 25       # 等价类超过这个规模判为链式误连，拆开待裁决

from sources import SELLSIDE, INDEP, EXPERT

SOURCES = SELLSIDE | INDEP | EXPERT
METRICS = {  # 财务/时间术语：出现在几乎所有公司笔记里，作为概念节点无区分度
 "eps","gaap","non-gaap","fcf","ebit","ebitda","cagr","opex","capex","asp","p/e","pe","ev",
 "ev/ebitda","roic","roe","roa","wacc","dcf","tam","sam","som","yoy","qoq","mom","bps",
 "gross margin","operating margin","net income","revenue","free cash flow","enterprise value",
 "buyback","dividend","guidance","consensus","beat","miss","eps beat","股息","毛利率","营业利润率",
}
RE_FYQ = re.compile(r"^(fy|cy|q|h)\s?\d{1,2}$|^\d{4}q[1-4]$|^q[1-4]\s?\d{2,4}$", re.I)
RE_NUM = re.compile(r"^[\d\s.,%$+\-/:()]+$")
RE_BROKEN = re.compile(r"\[\[|\]\]|\+ file\.|^\s*$|^[^\w一-鿿]+$")


# 结构化流程写进笔记的占位符（Exhibit 12 / Image 149 / Speaker 1 …），不是研究概念
RE_PLACEHOLDER = re.compile(
    r"^(image|img|figure|fig|exhibit|table|chart|slide|page|speaker|source|appendix|"
    r"section|footnote|note|attachment|screenshot|graph|diagram|panel|item|example|"
    r"\u56fe|\u8868|\u56fe\u8868|\u9644\u4ef6|\u6765\u6e90)[\s_\-#.]*\d+$", re.I)
RE_HASHLIKE = re.compile(r"[0-9a-f]{24,}|_MD5$|^==.*==$|^\*\*.*\*\*$", re.I)   # hash、高亮/粗体残留
RE_FILENAME_LIKE = re.compile(r" - .* - \d{6,8}$| - \d{8}$|^\d{8} - ")
RE_TPLVAR = re.compile(r"^frame[_\-]?\d+[a-z]?\d*[a-z]?\.?$|"
                       r"^[a-z]+_(keyword|value|name|field|var|placeholder)\d*$|"
                       r"^(overall|commonly)[_ ][a-z0-9_ ]+$", re.I)
PROCESS = {"draft", "template", "inbox", "todo", "archive", "index"}
GENERIC = {"text","link","video","audio","image","table","chart","figure","cover","slide",
           "duration","uptime","purpose","note","source","title","summary","content",
           "transcript","speaker","page","section","appendix","example","item","overview"}


def classify(term):
    low = term.lower().strip()
    if RE_BROKEN.search(term) or RE_NUM.match(term) or len(term) > 80:
        return "junk"
    if RE_HASHLIKE.search(term) or low in ("undefined", "null", "none", "nan", "n/a"):
        return "junk"
    if RE_FILENAME_LIKE.search(term):           # "Source - Example - 20250301" 是文件名不是概念
        return "junk"
    if RE_PLACEHOLDER.match(term) or RE_TPLVAR.match(term) or low in GENERIC or low in PROCESS:
        return "junk"
    if RE_FYQ.match(low) or re.match(r"^20\d{2}$", low):
        return "period"
    if low in SOURCES:
        return "source"
    if low in METRICS:
        return "metric"
    return "concept"


def fold(s):
    """大小写 + 全角 + 空白折叠，用于判断两个写法是否只差排版。"""
    s = s.strip().lower()
    s = s.replace("　", " ").replace("，", ",").replace("．", ".")
    s = re.sub(r"[\s\-_.·]+", "", s)
    return s


def load_yaml_overrides():
    merge, split, distinct = [], set(), set()
    if not os.path.exists(YAML) and not os.environ.get("METALAYER_STRUCTURE_CACHE"):
        return merge, split, distinct
    sec = None
    for line in open(YAML, encoding="utf-8"):
        t = line.rstrip()
        if not t.strip() or t.strip().startswith("#"):
            continue
        if t.startswith("merge:"):
            sec = "m"; continue
        if t.startswith("split:"):
            sec = "s"; continue
        if t.startswith("distinct:"):
            sec = "d"; continue
        if t.startswith("  - ") or t.startswith("- "):
            val = t.split("- ", 1)[1].strip()
            if sec == "m":
                parts = [p.strip() for p in val.split("|") if p.strip()]
                if len(parts) >= 2:
                    merge.append(parts)
            elif sec == "s":
                split.add(val.strip())
            elif sec == "d":
                parts = [p.strip() for p in val.split("|") if p.strip()]
                if len(parts) == 2:
                    distinct.add(frozenset(parts))
    return merge, split, distinct


RE_CJK = re.compile(r"[\u4e00-\u9fff]")


def has_cjk(s):
    return bool(RE_CJK.search(s))


def pair_confidence(a, b):
    """判断一条别名对能不能自动采信。

    自动合并只覆盖三类零风险情形：排版变体、中英对译、registry 已登记。
    其余（尤其英文↔英文的缩写）留给人工，因为 [[AI|LLM]] 这种写法在库里
    是「上位概念链接」而不是别名，统计上无法与真别名区分。
    """
    if fold(a) == fold(b):
        return "fold"
    if has_cjk(a) != has_cjk(b):
        return "cjk"
    return "review"


class DSU:
    def __init__(self): self.p = {}
    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]; x = self.p[x]
        return x
    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb: self.p[ra] = rb


def build(verbose=True):
    cx = sqlite3.connect(DB)
    df = dict(cx.execute(
        "SELECT term, COUNT(DISTINCT note_id) FROM mentions WHERE kind IN ('link','tag') GROUP BY term"))
    if verbose:
        print(f"原始 term {len(df)}")

    kinds = {t: classify(t) for t in df}
    live = {t for t, k in kinds.items() if k != "junk"}

    merge_ov, split_ov, distinct_ov = load_yaml_overrides()
    in_merge = {t for grp in merge_ov for t in grp}
    dsu = DSU()

    # 1) 库内别名对：只自动采信零风险的两类，其余进人工清单
    pairs = cx.execute("SELECT a,b,n FROM alias_pairs WHERE n>=? ORDER BY n DESC", (MIN_PAIR,)).fetchall()
    used, review, settled = 0, [], 0
    for a, b, n in pairs:
        if a in split_ov or b in split_ov:
            continue
        if a not in live or b not in live or kinds[a] != kinds[b]:
            continue
        conf = pair_confidence(a, b)
        if conf in ("fold", "cjk"):
            dsu.union(a, b); used += 1
        elif df.get(a, 0) >= 5 and df.get(b, 0) >= 5:
            # 已裁决的对不再列出：写进 distinct 的，或两个写法都已在 merge 组里的
            if frozenset((a, b)) in distinct_ov or (a in in_merge and b in in_merge):
                settled += 1
            else:
                review.append((n, a, b, df.get(a, 0), df.get(b, 0)))
    if verbose:
        print(f"别名对 {len(pairs)} 条 (n>={MIN_PAIR})，自动采信 {used} 条，已裁决 {settled} 条，待人工确认 {len(review)} 条")

    # 2) registry.json
    reg = 0
    if REGISTRY and os.path.exists(REGISTRY):
        try:
            data = json.load(open(REGISTRY, encoding="utf-8")).get("entities", {})
            for canon, v in data.items():
                for al in [canon] + list(v.get("aliases") or []) + ([v.get("ticker")] if v.get("ticker") else []):
                    if al and al in live and canon in live and al != canon:
                        dsu.union(al, canon); reg += 1
        except Exception as e:
            print(f"  registry 读取跳过: {e}")
    if verbose and REGISTRY:
        print(f"外部 registry 贡献 {reg} 条")

    # 3) 大小写折叠
    byfold = collections.defaultdict(list)
    for t in live:
        byfold[fold(t)].append(t)
    fold_n = 0
    for _, group in byfold.items():
        if len(group) > 1:
            base = group[0]
            for g in group[1:]:
                if g not in split_ov and base not in split_ov:
                    dsu.union(base, g); fold_n += 1
    if verbose:
        print(f"大小写/排版折叠 {fold_n} 条")

    # 4) 人工 merge 覆盖（最高优先级）
    for grp in merge_ov:
        for g in grp[1:]:
            if g in live and grp[0] in live:
                dsu.union(grp[0], g)

    comps = collections.defaultdict(list)
    for t in live:
        comps[dsu.find(t)].append(t)

    canon_of, suspicious = {}, []
    for _, members in comps.items():
        if len(members) > MAX_COMP:
            suspicious.append(sorted(members, key=lambda x: -df[x]))
            for m in members:          # 可疑分量整体不合并，各自独立
                canon_of[m] = m
            continue
        best = max(members, key=lambda x: (df[x], -len(x)))
        for m in members:
            canon_of[m] = best
    for t in live:
        canon_of.setdefault(t, t)

    # 人工指定绝对优先：即使所在等价类因为过大被拆开，merge 组内部仍然强制合并
    for grp in merge_ov:
        members = [g for g in grp if g in live]
        if len(members) < 2:
            continue
        head = members[0]
        for m in members:
            canon_of[m] = head
        for t in live:                      # 连带把已经指向组内成员的词一起改指组首
            if canon_of[t] in members:
                canon_of[t] = head

    cx.executescript("""
      CREATE TABLE IF NOT EXISTS terms(term TEXT PRIMARY KEY, canon TEXT, kind TEXT, df INT);
      DELETE FROM terms;""")
    cx.executemany("INSERT INTO terms(term,canon,kind,df) VALUES(?,?,?,?)",
                   [(t, canon_of.get(t, t), kinds[t], df[t]) for t in df if kinds[t] != "junk"])
    cx.executemany("INSERT INTO terms(term,canon,kind,df) VALUES(?,?,?,?)",
                   [(t, t, "junk", df[t]) for t in df if kinds[t] == "junk"])
    cx.commit()

    merged = sum(1 for t in live if canon_of[t] != t)
    ncanon = len({canon_of[t] for t in live})
    print(f"归一完成：{len(live)} 个有效 term → {ncanon} 个规范名（合并掉 {merged}）")
    print(f"分类：" + " ".join(f"{k}={v}" for k, v in
          sorted(collections.Counter(kinds.values()).items(), key=lambda x: -x[1])))
    # 可疑等价类里所有常用写法（>=5 篇）都已进 merge 组或 split 的，视为已裁决，不再列出
    open_sus = [s for s in suspicious if any(df[m] >= 5 and m not in in_merge and m not in split_ov for m in s)]
    if verbose and len(open_sus) < len(suspicious):
        print(f"\n可疑等价类 {len(suspicious)} 个，其中 {len(suspicious) - len(open_sus)} 个已由 aliases.yaml 的 merge / split 裁决")
    if open_sus:
        print(f"\n可疑等价类待裁决 {len(open_sus)} 个（成员 >{MAX_COMP}，已拆开不合并，需在 aliases.yaml 里裁决）")
        for s in open_sus[:6]:
            print("  · " + " | ".join(s[:9]) + (" ..." if len(s) > 9 else ""))
    if not os.path.exists(YAML):
        with open(YAML, "w", encoding="utf-8") as f:
            f.write("# 别名归一的人工覆盖，优先于一切自动推断。改完重跑 `ml.py normalize`。\n"
                    "# merge: 用 | 分隔同一实体的写法，第一个是规范名\n"
                    "# split: 列出不该被合并的写法（从任何等价类里剔除）\n\nmerge:\n"
                    "  # - Acme | Acme Ltd\n\nsplit:\n"
                    "  # - AI\n")
    os.makedirs(DATA, exist_ok=True)
    rv = os.path.join(DATA, "待确认别名.txt")
    with open(rv, "w", encoding="utf-8") as f:
        f.write("# 库里这些写法被 [[A|B]] 连在一起，但无法自动判定是否同一实体。只列尚未裁决的对。\n"
                "# 确认同一实体的，并进 aliases.yaml 的 merge: 组（前面加 \"  - \"，用 | 分隔）。\n"
                "# 判断不同实体的，写进 distinct:（格式 \"  - A | B\"），下次就不再列出；要永久禁止某个写法参与合并，写进 split:。\n"
                "# 列：出现次数 | 写法A(笔记数) | 写法B(笔记数)\n\n")
        for n, a, b, da, db in sorted(review, reverse=True):
            f.write(f"{n:>5} | {a} ({da}) | {b} ({db})\n")
    print(f"待人工确认的别名对写入 {os.path.relpath(rv, ROOT)}（{len(review)} 条，按频次排序）")
    with open(os.path.join(DATA, "suspicious_clusters.txt"), "w", encoding="utf-8") as f:
        for s in open_sus:
            f.write(" | ".join(s) + "\n")
    cx.close()
    return canon_of


if __name__ == "__main__":
    build()
