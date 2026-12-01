"""MCP Streamable HTTP 端点：POST /mcp 收 JSON-RPC，回 application/json。GET 不提供 SSE 流（405）。

工具集镜像 Miyo 的 search / read_file / list_files，再加 MetaLayer 的 related（扩散网与语义路径）、evolve、audit、relations，
以及结构层的 brief / neighbors / clusters / cluster。结构层 v2 第一批（2026-09-18）：search 按材料日期与簇过滤、related 逐跳展开
与 Canvas、evolve v2、新增 relations。默认搜索排序不变；服务端只读库，Canvas 文本由调用方保存。
"""
import os, sys, json, uuid, subprocess, time, threading, collections
from datetime import datetime, timezone, timedelta
from version import ENGINE_VERSION, SERVER_VERSION
from doc_date import parse_material_bounds


def parse_date_bounds(after=None, before=None):
    """UTC calendar dates: inclusive lower bound, exclusive next-day upper bound."""
    def parse(value, upper=False):
        if value is None or value == "": return None
        if not isinstance(value, str): raise ValueError("mtime must be YYYY-MM-DD")
        try:
            d = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            if d.strftime("%Y-%m-%d") != value: raise ValueError()
            return (d + timedelta(days=1) if upper else d).timestamp()
        except (ValueError, OverflowError):
            raise ValueError(f"invalid date {value!r}; expected YYYY-MM-DD") from None
    lo, hi = parse(after), parse(before, True)
    if lo is not None and hi is not None and lo >= hi:
        raise ValueError("mtime_after must not be later than mtime_before")
    return lo, hi


def line_page(text, offset=None, limit=None):
    """Zero-based line offset; omitted pagination returns the exact full text."""
    if offset is None and limit is None: return text
    off = int(offset or 0)
    lim = None if limit is None else int(limit)
    if off < 0 or (lim is not None and lim < 0): raise ValueError("offset/limit must be nonnegative")
    return "".join(text.splitlines(keepends=True)[off:None if lim is None else off + lim])

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)
from structure_api import TOOLS as STRUCTURE_TOOLS
PROTO = "2025-03-26"
CANVAS_DIR = "Canvases"
_REF = {"type": "string", "description": "完整簇引用 structure_revision:id，从 clusters 返回值复制"}
_MDATE = {"type": "string", "description": "材料日期 YYYY-MM-DD 或 YYYY-MM（含）；材料日期取自文件名，其次 frontmatter；只有修改时间的笔记在设了日期区间时不入选"}

# 连接时下发给客户端的工具选择说明：只讲本服务内部按什么问题选什么工具，不涉及库内规则与其他工具
INSTRUCTIONS = ("MetaLayer 按问题选工具。单点事实：search（完整自然语言问句，另行并行精确字符串检索）。这件事怎么一步步变化、要各时期证据：timeline。写综述、证据要覆盖不同子主题：search 的 mode=survey。某段时期的材料：search 加 date_after / date_before。库里有多少材料、从哪读起：brief；有哪些主题：clusters / cluster（view=semantic 看按正文意思分的主题）。概念或主题和什么有关：neighbors；两个主题之间的关系与走势：relations 的 cluster_id / rising / summaries。一篇笔记的同一事件材料、同系列前后篇、后一篇比前一篇多了什么：relations 的 path。从一篇笔记向外扩展或找两篇之间的联系：related。关注度、语气、供需、确定性随时间的走势及维度之间是否同向：evolve。一家公司的某个侧面该先读什么、最近的新材料、语义维度怎么变、和别的公司比处在什么位置，某一期各家公司在一条维度上的排行：company。哪些概念正在升温：audit 的 hot。某一期哪些概念、簇、视角、目录在一条维度上最靠两端，日记类目录里哪一天、哪一周、哪个月最靠前：rank。来源结构、研究缺口、疑似错放、近重复：audit。结构统计、语义维度走势与模型写的关系概括只作线索，结论回到正文核对。")

