"""材料日期：文件名 → frontmatter → 修改时间。索引器写入 notes.doc_date 与来源 doc_date_src，搜索按它过滤，关系层按它排事件。

文件名里的年月日优先级最高；其次 frontmatter 的日期字段。都没有时记下修改时间并标 mtime，
只作展示；日期过滤、timeline、事件包与更新链只认文件名与 frontmatter（TRUSTED），因为库内整理会批量改动文件时间。
日期一律是 ISO 字符串（YYYY-MM-DD），字符串比较即时间比较；只有年月的取当月 1 日。
"""
import calendar
import time
import os
import re
from datetime import date, datetime, timezone

RE_FULL = re.compile(r"(?<!\d)(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?!\d)")
RE_MONTH = re.compile(r"(?<!\d)(20\d{2})[-_.]?(0[1-9]|1[0-2])(?!\d)")
RE_FM = re.compile(r"\A---\r?\n(.*?)\r?\n---", re.S)
RE_FM_DATE = re.compile(r"^(?:create_time|created|date|publish|published|发布日期|日期)\s*:\s*['\"]?(20\d{2})[-/.](\d{1,2})(?:[-/.](\d{1,2}))?", re.M | re.I)
SOURCES = ("filename", "filename_month", "frontmatter", "frontmatter_month", "mtime")
TRUSTED = ("filename", "filename_month", "frontmatter", "frontmatter_month")     # mtime 不是材料日期，事件包与更新链不用它


def _iso(y, m, d):
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def material_date(path, text=None, mtime=None, today=None):
    """返回 (iso_date, source)。source ∈ SOURCES；没有任何依据且不给 mtime 时返回 (None, None)。"""
    base = os.path.basename(path or "")
    this_year = (today or date.today()).year
    for m in RE_FULL.finditer(base):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        iso = _iso(y, mo, d) if 2000 <= y <= this_year + 1 else None
        if iso:
            return iso, "filename"
    for m in RE_MONTH.finditer(base):
        y, mo = int(m.group(1)), int(m.group(2))
        if 2000 <= y <= this_year + 1:
            return f"{y:04d}-{mo:02d}-01", "filename_month"
    fm = RE_FM.match(text or "")
    if fm:
        m = RE_FM_DATE.search(fm.group(1))
        if m:
            y, mo = int(m.group(1)), int(m.group(2))
            d = int(m.group(3)) if m.group(3) else None
            if 2000 <= y <= this_year + 1 and 1 <= mo <= 12:
                iso = _iso(y, mo, d) if d else None
                if iso:
                    return iso, "frontmatter"
                return f"{y:04d}-{mo:02d}-01", "frontmatter_month"
    if mtime is None:
        return None, None
    return datetime.fromtimestamp(float(mtime), tz=timezone.utc).strftime("%Y-%m-%d"), "mtime"


def is_trusted(source):
    return source in TRUSTED


def parse_material_bounds(after=None, before=None):
    """材料日期区间：YYYY-MM-DD 或 YYYY-MM。下界含起始日；上界含截止日，月份形式取整月。返回可直接字符串比较的 (lo, hi)。"""
    def one(value, upper):
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            raise ValueError("material date must be YYYY-MM-DD or YYYY-MM")
        if re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", value):
            y, m = int(value[:4]), int(value[5:7])
            return f"{y:04d}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}" if upper else f"{y:04d}-{m:02d}-01"
        try:
            parsed = datetime.strptime(value, "%Y-%m-%d")
            if parsed.strftime("%Y-%m-%d") != value:
                raise ValueError()
        except ValueError:
            raise ValueError(f"invalid material date {value!r}; expected YYYY-MM-DD or YYYY-MM") from None
        return value
    lo, hi = one(after, False), one(before, True)
    if lo is not None and hi is not None and lo > hi:
        raise ValueError("date_after must not be later than date_before")
    return lo, hi


TIMELINE_DEFAULT_PERIODS = {"quarter": 8, "month": 12, "year": 6}
TIMELINE_MAX_PERIODS = 36


def period_buckets(window="quarter", lo=None, hi=None, today=None):
    """把材料日期区间切成连续的时间桶：[(标签, 下限, 上限)]，升序、两端都含、首尾按 lo/hi 截断。

    lo / hi 是 parse_material_bounds 的输出（可为 None）。不给 hi 时截到今天；不给 lo 时往前取默认期数
    （8 个季度 / 12 个月 / 6 年）。超过 36 个桶时报错，让调用方换更粗的窗口或收窄范围。"""
    if window not in TIMELINE_DEFAULT_PERIODS:
        raise ValueError("window must be quarter, month or year")
    step = {"quarter": 3, "month": 1, "year": 12}[window]
    today = today or time.strftime("%Y-%m-%d", time.gmtime())
    hi = hi or today

    def start_index(iso):                                   # 以“月序号”表示所在桶的起点
        y, m = int(iso[:4]), int(iso[5:7])
        months = y * 12 + (m - 1)
        return months - months % step if window != "year" else y * 12

    end = start_index(hi)
    begin = start_index(lo) if lo else end - step * (TIMELINE_DEFAULT_PERIODS[window] - 1)
    if begin > end:
        raise ValueError("date_after must not be later than date_before")
    count = (end - begin) // step + 1
    if count > TIMELINE_MAX_PERIODS:
        raise ValueError(f"{count} periods exceed the limit of {TIMELINE_MAX_PERIODS}; use a coarser window or a narrower range")
    out = []
    for k in range(count):
        first = begin + k * step
        y, m = divmod(first, 12)
        last_y, last_m = divmod(first + step - 1, 12)
        a = f"{y:04d}-{m + 1:02d}-01"
        b = f"{last_y:04d}-{last_m + 1:02d}-{calendar.monthrange(last_y, last_m + 1)[1]:02d}"
        label = f"{y}Q{m // 3 + 1}" if window == "quarter" else f"{y}-{m + 1:02d}" if window == "month" else str(y)
        out.append((label, max(a, lo) if lo else a, min(b, hi)))
    return out
