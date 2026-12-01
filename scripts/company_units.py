"""公司维度的文本解析：公司主页的小节与链接、日更笔记按文章拆分、可粘贴的标题链接、按文章判断来源、文件名日期。

只读库内容，不写回库。全部确定性计算，不调用模型。
"""
import os
import re

from sources import classify

RE_HEAD = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*$", re.M)
RE_FM = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*\r?\n?", re.S)
RE_CODE = re.compile(r"```.*?```", re.S)
RE_D_FULL = re.compile(r"(?<!\d)(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?!\d)")
RE_D_MONTH = re.compile(r"(?<!\d)(20\d{2})[-_.]?(0[1-9]|1[0-2])(?!\d)")
RE_DAILY_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RE_OTHERS = re.compile(r"^\+{3}\s*Others\b", re.I)
RE_MD_LINK = re.compile(r"\[([^\[\]]*?)\]\((https?:[^)\s]+)\)")
RE_URL = re.compile(r"https?:\s?//([^/\s)]+)")
RE_RETURN_LINE = re.compile(r"^.*\breturn\s*:.*$", re.I | re.M)
RE_FILING = re.compile(r"^\d{10}-\d{2}-\d{6}$|\.pdf$|^https?\s?//", re.I)
RE_SENTENCE_END = re.compile(r"(?<=[。！？!?])\s*|(?<=[^A-Z\d\s]\.)\s+")      # 句号前是大写字母（人名缩写）或数字（小数）时不算句末
RE_SELLSIDE_NAME = re.compile(r"sell[ -]?side", re.I)

MIN_DIGEST_CHARS = 300        # “# 日期” 下的内容超过这个长度才算一条当日要点
MIN_BODY_CHARS = 200          # 文章标题只是链接且正文短于这个长度时，条目改指被链笔记
MAX_SECTION_CHARS = 48        # 主页里比这更长的标题当作粘贴进来的正文标题，不当小节

# 网址域名 → 来源类型；只列库里常见的，其余按“独立媒体”
DOMAIN_SOURCES = {"primary": ("sec.gov",), "arxiv": ("arxiv.org",)}


def strip_frontmatter(text):
    m = RE_FM.match(text)
    return (text[m.end():], m.end()) if m else (text, 0)


def note_date(path):
    """文件名里的材料日期。返回 (YYYYMMDD 或 None, YYYYMM 或 None)；只认文件名与所在日期目录，不看修改时间。"""
    base = os.path.basename(path)
    if base.endswith(".md"):
        base = base[:-3]
    hits = RE_D_FULL.findall(base)
    if hits:
        y, m, d = hits[-1]
        return int(y + m + d), int(y + m)
    parent = os.path.basename(os.path.dirname(path))
    m = RE_D_FULL.fullmatch(parent)
    if m:
        return int("".join(m.groups())), int(m.group(1) + m.group(2))
    hits = RE_D_MONTH.findall(base)
    if hits:
        y, m = hits[-1]
        return None, int(y + m)
    return None, None


def is_daily(path):
    base = os.path.basename(path)
    return bool(RE_DAILY_NAME.fullmatch(base[:-3] if base.endswith(".md") else base))


# ---------- wikilink ----------
def find_wikilinks(text):
    """返回 [(起, 止, 内文)]。标题链接里常嵌着 [标题](网址)，所以按括号深度找配对的 ]]。"""
    out, i, n = [], 0, len(text)
    while True:
        a = text.find("[[", i)
        if a < 0:
            return out
        depth, j, end = 0, a + 2, -1
        while j < n:
            ch = text[j]
            if ch == "\n":
                break
            if ch == "[":
                depth += 1
            elif ch == "]":
                if depth > 0:
                    depth -= 1
                elif j + 1 < n and text[j + 1] == "]":
                    end = j
                    break
            j += 1
        if end < 0:                                   # 括号不配对时退回最近的 ]]
            end = text.find("]]", a + 2)
            if end < 0 or "\n" in text[a:end]:
                i = a + 2
                continue
        out.append((a, end + 2, text[a + 2:end]))
        i = end + 2


def split_target(inner):
    """[[目标#标题|显示名]] → (笔记, 标题或块引用, 显示名)。显示名取最后一个不在括号里的 |。"""
    depth, bar = 0, -1
    for k, ch in enumerate(inner):
        if ch in "[(":
            depth += 1
        elif ch in "])":
            depth = max(0, depth - 1)
        elif ch == "|" and depth == 0:
            bar = k
    target, alias = (inner[:bar], inner[bar + 1:].strip()) if bar >= 0 else (inner, None)
    note, _, anchor = target.partition("#")
    return note.strip(), (anchor.strip() or None), (alias or None)