TOOLS = [
  {"name": "search", "description": "库内 hybrid 检索（Voyage context-4 语义 + ripgrep 关键词，按篇聚合，命中段扩展到标题 section）。query 用完整自然语言问句。返回路径、分数、材料日期、所属簇、chunk 文本。",
   "inputSchema": {"type": "object", "properties": {
       "query": {"type": "string"}, "limit": {"type": "integer", "default": 10},
       "path": {"type": "string", "description": "只搜这个子目录（库内相对路径前缀）"},
       "mtime_after": {"type": "string", "description": "只要这个日期之后改动的笔记，YYYY-MM-DD"},
       "mtime_before": {"type": "string", "description": "截至此UTC日期（含当天），YYYY-MM-DD"},
       "date_after": {**_MDATE, "description": "材料日期下限（含），YYYY-MM-DD 或 YYYY-MM；材料日期取自文件名，其次 frontmatter；只有修改时间的笔记在设了日期区间时不入选"},
       "date_before": {**_MDATE, "description": "材料日期上限（含当天或整月）"},
       "cluster_id": {**_REF, "description": "只搜该簇的笔记：链接簇（按概念份额分组）或语义簇（引用 sN / sN/M，从 clusters(view=semantic) 复制）"},
       "company": {"type": "string", "description": "只在这家公司的材料里搜：公司名、代码或中文名"},
       "company_scope": {"type": "string", "enum": ["folder", "core", "all"], "default": "all", "description": "company 的范围：folder 公司目录内 / core 加上别处以它为主题的笔记 / all 再加上提到它的笔记"},
       "variants": {"type": "array", "items": {"type": "string"}, "maxItems": 2},
       "exclude_paths": {"type": "array", "items": {"type": "string"}, "description": "排除精确笔记路径"},
       "seen_chunk_ids": {"type": "array", "items": {"type": "string"}},
       "graph": {"type": "boolean", "description": "实验性图谱辅助召回，默认按配置"},
       "max_chars": {"type": "integer", "minimum": 1000, "maximum": 100000, "description": "总返回正文字符预算"},
       "format": {"type": "string", "enum": ["text", "json"], "default": "text"},
       "per_note": {"type": "integer", "default": 1, "description": "每篇最多返回几段"},
       "granularity": {"type": "string", "enum": ["block", "chunk", "section"], "description": "返回粒度，默认 section（带上下文）；要密一点用 block"},
       "rerank": {"type": "boolean", "description": "是否用 Voyage rerank 重排，默认按 config（MCP 侧开）"},
       "mode": {"type": "string", "enum": ["default", "survey"], "default": "default", "description": "survey = 综述取证：先取 4 倍候选，再按语义子簇轮流取，保证结果覆盖不同子主题；默认模式的排序不变"}}, "required": ["query"]}},
  {"name": "read_file", "description": "读一篇笔记全文（库内相对路径，可带或不带文件夹前缀）。",
   "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "offset": {"type": "integer", "minimum": 0, "description": "从第几行开始（0起）"}, "limit": {"type": "integer", "minimum": 0, "description": "最多返回行数"}}, "required": ["path"]}},
  {"name": "list_files", "description": "按标题片段 / 路径前缀 / 修改时间列出已索引笔记。",
   "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}, "path": {"type": "string"},
       "mtime_after": {"type": "string"}, "mtime_before": {"type": "string"}, "limit": {"type": "integer", "default": 50}}}},
  {"name": "related", "description": "和某篇笔记语义最近的其他笔记。hops=1 是单点近邻列表；hops=2/3 逐跳展开成扩散网（同目录限额、第二跳相似度门槛、互为近邻的连线，标出跨目录且链接层无共同概念的边）；给 to 则返回两篇之间的语义路径（沿途最小相似度最大）。format=canvas 返回 JSON Canvas，agent 把 canvas 字段原样写成 .canvas 文件（默认存 Canvases/，文件名带时间），服务端不写库。JSON 里的路径不带文件夹前缀，可直接传给 read_file。",
   "inputSchema": {"type": "object", "properties": {"path": {"type": "string"},
       "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "第一跳篇数；hops=1 默认 10，hops>1 默认 8"},
       "hops": {"type": "integer", "minimum": 1, "maximum": 3, "default": 1},
       "fanout": {"type": "integer", "minimum": 1, "maximum": 10, "default": 3, "description": "第二跳起每篇再取几篇新笔记"},
       "same_dir_cap": {"type": "integer", "minimum": 0, "description": "每次扩展同一目录最多取几篇，0 不限；hops>1 默认 3"},
       "max_nodes": {"type": "integer", "minimum": 5, "maximum": 120, "default": 40},
       "to": {"type": "string", "description": "另一篇笔记路径：返回两篇之间的语义路径"},
       "format": {"type": "string", "enum": ["text", "json", "canvas"], "default": "text"}}, "required": ["path"]}},
  {"name": "evolve", "description": "对象随时间的演变：按季度/月/年给出篇数、占当期份额、相对强度、突发 z、来源/视角/情绪/领域分面、本期独有的同现概念、本期首次同现、阶段判断（新进入/上升/平稳/退潮/沉寂）。kind=concept（默认，填 concept）| lens 视角标签 | folder 文件夹前缀 | cluster 簇引用（填 target）。有语义层时另给语义维度轴（乐观—悲观、求大于供—供大于求、确定性—不确定性：当期笔记在该方向上的平均位置，已扣来源基准，附相对自身历史的 z）和向量信号（中心漂移与噪声线、离散度、新内容占比）。custom_axis 可临时给一对锚句现算一条轴。全部确定性计算，不调用生成模型。",
   "inputSchema": {"type": "object", "properties": {"concept": {"type": "string", "description": "概念名（kind=concept）"},
       "target": {"type": "string", "description": "kind=lens/folder/cluster 时的对象：视角名、文件夹前缀或 cluster_id"},
       "kind": {"type": "string", "enum": ["concept", "lens", "folder", "cluster"], "default": "concept"},
       "window": {"type": "string", "enum": ["quarter", "month", "year"], "default": "quarter"},
       "since": {"type": "string", "description": "起始期：2024、2024Q1 或 2024-03"},
       "vector_signals": {"type": "boolean", "default": True, "description": "是否计算中心漂移等向量信号（每期不少于 20 篇才给）"},
       "custom_axis": {"type": "object", "description": "临时自定义一条语义维度轴：pos / neg 各给 1–24 句锚句（neg 可省略，省略时就是与 pos 这组句子的相似度）",
                       "properties": {"name": {"type": "string"}, "pos_label": {"type": "string"}, "neg_label": {"type": "string"},
                                      "pos": {"type": "array", "items": {"type": "string"}}, "neg": {"type": "array", "items": {"type": "string"}}}},
       "format": {"type": "string", "enum": ["text", "json"], "default": "text"}}}},
  {"name": "timeline", "description": "按时间分桶取证：给一个问题，把材料日期区间切成季度/月/年，每个时间段各自检索并取前几篇，按时间排列返回；每个被问到的时间段都会出现在结果里，没有足够相关材料的时间段会明确标出并给出最接近的一篇。查询只嵌入一次，不做跨时间段的重排。用于“这件事是怎么一步步变化的”这类问题；单点事实用 search。",
   "inputSchema": {"type": "object", "properties": {"query": {"type": "string"},
       "window": {"type": "string", "enum": ["quarter", "month", "year"], "default": "quarter"},
       "date_after": {**_MDATE, "description": "材料日期下限（含）；不给时往前取 8 个季度 / 12 个月 / 6 年"},
       "date_before": {**_MDATE, "description": "材料日期上限（含）；不给时到今天"},
       "per_period": {"type": "integer", "minimum": 1, "maximum": 8, "default": 3, "description": "每个时间段最多几篇（一篇一段）"},
       "path": {"type": "string", "description": "只在这个子目录里取证"},
       "cluster_id": {**_REF, "description": "只在该簇（链接簇或语义簇）的笔记里取证"},
       "company": {"type": "string", "description": "只在这家公司的材料里取证：公司名、代码或中文名"},
       "company_scope": {"type": "string", "enum": ["folder", "core", "all"], "default": "all", "description": "company 的范围：folder 公司目录内 / core 加上别处以它为主题的笔记 / all 再加上提到它的笔记"},
       "exclude_paths": {"type": "array", "items": {"type": "string"}},
       "seen_chunk_ids": {"type": "array", "items": {"type": "string"}},
       "same_dir_cap": {"type": "integer", "minimum": 0, "default": 2, "description": "每个时间段同一目录最多几篇，0 不限（目录键去掉日期段，日更算同一目录）"},
       "floor_ratio": {"type": "number", "minimum": 0.3, "maximum": 1, "default": 0.75, "description": "相关度下限 = 全部时间段里最好的一条 × 该比例"},
       "granularity": {"type": "string", "enum": ["block", "chunk", "section"], "default": "block"},
       "max_chars": {"type": "integer", "minimum": 1000, "maximum": 100000},
       "format": {"type": "string", "enum": ["text", "json"], "default": "text"}}, "required": ["query"]}},
  {"name": "audit", "description": "全库审计。section：stale 注意力退潮 / new 本季新概念与入口 / hot 升温概念（最近两季的季均提及比之前四季高出最多，与 Dashboard 图谱页“升温”同一算法；arg 填 month 改为最近两个月比之前四个月）/ links 老概念新关联 / sellside 卖方依赖 / primary 一手基础 / holes 研究空洞 / deps 公司文件夹对外依赖（arg 填公司名）/ semantic 语义视角对照（跨目录主题、被拆开的链接簇）/ misfiled 疑似错放 / hubs 枢纽笔记 / dups 近重复 / rising 正在变强的簇间关系 / axes 语义维度轴（锚句数、对情绪标签的区分度、来源基准、轴间相关、两端的笔记）。不填 section 则全部。",
   "inputSchema": {"type": "object", "properties": {"section": {"type": "string"}, "arg": {"type": "string"}}}},
  {"name": "relations", "description": "回答两类问题：① 两个主题（簇）之间是什么关系、多强、何时开始、是否在变强；② 一篇笔记的同一事件还有哪些材料、它在同系列里的前后篇、后一篇比前一篇多了什么。定量部分全部确定性计算；簇对另附夜间构建时模型写的一句话概括（标注“模型概括”，只依据簇名、概念与桥接笔记标题，关系类型来自固定词表）。五种用法：cluster_id → 该簇与其他簇的定量关系（桥接笔记数、lift、双向占比、首次接触期、近 4 季走势、证据笔记；other_id 只看一对）；rising=true → 全库正在变强的簇间关系；summaries=true → 全库最强簇对的模型概括清单（relation_type 可筛选）；path → 一篇笔记所在的事件包、更新链（含最近 3 步的增量：后一篇新增和消失的段落）、近重复、显式引用与语义近邻；folder 和/或 date_after/date_before → 该范围内的事件包（材料日期相差 ≤7 天且相似度 ≥0.68 连成一包，日更/日记只挂靠不连边）、近重复（≥0.93）与更新链。",
   "inputSchema": {"type": "object", "properties": {"cluster_id": _REF, "other_id": {**_REF, "description": "只看与这个簇的一对关系"},
       "rising": {"type": "boolean", "description": "列全库正在变强的簇间关系"},
       "summaries": {"type": "boolean", "description": "列全库最强簇对的模型概括"},
       "relation_type": {"type": "string", "description": "summaries 用法的筛选：上下游供需 / 客户与供应商 / 竞争或替代 / 技术或产品依赖 / 共同驱动因素 / 资本开支传导 / 监管与政策影响 / 同一事件的不同侧面 / 分析框架共用 / 材料来源重合 / 不明"},
       "path": {"type": "string", "description": "一篇笔记的路径"},
       "folder": {"type": "string", "description": "库内目录前缀"}, "date_after": _MDATE, "date_before": _MDATE,
       "link_updates": {"type": "boolean", "default": False, "description": "日更/日记也参与事件包连边（默认只挂靠）"},
       "increments": {"type": "boolean", "default": True, "description": "path 用法：所在更新链最近 3 步的增量（后一篇相对前一篇新增和消失的段落，逐段向量比较）"},
       "max_notes": {"type": "integer", "minimum": 10, "maximum": 800, "default": 400, "description": "范围内最多分析多少篇（取材料日期最近的）"},
       "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
       "format": {"type": "string", "enum": ["text", "json"], "default": "text"}}}},
  {"name": "company", "description": "以公司为单位取材与读数。不填 name → 公司清单（默认清单：公司目录内超过 10 篇，或全库被 100 篇以上提到；可按关注度变化、语气变化、最近更新、材料量排序）。填 name（公司名、代码或中文名）→ 概览：三层材料量（目录内 / 以它为主题 / 全部提及）、近 30 天新材料及主页是否已收录、常备材料（最新一季电话会与财报解读、年报、投资者日、专家访谈、自产研究）、主页各侧面已挂的链接数、关注度与语气、升温的概念、常一起被讨论的公司。aspect 填侧面（生意模式 / 需求 / 供给与竞争 / 产品与技术 / 运营与供应链 / 财务表现 / 资本配置与资本结构 / 治理与管理层 / 并购与投资 / 风险 / 估值，也可写主页小节名如 Legal）→ 这个侧面先读什么：基础材料与近 90 天的近期进展各最多 5 条，每条给笔记路径、所在小节、日期、来源、相关度、主页是否已挂；取材范围是公司目录内与别处以它为主题的笔记，加上别处提到它的段落和日报的公司新闻；相关度过门槛才入选，不足 3 条标为材料不足。需求侧收客户与下游的动向，供给侧收公司与对手推出的产品、技术、产能与合作。question 填完整问句 → 在这家公司的材料里找最该先读的段落。第一次算一家公司的清单约需十几秒到一分钟，返回“正在计算”时稍后用同样的参数再调用。view：new 近 30 天新材料；trend 按季或按月的语义维度走势（乐观—悲观、求大于供—供大于求、确定性—不确定性），每期给读数、相对自身历史的 z、在当期全部公司里的名次与中位数，另给长期水平、内容漂移、篇数、手打情绪标签与日报新闻分组，period 填某一期可看这一期读数最高与最低的材料及原文里提到公司的句子，custom_axis 可临时给一对锚句现算一条维度；rank 某一期各家公司在一条维度上的排行（不需要 name）；compare 与 with 里的公司并排；correlates 和哪些公司、哪些概念的读数同涨同跌；nearby 语义相近却没有提到它的笔记；coverage 各侧面各季度的材料量，标出一年没有新材料的侧面；concepts 概念热度与语义簇分布；peers 常一起被讨论的公司；homepage 主页各小节的链接数。读数由向量算出：scope=folder / core 用整篇笔记的向量；mention 只取别处笔记里提到这家公司的句子；all 是 core 加 mention。一篇同时写多家公司的笔记，整篇的读数不算给其中任何一家。不调用生成模型；阅读清单用重排模型给材料与问句的相关度打分，分数有缓存、每日用量有上限。读数量的是措辞往哪边偏，不是对公司的利好利空判断，结论回到正文核对。",
   "inputSchema": {"type": "object", "properties": {
       "name": {"type": "string", "description": "公司名、代码或中文名；不填则列公司清单（view=rank 时不需要）"},
       "aspect": {"type": "string", "description": "侧面：中文名、英文 id（business / demand / competition / product / operations / financials / capital / governance / mna / risk / valuation）或主页小节名"},
       "question": {"type": "string", "description": "完整问句：在这家公司的材料里找最该先读的段落（同时给 aspect 时按那个侧面的时效打折）"},
       "view": {"type": "string", "enum": ["overview", "new", "trend", "rank", "compare", "correlates", "concepts", "peers", "homepage", "nearby", "coverage"],
                "description": "不填时：有 aspect 或 question 给阅读清单，有 with 是 compare，有 period / axis / custom_axis 是 trend，否则是概览"},
       "scope": {"type": "string", "enum": ["folder", "core", "mention", "all"],
                 "description": "读数的取材范围，用于 trend / rank / compare / correlates：folder 目录内的笔记 / core 加上别处以它为主题的笔记（默认）/ mention 别处笔记里提到它的句子 / all = core 加 mention"},
       "window": {"type": "string", "enum": ["quarter", "month"], "description": "按季或按月；correlates 默认按月，其余默认按季"},
       "since": {"type": "string", "description": "trend / compare 的起始期：2025Q1 或 2025-03，写法与 window 一致"},
       "period": {"type": "string", "description": "trend：列出这一期读数最高与最低的材料；rank：排哪一期（不填取最近一个公司数够多的期）。如 2026Q2 或 2026-08，写法与 window 一致"},
       "axis": {"type": "string", "description": "看哪条维度：tone / supply_demand / certainty，给了 custom_axis 时默认看自定义的那条（custom）"},
       "with": {"type": "array", "items": {"type": "string"}, "description": "compare：并排的公司，最多 5 家；不填取最常一起被讨论的 3 家"},
       "custom_axis": {"type": "object", "description": "trend / rank / compare / correlates：临时自定义一条语义维度，pos / neg 各给 1–24 句锚句（neg 可省略，省略时就是与 pos 这组句子的相似度）",
                       "properties": {"name": {"type": "string"}, "pos_label": {"type": "string"}, "neg_label": {"type": "string"},
                                      "pos": {"type": "array", "items": {"type": "string"}}, "neg": {"type": "array", "items": {"type": "string"}}}},
       "vector_signals": {"type": "boolean", "default": True, "description": "view=trend 是否计算内容漂移等向量信号（每期不少于 20 篇才给）"},
       "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "清单默认 20 家；view=new 默认 5 条、最多 12 条；rank 默认最高与最低各 10 家；trend 加 period 时默认最高与最低各 3 条、最多各 10 条；阅读清单与 question 默认 5 条、最多 10 条"},
       "sort": {"type": "string", "enum": ["attention", "tone", "recent", "size"], "default": "attention", "description": "只用于清单：关注度变化 / 语气变化 / 最近更新 / 材料量"},
       "tier": {"type": "string", "enum": ["focus", "watch", "other", "none"], "description": "用于清单与 rank：focus 重点覆盖 / watch 观察池 / other 目录在别处 / none 无文件夹"},
       "sector": {"type": "string", "description": "用于清单与 rank：行业目录名"},
       "all": {"type": "boolean", "default": False, "description": "只用于清单：连同默认清单之外的名册公司一起列"},
       "format": {"type": "string", "enum": ["text", "json"], "default": "text"}}}},
  {"name": "rank", "description": "语义维度的横截面排行：某一期（或全部时期）在一条维度上，哪些概念 / 链接簇 / 语义簇 / 视角 / 目录 / 单篇笔记最靠两端；日记、周记、月记类目录里哪一天、哪一周、哪个月最靠前。kind=concept（默认）| cluster 链接簇 | semantic 语义簇 | lens 视角 | folder 目录（depth 取第几层）| note 单篇 | day / week / month 按材料日期分桶。axis=tone / supply_demand / certainty（默认 certainty），或给 custom_axis 现算一条。period 填某一期（2026Q3 或 2026-09，写法随 window）或 all；不填取最近一个已结束、且有读数的对象数够多的期；day / week / month 用 since / until 限定范围。within 限定一个或几个目录前缀和/或簇引用。sort=value 读数（默认）| bound 按区间保守排 | change 较上期变化 | z 相对自身历史。min_n 每个对象至少几篇（概念默认 10，簇 / 视角 / 目录 5，单篇与日 1，周 2，月 3）。exclude_sources 排除来源（如 日记、日更）。读数 = 成员笔记在该方向上的平均位置，不扣来源基准，单位为全库标准差；公告、财报、日更一类材料天然偏“确定”“乐观”，访谈、播客、论文一类偏另一端，来源列是读数的一部分。每行给 95% 区间、篇数、来源构成、较上期变化与相对自身历史的 z；成员完全相同的对象合成一行。evolve 与 company 的读数扣了来源基准，不能与这里直接相减，format=json 每行另给 adjusted（扣来源基准的读数）供对照。全部确定性计算，不调用生成模型。读数量的是措辞偏向，不是立场，结论回到正文核对。",
   "inputSchema": {"type": "object", "properties": {
       "kind": {"type": "string", "enum": ["concept", "cluster", "semantic", "lens", "folder", "note", "day", "week", "month"], "default": "concept"},
       "axis": {"type": "string", "description": "tone / supply_demand / certainty；给了 custom_axis 时默认排自定义的那条（custom）"},
       "custom_axis": {"type": "object", "description": "临时自定义一条语义维度：pos / neg 各给 1–24 句锚句（neg 可省略，省略时就是与 pos 这组句子的相似度）",
                       "properties": {"name": {"type": "string"}, "pos_label": {"type": "string"}, "neg_label": {"type": "string"},
                                      "pos": {"type": "array", "items": {"type": "string"}}, "neg": {"type": "array", "items": {"type": "string"}}}},
       "period": {"type": "string", "description": "某一期（2026Q3 或 2026-09）或 all；不填取最近一个已结束的期。day / week / month 不用这个参数"},
       "window": {"type": "string", "enum": ["quarter", "month"], "default": "quarter"},
       "since": {"type": "string", "description": "起始：2026、2026Q1、2026-03 或 2026-03-15；限定可选的期，或 day / week / month 的范围"},
       "until": {"type": "string", "description": "截止，写法同 since"},
       "sort": {"type": "string", "enum": ["value", "bound", "change", "z"], "default": "value"},
       "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10, "description": "两端各列几个"},
       "min_n": {"type": "integer", "minimum": 1, "description": "每个对象当期至少几篇有读数的笔记才参与"},
       "within": {"type": "array", "items": {"type": "string"}, "description": "范围：目录前缀（如 Journal、Projects）和/或簇引用（structure_revision:s3 或 :r0/c1），多个取并集"},
       "depth": {"type": "integer", "minimum": 1, "maximum": 6, "description": "kind=folder 时取第几层目录：给了 within 默认 1（范围下一层），否则默认 2（去掉 Global Equity 前缀后的前两层）"},
       "exclude_sources": {"type": "array", "items": {"type": "string"}, "description": "排除的来源类型：卖方 / 一手 / 专家 / 独立媒体 / 内部 / 日更 / 日记 / 论文 / 未识别"},
       "format": {"type": "string", "enum": ["text", "json"], "default": "text"}}}},
  {"name": "status", "description": "索引与图层状态（笔记数、chunk 数、最近重建时间、待处理改动、缺材料日期的篇数），以及在用的重排模型与换模型的进展（rerank）。", "inputSchema": {"type": "object", "properties": {}}},
  *STRUCTURE_TOOLS,
]


