"""Classify note sources by generic filename prefixes such as "Interview - …"."""
import re

SELLSIDE = {"sellside", "sell-side", "broker"}
PRIMARY = {"primary", "filing", "earnings call", "press release", "official"}
EXPERT = {"interview", "expert", "expert call"}
INDEP = {"media", "article", "podcast", "blog"}
INTERNAL = {"internal", "memo"}
ARXIV = {"arxiv", "paper"}
SRC_CN = {"sellside": "卖方", "primary": "一手", "expert": "专家", "indep": "独立媒体", "internal": "内部", "update": "日更",
          "diary": "日记", "arxiv": "论文", "unknown": "未识别"}
LENS_CN = {"investmentanalysis": "投资分析", "investmentresearch": "投资分析", "valuation": "估值", "supplychain": "供应链",
           "geopolitics": "地缘政治", "innovation": "创新", "competition": "竞争", "regulation": "监管", "macro": "宏观",
           "earnings": "业绩", "strategy": "战略", "risk": "风险", "moat": "护城河", "management": "管理层", "capex": "资本开支",
           "guidance": "指引", "thesis": "论点", "catalyst": "催化剂", "marketshare": "份额", "pricing": "定价",
           "投资分析": "投资分析", "估值": "估值", "供应链": "供应链", "地缘政治": "地缘政治", "竞争格局": "竞争", "监管": "监管", "宏观": "宏观"}

RE_DATEONLY = re.compile(r"^[\d\-_. ]+$|^\d{4}-?W\d{1,2}$|^\d{6,8}[-_ ]?(weekly|daily|digest|周报|日报)$", re.I)


# 材料日期：文件名与 frontmatter 可信；只靠修改时间推出的日期（date_src="mtime"）不进任何按季度、月份的统计。
# 库内整理（移动、改链接）会批量改动文件时间，修改时间不代表材料发生的时间。旧库没有 date_src 列时视为可信。
def date_known(year, month, date_src):
    return bool(year and month) and date_src != "mtime"


def quarter_of(year, month, date_src):
    """可信材料日期所在季度，形如 2026Q3；日期不可信或缺失时返回空串。"""
    return f"{year}Q{(month - 1) // 3 + 1}" if date_known(year, month, date_src) else ""


def classify(path):
    """返回 sellside / primary / expert / indep / arxiv / internal / update / diary / unknown"""
    fn = path.rsplit("/", 1)[-1]
    if fn.endswith(".md"):
        fn = fn[:-3]
    if RE_DATEONLY.fullmatch(fn):
        # 公司文件夹里按日期命名的是 daily update，不是日记
        return "update" if re.search(r"(?:^|/)Updates?/", path) else "diary"
    if " - " not in fn:
        return "unknown"
    pre = fn.split(" - ", 1)[0].strip().lower()
    if pre in SELLSIDE: return "sellside"
    if pre in ARXIV or pre.startswith("arxiv"): return "arxiv"
    if pre in PRIMARY: return "primary"
    if pre in EXPERT: return "expert"
    if pre in INDEP: return "indep"
    if pre in INTERNAL: return "internal"
    if re.match(r"^(sec|form)\s?\d", pre) or re.search(r"10-?k|10-?q|8-?k|20-?f|s-?1", pre): return "primary"
    return "unknown"