class NoteIndex:
    """按路径与文件名解析 wikilink 的目标。paths 是库内相对路径（含 .md）。"""
    def __init__(self, paths):
        self.paths = set(paths)
        self.by_name = {}
        for p in self.paths:
            base = os.path.basename(p)
            self.by_name.setdefault((base[:-3] if base.endswith(".md") else base).lower(), []).append(p)

    def resolve(self, note, near=None):
        if not note:
            return None
        note = note.strip().lstrip("/")
        cand = note if note.lower().endswith(".md") else note + ".md"
        if cand in self.paths:
            return cand
        if note in self.paths:
            return note
        name = os.path.basename(note)
        name = name[:-3] if name.lower().endswith(".md") else name
        hits = self.by_name.get(name.lower())
        if not hits:
            return None
        if near:
            inside = [p for p in hits if p.startswith(near.rstrip("/") + "/")]
            if inside:
                return sorted(inside, key=len)[0]
        return sorted(hits, key=lambda p: (len(p), p))[0]


# ---------- 公司主页 ----------
def parse_homepage(text, home_path=None, index=None):
    """主页的小节与小节里手工挂的链接。

    结构性标题 = 文字不是链接的标题（TOC 除外）；链接标题 = 标题文字以 [[ 开头。链接标题的层级没有含义，
    一律归到它上方最近的结构性标题下。返回 {"sections": [{"path": [...], "level": n, "line": n, "links": [...]}], "links": n}。
    每条链接：{"note": 目标写法, "anchor": 标题或块引用, "alias": 显示名, "path": 解析到的库内路径或 None, "line": 行号}。
    """
    body, offset = strip_frontmatter(text)
    body = RE_CODE.sub(lambda m: "\n" * m.group(0).count("\n"), body)
    base_line = text[:offset].count("\n")
    near = os.path.dirname(home_path) if home_path else None
    sections, stack, current, total = [], [], None, 0
    for m in RE_HEAD.finditer(body):
        level, txt = len(m.group(1)), m.group(2).strip()
        line = base_line + body.count("\n", 0, m.start()) + 1
        probe = txt.lstrip("!").lstrip()
        if probe.startswith("[["):
            links = find_wikilinks(txt)
            if links and current is not None:
                for _, _, inner in links:
                    if inner.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
                        continue
                    note, anchor, alias = split_target(inner)
                    path = index.resolve(note, near) if index is not None else None
                    current["links"].append({"note": note, "anchor": anchor, "alias": alias, "path": path, "line": line})
                    total += 1
            continue
        if txt.upper() == "TOC" or not txt:
            continue
        if len(txt) > MAX_SECTION_CHARS or "](" in txt or "http" in txt.lower():
            continue                                  # 粘贴进主页的文章标题，不是小节；其后的链接仍归上一个小节
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, txt))
        current = {"path": [t for _, t in stack], "level": level, "line": line, "links": []}
        sections.append(current)
    return {"sections": sections, "links": total}


# ---------- 日更按文章拆分 ----------
def heading_title(txt):
    """文章标题的显示文字：[标题](网址) 取标题；[[笔记]] 取笔记名；其余原样。"""
    t = txt.strip().strip("*").strip()
    links = find_wikilinks(t)
    if links and links[0][0] == 0:
        note, _, alias = split_target(links[0][2])
        return alias or os.path.basename(note)
    m = RE_MD_LINK.match(t)
    if m and m.group(1).strip():
        return m.group(1).strip()
    return re.sub(r"\s+#[\w/\-一-鿿]+", "", t).strip() or t


RE_ANCHOR_LINK = re.compile(r"^\[(.+?)\]\(https?\s?//.*$")


def anchor_title(anchor):
    """链接里 # 后面那段文字的显示标题。Obsidian 把标题里的冒号换成了空格，所以 [标题](https //…) 要单独认。"""
    t = anchor.strip()
    m = RE_ANCHOR_LINK.match(t)
    if m and m.group(1).strip():
        return m.group(1).strip()
    return heading_title(t)