def company_scope_text(scope):
    if not scope.get("in_roster"):
        return "不在公司名册，按提到它的笔记取"
    return {"folder": "公司目录内", "core": "目录内与别处以它为主题的笔记", "all": "目录内、以它为主题、提到它的笔记"}[scope["scope"]]


def _py():
    return sys.executable


def _run_script(args, timeout=120):
    r = subprocess.run([_py(), os.path.join(SCRIPTS, "ml.py"), *args], capture_output=True, text=True, timeout=timeout, cwd=SCRIPTS)
    return (r.stdout or "") + (("\n" + r.stderr) if r.returncode else "")


def _int(a, key, default, lo, hi):
    v = a.get(key, default)
    if v is None: return default
    if type(v) is bool or not isinstance(v, int) or not lo <= v <= hi: raise ValueError(f"{key} must be an integer {lo}..{hi}")
    return v


class McpTools:
    def __init__(self, ctx):
        self.ctx = ctx      # dict: retriever, store, indexer, cfg, status_fn
        sys.path.insert(0, SCRIPTS)
        self._lock = threading.RLock()
        self._groups_key, self._path_clusters = None, {}

    def strip_prefix(self, p):
        f = self.ctx["cfg"]["folder_name"].rstrip("/") + "/"
        return p[len(f):] if p.startswith(f) else p

    def display(self, rel):
        return f"{self.ctx['cfg']['folder_name'].rstrip('/')}/{rel}"

    # ---------- 结构快照的按篇视图（簇过滤、簇标注、边的共同概念） ----------
    def _structure(self):
        """当前结构快照与按篇分组；没有结构层时返回 (None, None)，调用方降级。"""
        try:
            import brief, relations
            d = brief.load()
            G = relations.groups_for(d)
        except Exception:
            return None, None
        with self._lock:
            if self._groups_key != d.get("snapshot_id"):
                names = d["g"]["names"]
                best = {}
                for nid, gs in G.note_groups.items():
                    leaf = max(gs.items(), key=lambda x: (x[1], x[0]))[0]
                    node = G.nodes[leaf]
                    best[d["notes"][nid]["path"]] = {"cluster_id": f"{G.h['structure_revision']}:{leaf}",
                                                     "display_name": node.get("display_name") or " · ".join(names[i] for i in node["representatives"][:3]),
                                                     "share": gs[leaf], "root_id": G.root_of[leaf]}
                self._path_clusters, self._groups_key = best, d.get("snapshot_id")
        return d, G

    def _brief_semantic(self, result, a):
        """brief 附带该概念的笔记落在哪些语义簇（有语义层时）。"""
        try:
            import brief, semantic_api
            d = brief.load()
            if not semantic_api.available(d): return result
            c = brief.resolve(a.get("concept", ""), d)
            if not isinstance(c, str): return result
            dist = semantic_api.distribution(d, d["notes_of"][c])
        except Exception:
            return result
        if isinstance(result, dict):
            result["semantic_distribution"] = dist
            return result
        return result + semantic_api.render_distribution(dist)

    def _cluster_paths(self, ref):
        d, G = self._structure()
        if d is None: raise ValueError("structure_unavailable: 当前没有可用的结构快照，不能按簇过滤")
        import semantic_api
        if semantic_api.is_semantic_ref(ref):
            return semantic_api.paths_of(d, semantic_api.resolve(d, ref))
        import structure_api as api
        node = api._node(G.h, G.nodes, ref)
        leaves = G.leaves_under(node)
        if not leaves: raise ValueError("cluster_has_no_leaf_groups: 该簇没有按概念分组的笔记")
        return {d["notes"][nid]["path"] for nid, gs in G.note_groups.items() if any(g in leaves for g in gs)}

    def _allowed_paths(self, a):
        """cluster_id 与 company 收窄候选范围，不改排序；两个都给时取交集。返回 (路径集合或 None, 公司范围说明或 None)。"""
        allowed = self._cluster_paths(a["cluster_id"]) if a.get("cluster_id") else None
        if not a.get("company"):
            return allowed, None
        import brief, company_api
        try:
            scope = company_api.scope_of(brief.load(), a["company"], a.get("company_scope") or "all")
        except company_api.CompanyError as exc:
            raise ValueError(str(exc)) from None
        mine = scope.pop("paths")
        scope["notes"] = len(mine)
        return (mine if allowed is None else allowed & mine), scope

    def _company(self, a):
        import brief, company_api
        args = dict(a)
        spec = args.pop("custom_axis", None)
        if spec and args.get("view") not in (None, "trend", "rank", "compare", "correlates"):
            raise ValueError("custom_axis 只用于 view=trend / rank / compare / correlates")
        d = brief.load()
        graph = d.get("g") or {}
        reading = self.ctx.get("reading")
        if reading is not None and getattr(reading, "enabled", False) and not spec and (args.get("name") or "").strip():
            if args.get("view") == "coverage" or (args.get("view") is None and (args.get("aspect") or args.get("question"))):
                return self._reading(args, d, reading)
        axis, vectors, custom = self.ctx.get("axis"), None, None
        if spec or args.get("view") == "trend" or args.get("period") or args.get("axis"):
            if axis is not None:
                from axis_service import AxisUnavailable
                try:
                    if spec:
                        custom = axis.custom_axis(graph.get("semantic"), spec, companies=graph.get("companies"))
                    if args.get("view") in (None, "trend") and args.get("vector_signals", True) and axis.stats().get("notes"):
                        vectors = axis.lookup
                except AxisUnavailable as exc:
                    if spec: raise ValueError(f"axis_unavailable: {exc}") from None
            elif spec:
                raise ValueError("axis_unavailable: this server has no note vectors")
        vault = os.path.expanduser(self.ctx["cfg"].get("vault_path") or "") or None
        try:
            return company_api.dispatch(args, d, custom_axis=custom, vectors=vectors, vault=vault)
        except company_api.CompanyError as exc:
            raise ValueError(str(exc)) from None

    def _reading(self, args, d, reading):
        """company 的 aspect / question / coverage：由阅读清单服务现算；算不出来时退回主页已挂的链接与建议的问句。"""
        import company_api, company_reading
        fmt = args.get("format", "text")
        if fmt not in ("text", "json"): raise ValueError("format must be text or json")
        extra = set(args) - company_api.ARGS
        if extra: raise ValueError("unknown argument: " + ", ".join(sorted(extra)))
        name, limit = args["name"].strip(), args.get("limit", 5)
        try:
            if args.get("view") == "coverage":
                r = reading.coverage(d, name)
            elif args.get("question"):
                r = reading.ask(d, name, args["question"], aspect_text=args.get("aspect"), limit=limit)
            else:
                r = reading.lists(d, name, args["aspect"], limit=limit)
        except company_api.CompanyError as exc:
            raise ValueError(str(exc)) from None
        except company_reading.ReadingError as exc:
            if str(exc).startswith("limit") or str(exc).startswith("question"):
                raise ValueError(str(exc)) from None
            r = self._reading_fallback(args, d, str(exc))
        except Exception as exc:
            r = self._reading_fallback(args, d, f"{type(exc).__name__}: {str(exc)[:160]}")
        if fmt == "json": return r
        text = company_reading.render(r)
        return text + (f"\n阅读清单这次没有算出来（{r['reading_error']}），以上是主页已挂的链接与可直接搜索的问句。" if r.get("reading_error") else "")

    def _reading_fallback(self, args, d, reason):
        import company_api
        self.ctx.get("log", lambda m: None)(f"reading failed: {reason}")
        try:
            r = company_api.dispatch({k: v for k, v in args.items() if k != "format"} | {"format": "json"}, d)
        except company_api.CompanyError as exc:
            raise ValueError(str(exc)) from None
        return {**r, "reading_error": reason}

    def _concepts_of(self):
        d, G = self._structure()
        if d is None: return None
        by_path = {n["path"]: nid for nid, n in d["notes"].items()}
        per_note = d["per_note"]
        return lambda p: (per_note.get(by_path[p], set()) if p in by_path else None)

    def _web(self):
        from semantic_web import SemanticWeb
        from sources import classify
        return SemanticWeb(self.ctx["retriever"], self.ctx["store"], classify, self._concepts_of())

    def _note_relations(self):
        from note_relations import NoteRelations
        from sources import classify
        def structure_index():
            try:
                import brief
                return brief._paths()["index"]
            except Exception:
                return None
        return NoteRelations(self.ctx["store"], self.ctx["retriever"], classify, structure_index)

    # ---------- 工具 ----------
    def call(self, name, a):
        rt, st = self.ctx["retriever"], self.ctx["store"]
        if name == "search":
            ma, mb = parse_date_bounds(a.get("mtime_after"), a.get("mtime_before"))
            lo, hi = parse_material_bounds(a.get("date_after"), a.get("date_before"))
            allowed_paths, company = self._allowed_paths(a)
            sc = self.ctx["cfg"].get("search", {})
            mode, limit = a.get("mode", "default"), int(a.get("limit", 10))
            if mode not in ("default", "survey"): raise ValueError("mode must be default or survey")
            r = rt.search(a["query"], limit=min(50, limit * 4) if mode == "survey" else limit, path_prefix=self.strip_prefix(a["path"]) if a.get("path") else None,
                          mtime_after=ma, mtime_before=mb, variants=a.get("variants"),
                          exclude_paths=[self.strip_prefix(p) for p in a.get("exclude_paths", [])],
                          seen_chunk_ids=a.get("seen_chunk_ids"), graph=a.get("graph"), max_chars=a.get("max_chars"),
                          per_note=int(a.get("per_note", 1)),
                          granularity=a.get("granularity") or (sc.get("granularity") or {}).get("mcp", "section"),
                          rerank=a["rerank"] if "rerank" in a else bool((sc.get("rerank") or {}).get("mcp", True)),
                          date_after=lo, date_before=hi, allowed_paths=allowed_paths)
            self._structure()
            for x in r["results"]:
                c = self._path_clusters.get(self.strip_prefix(x["path"]))
                x["cluster"] = {"cluster_id": c["cluster_id"], "display_name": c["display_name"], "share": c["share"]} if c else None
            if mode == "survey":
                r["results"], r["survey"] = self._survey(r["results"], limit)
            if company: r["company"] = company
            if a.get("format") == "json": return r
            if a.get("format", "text") != "text": raise ValueError("format must be text or json")
            lines = [f"query: {a['query']} | {len(r['results'])} 条 | terms {r.get('terms')} | {r['timing']}",
                     json.dumps({k: r.get(k) for k in ("query_count", "rerank_applied", "rerank_model", "errors", "graph")}, ensure_ascii=False)]
            if company:
                lines.append(f"公司范围：{company['name']}（{company_scope_text(company)}，{company['notes']} 篇）")
            if r.get("survey"):
                sv = r["survey"]
                lines.append(f"综述取证：{sv['candidates']} 条候选落在 {sv['groups']} 个{sv['basis']}，按簇轮流取 {len(r['results'])} 条；覆盖：" +
                             "；".join(f"{g['name']}×{g['taken']}/{g['candidates']}" for g in sv["coverage"]))
            for i, x in enumerate(r["results"], 1):
                date = f"{x['doc_date']}({x['doc_date_src']})" if x.get("doc_date") else "—"
                cluster = f"{x['cluster']['display_name']} [{x['cluster']['cluster_id'].split(':', 1)[1]}]" if x.get("cluster") else "—"
                if x.get("survey_group"): cluster += f"  语义簇={x['survey_group']['name']} [{x['survey_group']['id']}]"
                lines.append(f"\n[{i}] {x['path']}  score={x['score']}  via={x['how']}  chunk {x['chunk_index']+1}/{x['total_chunks']}  chunk_id={x.get('chunk_id')}  covered_chunk_ids={json.dumps(x.get('covered_chunk_ids', [x.get('chunk_id')]))}  start={x.get('start')} end={x.get('end')} mtime={x.get('mtime')}  date={date}  cluster={cluster}\n{x['chunk_text'].strip()}")
            return "\n".join(lines)
        if name == "read_file":
            rel = self.strip_prefix(a["path"]); t = rt.note_text(rel)
            return line_page(t, a.get("offset"), a.get("limit")) if t is not None else f"找不到 {rel}"
        if name == "list_files":
            q = "SELECT path, title, mtime, chunk_count FROM notes WHERE 1=1"; args = []
            if a.get("title"): q += " AND title LIKE ?"; args.append(f"%{a['title']}%")
            if a.get("path"):
                prefix = self.strip_prefix(a["path"]).rstrip("/") + "/"
                q += " AND substr(path,1,?) = ?"; args.extend((len(prefix), prefix))
            ma, mb = parse_date_bounds(a.get("mtime_after"), a.get("mtime_before"))
            if ma is not None: q += " AND mtime >= ?"; args.append(ma)
            if mb is not None: q += " AND mtime < ?"; args.append(mb)
            q += " ORDER BY mtime DESC LIMIT ?"; args.append(int(a.get("limit", 50)))
            rows = st.cx.execute(q, args).fetchall()
            return "\n".join(f"{time.strftime('%Y-%m-%d', time.gmtime(m))}  {p}  ({c} chunks)" for p, t, m, c in rows) or "无"
        if name == "related": return self._related(a)
        if name in {"brief", "neighbors", "clusters", "cluster"}:
            import semantic_api
            from structure_api import dispatch
            view = a.pop("view", None) if isinstance(a, dict) else None
            semantic = view == "semantic" or semantic_api.is_semantic_ref(a.get("cluster_id")) or semantic_api.is_semantic_ref(a.get("parent_id"))
            if name != "brief" and semantic:
                import brief
                return semantic_api.dispatch(name, a, brief.load())
            result = dispatch(name, a)
            return self._brief_semantic(result, a) if name == "brief" else result
        if name == "company": return self._company(a)
        if name == "evolve": return self._evolve(a)
        if name == "rank": return self._rank(a)
        if name == "timeline": return self._timeline(a)
        if name == "relations": return self._relations(a)
        if name == "audit": return _run_script(["audit", *[x for x in (a.get("section"), a.get("arg")) if x]])
        if name == "status": return json.dumps(self.ctx["status_fn"](), ensure_ascii=False, indent=1)
        return f"unknown tool {name}"

    def _related(self, a):
        rt = self.ctx["retriever"]
        rel = self.strip_prefix(a["path"])
        fmt = a.get("format", "text")
        if fmt not in ("text", "json", "canvas"): raise ValueError("format must be text, json or canvas")
        hops = _int(a, "hops", 1, 1, 3)
        fanout = _int(a, "fanout", 3, 1, 10)
        max_nodes = _int(a, "max_nodes", 40, 5, 120)
        cap = a.get("same_dir_cap", 3 if hops > 1 else None)
        if cap is not None:
            cap = _int(a, "same_dir_cap", 3, 0, 100) or None
        if a.get("to"):
            web = self._web()
            r = web.path(rel, self.strip_prefix(a["to"]), hops=max(hops, 2), limit=_int(a, "limit", 8, 1, 50), fanout=max(fanout, 4),
                         same_dir_cap=cap if cap is not None else 3, max_nodes=max(max_nodes, 40))
            if r is None: return "两篇笔记至少有一篇未索引"
            if fmt == "json": return r
            if fmt == "canvas": return self._canvas(web, r, f"语义路径 {os.path.basename(rel)[:-3]} → {os.path.basename(self.strip_prefix(a['to']))[:-3]}")
            return web.render_path(r, self.display)
        if hops == 1 and fmt == "text" and not any(k in a for k in ("same_dir_cap", "max_nodes", "fanout")):
            out = rt.related(rel, limit=_int(a, "limit", 10, 1, 50))          # 旧行为逐字保留
            if out is None: return "该笔记未索引"
            return "\n".join(f"{x['score']:.3f}  {x['path']}" for x in out) or "无"
        web = self._web()
        r = web.expand(rel, hops=hops, limit=_int(a, "limit", 8 if hops > 1 else 10, 1, 50), fanout=fanout, same_dir_cap=cap, max_nodes=max_nodes)
        if r is None: return "该笔记未索引"
        if fmt == "json": return r
        if fmt == "canvas": return self._canvas(web, r, f"语义扩散网 {os.path.basename(rel)[:-3]}")
        return web.render(r, self.display)

    def _canvas(self, web, result, title):
        stem = title.replace("/", "／").replace(":", "：")[:80]
        return {"suggested_path": f"{CANVAS_DIR}/{stem} - {time.strftime('%Y%m%d-%H%M')}.canvas",
                "how_to_save": "把 canvas 字段原样序列化为 JSON 写成上述 .canvas 文件（JSON Canvas 1.0，节点引用库内笔记，不含正文）；服务端不写库",
                "node_count": len(result.get("nodes", [])), "canvas": web.canvas(result, title=title)}

    def _evolve(self, a):
        import brief, evolve2
        kind = a.get("kind", "concept")
        target = a.get("target") if kind != "concept" else (a.get("concept") or a.get("target"))
        if not target: raise ValueError("concept (kind=concept) or target is required")
        if kind == "folder": target = self.strip_prefix(target)
        d = brief.load()
        axis, vectors, custom = self.ctx.get("axis"), None, None
        if axis is not None:
            from axis_service import AxisUnavailable
            try:
                if a.get("custom_axis"):
                    custom = axis.custom_axis((d.get("g") or {}).get("semantic"), a["custom_axis"])
                if a.get("vector_signals", True) and axis.stats().get("notes"):
                    vectors = axis.lookup
            except AxisUnavailable as exc:
                if a.get("custom_axis"): raise ValueError(f"axis_unavailable: {exc}") from None
        elif a.get("custom_axis"):
            raise ValueError("axis_unavailable: this server has no note vectors")
        r = evolve2.evolve(d, kind=kind, name=target, window=a.get("window", "quarter"), since=a.get("since"), vectors=vectors, custom_axis=custom)
        if a.get("format") == "json": return r
        return evolve2.render(r)

    RANK_ARGS = {"kind", "axis", "custom_axis", "period", "window", "since", "until", "sort", "limit", "min_n", "within", "depth", "exclude_sources", "format"}

    def _day_of(self):
        """逐篇到日的材料日期（路径 → YYYY-MM-DD），只认文件名与 frontmatter 里带日的日期；日与周的分桶用。"""
        st = self.ctx.get("store")
        cx = getattr(st, "cx", None)
        if cx is None: return None
        try:
            rows = cx.execute("SELECT path, doc_date FROM notes WHERE doc_date IS NOT NULL AND doc_date_src IN ('filename', 'frontmatter')").fetchall()
        except Exception:
            return None
        return {p: d for p, d in rows}

    def _rank(self, a):
        import brief, axis_rank
        extra = set(a) - self.RANK_ARGS
        if extra: raise ValueError("unknown argument: " + ", ".join(sorted(extra)))
        args = {k: v for k, v in a.items() if k not in ("custom_axis", "format")}
        fmt = a.get("format", "text")
        if fmt not in ("text", "json"): raise ValueError("format must be text or json")
        d = brief.load()
        custom = None
        if a.get("custom_axis"):
            axis = self.ctx.get("axis")
            if axis is None: raise ValueError("axis_unavailable: this server has no note vectors")
            from axis_service import AxisUnavailable
            try:
                custom = axis.custom_axis((d.get("g") or {}).get("semantic"), a["custom_axis"])
            except AxisUnavailable as exc:
                raise ValueError(f"axis_unavailable: {exc}") from None
        within = args.get("within")
        if within:
            items = [within] if isinstance(within, str) else list(within)
            args["within"] = [w if ":" in str(w) else self.strip_prefix(str(w)) for w in items]
        day_of = self._day_of() if args.get("kind") in ("day", "week") else None
        try:
            r = axis_rank.rank(d, custom_axis=custom, day_of=day_of, **args)
        except axis_rank.RankError as exc:
            raise ValueError(str(exc)) from None
        return r if fmt == "json" else axis_rank.render(r)

    def _survey(self, results, limit):
        """综述取证：候选按语义子簇（没有子簇用大簇，没有语义层用链接簇）分组，按各组最好名次排队，轮流各取一条。"""
        groups, order, basis = {}, [], "语义簇"
        try:
            import brief, semantic_api
            d = brief.load(); ix = semantic_api._idx(d); sem = d["g"]["semantic"]
            names = {n["id"]: n.get("display_name") or " · ".join(c for c, _ in n.get("concept_counts", [])[:3]) or n["id"] for n in sem["roots"] + sem["subs"]}
            def key_of(x):
                i = ix["by_path"].get(self.strip_prefix(x["path"]))
                if i is None: return None
                row = sem["nodes"][i]
                sid = sem["subs"][row[3]]["id"] if row[3] >= 0 else sem["roots"][row[2]]["id"]
                return sid, names.get(sid, sid)
        except Exception:
            basis = "链接簇"
            def key_of(x):
                c = x.get("cluster")
                return (c["cluster_id"].split(":", 1)[1], c["display_name"]) if c else None
        for x in results:
            k = key_of(x) or ("—", "未分簇")
            x["survey_group"] = {"id": k[0], "name": k[1]}
            if k[0] not in groups: groups[k[0]] = []; order.append(k[0])
            groups[k[0]].append(x)
        picked, depth = [], 0
        while len(picked) < limit and any(len(groups[g]) > depth for g in order):
            for g in order:
                if len(groups[g]) > depth and len(picked) < limit: picked.append(groups[g][depth])
            depth += 1
        taken = collections.Counter(x["survey_group"]["id"] for x in picked)
        return picked, {"basis": basis, "candidates": len(results), "groups": len(order),
                        "coverage": [{"id": g, "name": groups[g][0]["survey_group"]["name"], "taken": taken.get(g, 0), "candidates": len(groups[g])} for g in order if taken.get(g)]}

    def _timeline(self, a):
        from doc_date import period_buckets
        fmt = a.get("format", "text")
        if fmt not in ("text", "json"): raise ValueError("format must be text or json")
        lo, hi = parse_material_bounds(a.get("date_after"), a.get("date_before"))
        window = a.get("window", "quarter")
        buckets = period_buckets(window, lo, hi)
        allowed_paths, company = self._allowed_paths(a)
        ratio = float(a.get("floor_ratio", 0.75))
        if not 0.3 <= ratio <= 1: raise ValueError("floor_ratio must be 0.3..1")
        r = self.ctx["retriever"].timeline(a["query"], buckets, per_bucket=_int(a, "per_period", 3, 1, 8),
                                           path_prefix=self.strip_prefix(a["path"]) if a.get("path") else None, allowed_paths=allowed_paths,
                                           exclude_paths=[self.strip_prefix(p) for p in a.get("exclude_paths", [])],
                                           seen_chunk_ids=a.get("seen_chunk_ids"), same_dir_cap=_int(a, "same_dir_cap", 2, 0, 20),
                                           floor_ratio=ratio, max_chars=a.get("max_chars"), granularity=a.get("granularity", "block"))
        r["window"] = window
        if company: r["company"] = company
        self._structure()
        for row in r["periods"]:
            for x in row["items"]:
                c = self._path_clusters.get(self.strip_prefix(x["path"]))
                x["cluster"] = {"cluster_id": c["cluster_id"], "display_name": c["display_name"], "share": c["share"]} if c else None
        if fmt == "json": return r
        covered = sum(1 for row in r["periods"] if row["items"])
        lines = [f"timeline: {r['query']} | {window} × {len(r['periods'])} 个时间段，{covered} 个有材料 | 最好相关度 {r['best_cosine']}，下限 {r['floor']} | {r['timing']}"]
        if company:
            lines.append(f"公司范围：{company['name']}（{company_scope_text(company)}，{company['notes']} 篇）")
        for row in r["periods"]:
            lines.append(f"\n## {row['period']}（{row['from']} ~ {row['to']}）｜期内笔记 {row['notes_in_period']} 篇，过线 {row['above_floor']} 篇")
            if not row["items"]:
                near = row.get("closest")
                lines.append(f"（{row['note']}" + (f"；最接近：{near['path']}  date={near['doc_date']}  cosine={near['cosine']}" if near else "") + "）")
            for i, x in enumerate(row["items"], 1):
                date = f"{x['doc_date']}({x['doc_date_src']})" if x.get("doc_date") else "—"
                cluster = f"{x['cluster']['display_name']} [{x['cluster']['cluster_id'].split(':', 1)[1]}]" if x.get("cluster") else "—"
                lines.append(f"[{row['period']}·{i}] {x['path']}  date={date}  cosine={x['cosine']}  chunk_id={x['chunk_id']}  cluster={cluster}\n{x['chunk_text'].strip()}")
        lines.append(f"\ncovered_chunk_ids={json.dumps(r['covered_chunk_ids'])}")
        lines.append("每个时间段独立取证、按时间排列，时间段之间不比较分数；日期为材料日期（文件名，其次 frontmatter）；只有修改时间的笔记不进任何时间段。")
        return "\n".join(lines)

    def _relations(self, a):
        fmt = a.get("format", "text")
        if fmt not in ("text", "json"): raise ValueError("format must be text or json")
        limit = _int(a, "limit", 20, 1, 100)
        if a.get("path"):
            nr = self._note_relations()
            r = nr.for_note(self.strip_prefix(a["path"]))
            if r is None: return "该笔记未索引"
            if a.get("increments", True) and r.get("chain"):
                r["chain"]["increments"] = nr.increments(r["chain"])
            return r if fmt == "json" else nr.render_note(r, self.display)
        if a.get("summaries"):
            import brief, relations
            r = relations.summaries(brief.load(), relation_type=a.get("relation_type"), limit=limit)
            return r if fmt == "json" else relations.render_summaries(r)
        if a.get("cluster_id") or a.get("rising"):
            import brief, relations, semantic_api
            d = brief.load()
            if a.get("cluster_id") and semantic_api.is_semantic_ref(a["cluster_id"]):
                return semantic_api.dispatch("relations", {"cluster_id": a["cluster_id"], "limit": limit, "format": fmt}, d)
            r = relations.relations_for(d, a["cluster_id"], other=a.get("other_id"), limit=limit) if a.get("cluster_id") else relations.rising(d, limit=limit)
            r = relations.attach_summaries(d, r)
            return r if fmt == "json" else relations.render(r)
        lo, hi = parse_material_bounds(a.get("date_after"), a.get("date_before"))
        if not a.get("folder") and lo is None and hi is None:
            raise ValueError("give one of: path, cluster_id, rising=true, summaries=true, or folder / date_after / date_before")
        folder = self.strip_prefix(a["folder"]).rstrip("/") if a.get("folder") else None
        nr = self._note_relations()
        rows, truncated = nr.scope(folder, lo, hi, limit=_int(a, "max_notes", 400, 10, 800))
        if not rows: return "范围内没有已索引的笔记（或它们还没有材料日期）"
        r = nr.analyse(rows, link_updates=bool(a.get("link_updates", False)))
        r["scope"] = {"folder": folder, "date_after": lo, "date_before": hi, "truncated": truncated}
        label = f"{folder or '全库'} {lo or '…'}~{hi or '…'}" + ("（只取材料日期最近的一批，范围可再收窄）" if truncated else "")
        return r if fmt == "json" else nr.render(r, self.display, label)


