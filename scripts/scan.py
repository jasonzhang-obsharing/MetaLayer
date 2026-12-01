"""扫描 Obsidian 库，把 wikilink / tag / 日期 / 文件夹写入 SQLite。

只读库内容，不写回库。增量模式按 mtime 跳过未改动的笔记。
"""
import os, re, sqlite3, time, json, sys
from datetime import date

VAULT = os.environ.get("METALAYER_VAULT")
DB = os.path.join(os.environ.get("METALAYER_STRUCTURE_CACHE") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".cache"), "index.sqlite")
SKIP_DIRS = {".git", ".tmp", ".trash", ".obsidian", "node_modules",
             "MetaLayer", "Metalayer", ".scripts", "__pycache__"}

# 图层有自己的 include / exclude glob（config 的 graph.include / graph.exclude，读通用服务器配置）；
# 没有 graph.* 时才退回检索索引的 index.*。优先读服务运行配置（METALAYER_CONFIG），否则读 server/config.yaml
def _load_matcher():
    here = os.path.dirname(os.path.abspath(__file__)); root = os.path.dirname(here)
    sys.path.insert(0, os.path.join(root, "server"))
    import yaml
    from excludes import Matcher
    cfgp = os.environ.get("METALAYER_CONFIG") or os.path.join(root, "server", "config.example.yaml")
    with open(cfgp, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    g = cfg.get("graph") or {}
    idx = cfg.get("index") or {}
    inc = g.get("include") or idx.get("include") or ["**/*.md"]
    exc = g.get("exclude") if g.get("exclude") is not None else (idx.get("exclude") or [])
    return Matcher(inc, exc)


MATCH = _load_matcher()

RE_FM       = re.compile(r"\A---\r?\n(.*?)\r?\n---", re.S)
RE_LINK     = re.compile(r"\[\[([^\]\|#\^]+?)(?:\|([^\]]*?))?\]\]")
RE_CODE     = re.compile(r"```.*?```|`[^`\n]+`", re.S)
RE_TAG      = re.compile(r"(?<![\w&/#])#([A-Za-z一-鿿][\w一-鿿/\-]{1,40})")
RE_D_FULL   = re.compile(r"(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])")
RE_D_MONTH  = re.compile(r"(20\d{2})[-_.]?(0[1-9]|1[0-2])(?!\d)")
RE_FM_DATE  = re.compile(r"^(?:create_time|created|date|publish|发布日期)\s*:\s*['\"]?(20\d{2})[-/](\d{1,2})", re.M | re.I)
RE_FM_TAGS  = re.compile(r"^tags?\s*:\s*(.*?)(?=^\S|\Z)", re.M | re.S)

# 顶层目录名，用于判断 wikilink 目标是否是路径形式
TOPDIRS = set()

SENTIMENT = {"positive": "pos", "negative": "neg", "neutral": "neu",
             "bullish": "pos", "bearish": "neg",
             "看多": "pos", "看空": "neg", "中性": "neu"}
# 视角类 tag：描述“从什么角度看”，而非“看的是什么”
LENS = {"investmentanalysis", "investmentresearch", "valuation", "supplychain",
        "geopolitics", "innovation", "competition", "regulation", "macro",
        "earnings", "strategy", "risk", "moat", "management", "capex",
        "guidance", "thesis", "catalyst", "marketshare", "pricing",
        "投资分析", "估值", "供应链", "地缘政治", "竞争格局", "监管", "宏观"}


def schema(cx):
    cx.executescript("""
    CREATE TABLE IF NOT EXISTS notes(
      id INTEGER PRIMARY KEY, path TEXT UNIQUE, title TEXT, folder TEXT,
      top TEXT, year INT, month INT, mtime REAL, size INT, date_src TEXT);
    CREATE TABLE IF NOT EXISTS mentions(
      note_id INT, term TEXT, kind TEXT, PRIMARY KEY(note_id, term, kind)) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS alias_pairs(a TEXT, b TEXT, n INT, PRIMARY KEY(a,b)) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
    CREATE INDEX IF NOT EXISTS ix_m_term ON mentions(term);
    CREATE INDEX IF NOT EXISTS ix_m_note ON mentions(note_id);
    CREATE INDEX IF NOT EXISTS ix_n_ym ON notes(year, month);
    """)


def clean_target(t):
    """把 wikilink 目标规整成概念名：剥路径前缀、去扩展名、压空白。"""
    t = t.strip()
    if not t:
        return ""
    if "/" in t:
        head = t.split("/", 1)[0]
        if head in TOPDIRS:           # 只有确认是库内路径才剥，避免误伤 P/E 这类名字
            t = t.rsplit("/", 1)[-1]
    if t.lower().endswith((".md", ".png", ".jpg", ".jpeg", ".pdf", ".webp", ".gif", ".canvas")):
        t = t.rsplit(".", 1)[0]
    return re.sub(r"\s+", " ", t).strip(" .,;:·")


def note_date(path, head):
    base = os.path.basename(path)
    this_year = date.today().year
    for m in list(RE_D_FULL.finditer(base)) + list(RE_D_MONTH.finditer(base)):
        y, mo = int(m.group(1)), int(m.group(2))
        if 2000 <= y <= this_year + 1:
            return y, mo, "filename"
    m = RE_FM_DATE.search(head)
    if m:
        mo = int(m.group(2))
        if 1 <= mo <= 12:
            return int(m.group(1)), mo, "frontmatter"
    t = date.fromtimestamp(os.path.getmtime(path))
    return t.year, t.month, "mtime"


def parse_tags_block(block):
    out = []
    for line in block.splitlines():
        line = line.strip()
        if line.startswith("- "):
            out.append(line[2:].strip())
        elif line.startswith("[") and line.endswith("]"):
            out += [x.strip(" '\"") for x in line[1:-1].split(",")]
        elif line and ":" not in line:
            out += [x.strip() for x in re.split(r"[,\s]+", line)]
        elif line.startswith("tags:") or line.startswith("tag:"):
            rest = line.split(":", 1)[1].strip()
            if rest and not rest.startswith("["):
                out += [x.strip() for x in re.split(r"[,\s]+", rest)]
            elif rest.startswith("["):
                out += [x.strip(" '\"") for x in rest[1:-1].split(",")]
    return [t.strip(" '\"").lstrip("#").strip() for t in out if t and t.strip(" '\"-#")]


def classify_tag(tag):
    low = tag.lower().strip()
    if low in SENTIMENT:
        return "sent", SENTIMENT[low]
    if low in LENS:
        return "lens", tag
    return "tag", tag


def scan(full=False, verbose=True):
    global TOPDIRS
    if not VAULT or not os.path.isdir(VAULT):
        raise ValueError("Set METALAYER_VAULT to an existing vault directory")
    TOPDIRS = {d for d in os.listdir(VAULT)
               if os.path.isdir(os.path.join(VAULT, d)) and not d.startswith(".")}
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    cx = sqlite3.connect(DB)
    schema(cx)
    if full:
        cx.executescript("DELETE FROM notes; DELETE FROM mentions; DELETE FROM alias_pairs;")
    known = dict(cx.execute("SELECT path, mtime FROM notes").fetchall())

    t0 = time.time()
    seen, changed, aliases = set(), 0, {}
    for root, dirs, files in os.walk(VAULT):
        rel_root = os.path.relpath(root, VAULT).replace(os.sep, "/"); rel_root = "" if rel_root == "." else rel_root + "/"
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")
                   and (MATCH is None or MATCH.allowed(f"{rel_root}{d}/probe.md") or MATCH.allowed(f"{rel_root}{d}/sub/probe.md"))]
        for f in files:
            if not f.endswith(".md"):
                continue
            ap = os.path.join(root, f)
            rp = os.path.relpath(ap, VAULT)
            if MATCH is not None and not MATCH.allowed(rp.replace(os.sep, "/")):
                continue
            seen.add(rp)
            try:
                mt = os.path.getmtime(ap)
            except OSError:
                continue
            if not full and rp in known and abs(known[rp] - mt) < 1e-6:
                continue
            changed += 1
            try:
                s = open(ap, encoding="utf-8", errors="ignore").read()
            except OSError:
                continue

            fm = RE_FM.match(s)
            head = fm.group(1) if fm else s[:1500]
            body = s[fm.end():] if fm else s
            y, mo, dsrc = note_date(ap, head)
            folder = os.path.dirname(rp)
            top = folder.split(os.sep)[0] if folder else ""

            cur = cx.execute(
                "INSERT INTO notes(path,title,folder,top,year,month,mtime,size,date_src) "
                "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET "
                "title=excluded.title,folder=excluded.folder,top=excluded.top,year=excluded.year,"
                "month=excluded.month,mtime=excluded.mtime,size=excluded.size,date_src=excluded.date_src",
                (rp, f[:-3], folder, top, y, mo, mt, len(s), dsrc))
            nid = cx.execute("SELECT id FROM notes WHERE path=?", (rp,)).fetchone()[0]
            cx.execute("DELETE FROM mentions WHERE note_id=?", (nid,))

            terms = set()
            for tgt, disp in RE_LINK.findall(s):
                a = clean_target(tgt)
                if not a:
                    continue
                terms.add(("link", a))
                if disp:
                    b = clean_target(disp)
                    if b and b.lower() != a.lower() and len(b) < 60 and len(a) < 120:
                        aliases[(a, b)] = aliases.get((a, b), 0) + 1

            nocode = RE_CODE.sub(" ", body)
            for tg in set(RE_TAG.findall(nocode)):
                kind, val = classify_tag(tg)
                terms.add((kind, val))
            if fm:
                mt_ = RE_FM_TAGS.search(head)
                if mt_:
                    for tg in parse_tags_block(mt_.group(0)):
                        kind, val = classify_tag(tg)
                        terms.add((kind, val))

            cx.executemany("INSERT OR IGNORE INTO mentions(note_id,term,kind) VALUES(?,?,?)",
                           [(nid, v, k) for k, v in terms])
            if verbose and changed % 3000 == 0:
                print(f"  ...{changed} 篇 ({time.time()-t0:.0f}s)", flush=True)

    gone = set(known) - seen
    for p in gone:
        nid = cx.execute("SELECT id FROM notes WHERE path=?", (p,)).fetchone()
        if nid:
            cx.execute("DELETE FROM mentions WHERE note_id=?", (nid[0],))
            cx.execute("DELETE FROM notes WHERE id=?", (nid[0],))

    if aliases:
        for (a, b), n in aliases.items():
            cx.execute("INSERT INTO alias_pairs(a,b,n) VALUES(?,?,?) "
                       "ON CONFLICT(a,b) DO UPDATE SET n=CASE WHEN ?=1 THEN excluded.n ELSE alias_pairs.n+excluded.n END",
                       (a, b, n, 1 if full else 0))
    cx.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('scanned_at',?)",
               (time.strftime("%Y-%m-%d %H:%M"),))
    cx.commit()
    tot = cx.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
    men = cx.execute("SELECT COUNT(*) FROM mentions").fetchone()[0]
    print(f"扫描完成 {time.time()-t0:.0f}s | 排除规则 {'config' if MATCH else '内置'} | 笔记 {tot} | 本次更新 {changed} | 移除 {len(gone)} | "
          f"提及 {men} | 别名对 {cx.execute('SELECT COUNT(*) FROM alias_pairs').fetchone()[0]}")
    cx.close()


if __name__ == "__main__":
    scan(full="--full" in sys.argv)