def split_daily(text):
    """把一篇日更拆成条目。返回 [{"kind", "heading", "title", "level", "start", "end", "target"}]，偏移相对全文。

    kind：article = “# +++ Others” 下的一篇文章（每个 H2 一条）；digest = “# 日期” 下被提上来的当日要点；
    whole = 没有 “+++ Others” 的整篇；pointer = 标题只是 [[笔记]] 且正文很短，条目改指被链笔记（target 是链接写法）。
    """
    body, offset = strip_frontmatter(text)
    heads = [(m.start() + offset, m.end() + offset, len(m.group(1)), m.group(2).strip()) for m in RE_HEAD.finditer(body)]
    h1 = [h for h in heads if h[2] == 1]
    others = next((h for h in h1 if RE_OTHERS.match(h[3])), None)
    end_all = len(text)
    out = []
    if others is None:
        if len(body.strip()) >= MIN_BODY_CHARS:
            out.append({"kind": "whole", "heading": None, "title": None, "level": 0, "start": offset, "end": end_all, "target": None})
        return out
    # 当日要点：+++ Others 之前、日期 H1 之下
    date_h1 = next((h for h in h1 if h[0] < others[0] and h[3].upper() != "TOC"), None)
    if date_h1 is not None:
        seg = text[date_h1[1]:others[0]]
        content = RE_RETURN_LINE.sub("", seg)
        content = re.sub(r"^#\w+\s*$", "", content, flags=re.M).strip()
        if len(content) >= MIN_DIGEST_CHARS:
            out.append({"kind": "digest", "heading": date_h1[3], "title": "当日要点", "level": 1,
                        "start": date_h1[0], "end": others[0], "target": None})
    nxt_h1 = next((h[0] for h in h1 if h[0] > others[0]), end_all)
    h2 = [h for h in heads if h[2] == 2 and others[0] < h[0] < nxt_h1]
    for k, h in enumerate(h2):
        end = h2[k + 1][0] if k + 1 < len(h2) else nxt_h1
        body_chars = len(text[h[1]:end].strip())
        links = find_wikilinks(h[3])
        target = None
        kind = "article"
        if links and links[0][0] == 0 and body_chars < MIN_BODY_CHARS:
            kind, target = "pointer", split_target(links[0][2])[0]
        title = heading_title(h[3])
        if RE_FILING.search(title):                     # 标题是 SEC 编号、pdf 名或网址时，用 Key Logic 的首句
            first = key_logic_sentence(text[h[1]:end])
            if first:
                title = first
        out.append({"kind": kind, "heading": h[3], "title": title, "level": 2, "start": h[0], "end": end, "target": target})
    return out


def key_logic_sentence(segment, limit=60):
    m = re.search(r"^#{2,6}\s*\**Key Logic\**.*?$\s*(.+?)$", segment, re.M | re.I)
    if not m:
        return None
    line = re.sub(r"\[\[([^\]\|]+\|)?([^\]]+)\]\]", r"\2", m.group(1))
    line = re.sub(r"==|\*\*", "", line).strip()
    first = RE_SENTENCE_END.split(line, maxsplit=1)[0].strip()
    return (first[:limit] + "…") if len(first) > limit else first or None


# ---------- 可粘贴的链接 ----------
def obsidian_anchor(heading):
    """Obsidian 链接到标题时的写法：去掉 [[ ]]，把 | : # ^ 换成空格，并压缩空白。"""
    t = heading.replace("[[", "").replace("]]", "")
    t = re.sub(r"[|:#^]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def wikilink(path, heading=None, alias=None):
    target = path[:-3] if path.endswith(".md") else path
    out = target + ("#" + obsidian_anchor(heading) if heading else "")
    return "[[" + out + ("|" + alias if alias else "") + "]]"


def homepage_line(path, heading=None, level=4):
    """主页里一条链接的写法：#### [[路径#标题|日期]]；独立笔记只写笔记名。"""
    day, _ = note_date(path)
    if heading:
        alias = f"{str(day)[:4]}-{str(day)[4:6]}-{str(day)[6:]}" if day and is_daily(path) else None
        return "#" * level + " " + wikilink(path, heading, alias)
    base = os.path.basename(path)
    return "#" * level + " [[" + (base[:-3] if base.endswith(".md") else base) + "]]"


# ---------- 来源：按文章判断 ----------
def domain_source(url):
    m = RE_URL.search(url or "")
    if not m:
        return None
    host = m.group(1).lower()
    for kind, domains in DOMAIN_SOURCES.items():
        for d in domains:
            if (d.endswith(".") and host.startswith(d)) or host == d or host.endswith("." + d):
                return kind
    return "indep"


def path_source(path):
    """公司目录里按路径能确定的来源；确定不了返回 None。"""
    p = "/" + path.lower()
    if RE_SELLSIDE_NAME.search(os.path.basename(path)):          # 财报目录里汇总卖方观点的笔记
        return "sellside"
    if "/official/" in p:
        return "primary"
    if re.search(r"/(10-k|10-q|20-f|annual reports?|agm|investor day|cmd)(/|$)", p) or re.search(r"/\d{4} (cmd|investor day)/", p):
        return "primary"
    if re.search(r"/experts? ?(say|says|calls?)/|/expert ?calls?/", p):
        return "expert"
    return None


def classify_unit(path, heading=None):
    """一个条目的来源类型。独立笔记先看文件名前缀，再看目录；日更里的文章看它的标题指向哪里。"""
    if heading:
        links = find_wikilinks(heading)
        if links and links[0][0] == 0:
            note = split_target(links[0][2])[0]
            kind = classify(os.path.basename(note) + ("" if note.lower().endswith(".md") else ".md"))
            if kind not in ("unknown", "update", "diary"):
                return kind
        m = RE_MD_LINK.search(heading) or re.search(r"\((https?\s?//[^)\s]+)", heading)
        if m:
            return domain_source(m.group(m.lastindex))
        if RE_URL.search(heading):
            return domain_source(heading)
        kind = classify(heading_title(heading) + ".md")
        if kind not in ("unknown", "update", "diary"):
            return kind
        return "update"
    kind = classify(path)
    if kind in ("unknown", "update"):
        return path_source(path) or kind
    return kind