def register(router, ctx, log=print):
    tools = McpTools(ctx)

    def rpc_one(req):
        mid, method, params = req.get("id"), req.get("method"), req.get("params") or {}
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": params.get("protocolVersion") or PROTO,
                    "capabilities": {"tools": {"listChanged": False}}, "serverInfo": {"name": "metalayer", "version": SERVER_VERSION},
                    "instructions": INSTRUCTIONS}}
        if method == "ping": return {"jsonrpc": "2.0", "id": mid, "result": {}}
        if method == "tools/list": return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
        if method == "tools/call":
            name, args = params.get("name"), params.get("arguments") or {}
            try:
                text = tools.call(name, args); err = False
            except Exception as e:
                text, err = f"error: {e}", True; log(f"tool {name} failed: {e}")
            result = {"content": [{"type": "text", "text": json.dumps(text, ensure_ascii=False) if isinstance(text, dict) else text}], "isError": err}
            if isinstance(text, dict): result["structuredContent"] = text
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        if method and method.startswith("notifications/"): return None
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}

    def post(req):
        body = req["body"]
        if body is None: return 400, {"error": "empty"}
        sid = req["headers"].get("Mcp-Session-Id") or uuid.uuid4().hex
        if isinstance(body, list):
            out = [r for r in (rpc_one(b) for b in body) if r is not None]
            return (202, None) if not out else (200, out, "application/json", {"Mcp-Session-Id": sid})
        res = rpc_one(body)
        if res is None: return 202, None
        return 200, res, "application/json", {"Mcp-Session-Id": sid}

    def dashboard_axis(req):
        """Dashboard 的自定义维度轴：给两组锚句，返回全库逐篇分数（顺序同该代语义层的 paths），
        以及公司页提及窗口的分数（顺序同公司数据的 passage.rows；没有时为 null）。只读，不写库。"""
        axis = ctx.get("axis")
        if axis is None: return 503, {"error": "axis_unavailable", "detail": "this server has no note vectors"}
        try:
            import brief
            from axis_service import AxisUnavailable
            graph = brief.load().get("g") or {}
            sem = graph.get("semantic")
            try:
                out = axis.custom_axis(sem, req["body"] or {}, companies=graph.get("companies"))
            except AxisUnavailable as exc:
                return 503, {"error": "axis_unavailable", "detail": str(exc)}
            except ValueError as exc:
                return 400, {"error": "invalid_axis", "detail": str(exc)}
            meta = dict(out["axes"][0])
            for side in ("top", "bottom"):
                meta[side] = [{"i": i, "title": sem["titles"][i], "score": v} for i, v in meta[side]]
            return {"status": "ok", "built": out["built"], "notes": len(sem["paths"]), "axis": meta, "scores": out["scores"]["custom"],
                    "scale": 10000, "passage": out.get("passage"), "fetched_anchor_vectors": out["fetched_anchor_vectors"]}
        except Exception as exc:
            log(f"dashboard axis failed: {exc}")
            return 502, {"error": "axis_failed", "detail": str(exc)[:200]}

    router.add("POST", "/dashboard/axis", dashboard_axis)
    router.add("POST", "/mcp", post)
    router.add("GET", "/mcp", lambda req: (405, {"error": "sse_not_supported"}))
    router.add("DELETE", "/mcp", lambda req: (200, {}))
