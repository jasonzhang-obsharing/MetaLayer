"""Dashboard 页面模板的静态检查：语义地图每种着色方式都有图例，切换着色时图例与簇列表一起重建，链接簇沿用图谱页的颜色，
点选笔记的面板带色块。只读模板文件，不启动浏览器、不联网、不监听端口；本机有 node 时另做一次语法检查。"""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

TPL = Path(__file__).resolve().parent / "tpl"


class DashboardTemplateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (TPL / "shell.html").read_text(encoding="utf-8")
        cls.js = (TPL / "app.js").read_text(encoding="utf-8")

    def test_legend_and_tree_containers_exist(self):
        for element_id in ("smode", "slegend", "sclusters", "sside", "glegend"):
            self.assertIn(f'id="{element_id}"', self.html)

    def test_every_colour_mode_is_named_and_explained(self):
        options = re.search(r'<select id="smode">(.*?)</select>', self.html, re.S).group(1)
        modes = re.findall(r'<option value="([^"]+)">', options)
        self.assertEqual(modes, ["root", "sub", "link", "src", "year"])
        names = re.search(r"const MODE_NAME = \{(.*?)\};", self.js, re.S).group(1)
        for mode in modes:
            self.assertRegex(names, rf"\b{mode}:")
        groups = self.js[self.js.index("function legendGroups()"):self.js.index("function buildLegend()")]
        for mode in ("src", "year", "link"):            # root / sub 的色块在簇列表里，图例框只给说明
            self.assertIn(f'mode === "{mode}"', groups)
        legend = self.js[self.js.index("function buildLegend()"):self.js.index("function syncAxisUi()")]
        self.assertIn("curAxis()", legend)               # 维度着色有自己的图例说明
        self.assertIn("focusKey", legend)                # 点图例项只突出这一类

    def test_mode_change_rebuilds_legend_and_tree(self):
        handler = re.search(r'getElementById\("smode"\)\.onchange = e => \{(.*?)\};', self.js).group(1)
        for call in ("buildLegend()", "buildTree()", "draw()"):
            self.assertIn(call, handler)

    def test_tree_swatches_follow_the_colour_mode(self):
        tree = self.js[self.js.index("function buildTree()"):self.js.index("function buildContrast()")]
        self.assertIn('mode === "root"', tree)
        self.assertIn('mode === "sub"', tree)
        self.assertIn("transparent", tree)               # 与地图着色不对应时色块留空，不暗示颜色含义

    def test_link_mode_shares_graph_tab_colours(self):
        self.assertRegex(self.js, r"const linkCol = k => \{ const n = linkNode\(k\); return n \? hierarchyColor\(n\)")
        self.assertIn("linkCol(n[6])", self.js)

    def test_note_panel_shows_swatches(self):
        note = self.js[self.js.index("function selectNote("):]
        note = note[:note.index("\n  function ", 10)]
        self.assertGreaterEqual(note.count('class="sw"'), 1)
        for label in ("来源", "语义大簇", "链接簇"):
            self.assertIn(label, note)

    def test_counts_do_not_wrap(self):
        rule = re.search(r"\.cnt\{[^}]*\}", self.html).group(0)
        self.assertIn("white-space:nowrap", rule)

    def test_cross_page_is_wired(self):
        self.assertIn('["cross","对照"]', self.js)
        for element_id in ("pg-cross", "xtabs", "xcvC", "xcvN", "xcvD", "xmatrix", "xlegend", "xside", "xq"):
            self.assertIn(f'id="{element_id}"', self.html)
        tabs = re.search(r'<div id="xtabs">(.*?)</div>', self.html, re.S).group(1)
        self.assertEqual(re.findall(r'data-v="([^"]+)"', tabs), ["side", "matrix", "deck"])   # 并排联动是默认，矩阵做总览，双层视图做辅助
        cross = self.js[self.js.index("/* ---------- 对照："):]
        self.assertIn("SM.members", cross); self.assertIn("members.length !== SM.nodes.length", cross)      # 旧代结构没有对照数据时给出说明，不报错
        self.assertIn("window.crossOpen", cross)
        self.assertIn('data-cross="${i}"', self.js); self.assertIn('data-cross-note="${i}"', self.js)       # 图谱页与语义地图页可以跳过来

    def test_plain_drag_brushes_and_can_switch_to_panning(self):
        self.assertIn('id="xdrag"', self.html)
        modes = re.findall(r'data-m="([^"]+)"', self.html)
        self.assertEqual(modes, ["brush", "pan"])                                 # 默认拖动 = 框选
        cross = self.js[self.js.index("/* ---------- 对照："):]
        self.assertIn('dragMode = "brush"', cross)
        self.assertIn('brush: (dragMode === "brush") !== e.shiftKey', cross)      # Shift 临时反向
        self.assertIn("if (!out.length) this.draw();", cross)                     # 空框选不留残影

    def test_dimension_trend_is_shared_by_three_pages(self):
        self.assertIn("function dimensionTrend(noteIdx)", self.js)
        self.assertIn("window.semanticAxes = axes; window.semanticYM = YM;", self.js)
        trend = self.js[self.js.index("function dimensionTrend(noteIdx)"):self.js.index("/* ---------- 时间演变")]
        for needle in ("hist.length >= 3", "1.96 *", ">= 2", "length >= 5"):        # 自身历史、95% 区间、偏离标记、每季最少篇数
            self.assertIn(needle, trend)
        evolution = self.js[self.js.index("function loadEvo(name)"):self.js.index("onShow.evolution")]
        self.assertIn("dimensionTrend(XIDX.notesOf(i))", evolution)
        self.assertIn("function axisTrend(c) { const t = dimensionTrend(membersOf(c));", self.js)
        cross = self.js[self.js.index("/* ---------- 对照："):]
        self.assertIn("dimensionTrend(ns)", cross)
        self.assertIn("function selectFolder(path)", cross)                       # 对照页可按目录选中

    def test_note_concept_index_is_shared_and_lazy(self):
        index = self.js[self.js.index("const XIDX = (() => {"):self.js.index("function dimensionTrend(noteIdx)")]
        self.assertIn("if (mem || !ok) return;", index)
        self.assertIn("MEM = XIDX.members(); C2N = XIDX.byConcept();", self.js)

    def test_deck_view_is_driven_by_dragging_not_sliders(self):
        section = self.html[self.html.index('id="pg-cross"'):self.html.index('<section id="pg-evolution"')]
        self.assertNotIn('type="range"', section)
        cross = self.js[self.js.index("/* ---------- 对照："):]
        deck = cross[cross.index("const deck = {"):cross.index("function pickDeck")]
        for needle in ("pointerdown", "pointermove", "pointerup", "deck.yaw", "deck.tilt", "dblclick"):
            self.assertIn(needle, deck)

    def test_deck_keeps_every_point_and_full_cluster_names(self):
        cross = self.js[self.js.index("/* ---------- 对照："):]
        deck = cross[cross.index("const deck = {"):cross.index("function pickDeck")]
        self.assertIn("function rimFrame(v)", deck)                                # 双层视图单独取景：框外的小簇收进平面边缘，不再丢点
        self.assertIn("const q = norm(v, v.xf(i), v.yf(i)), p = proj(q[0], q[1], top);", deck)
        self.assertNotIn("q[0] < -1.05", deck)
        self.assertIn("short(lname(c.k), 18)", deck); self.assertIn("cenS.forEach(c => lab(", deck)
        self.assertIn("g.measureText(s).width", cross)                            # 标签按实际字宽防重叠

    def test_terrain_views_are_wired(self):
        for sw, values in (("gview", ["flat", "terrain"]), ("sview", ["flat", "terrain", "strata"])):
            block = re.search(rf'<span class="tsw" id="{sw}"[^>]*>(.*?)</span>', self.html, re.S).group(1)
            self.assertEqual(re.findall(r'data-v="([^"]+)"', block), values)       # 平面照旧，地形与时间地层可切换
        deck = re.search(r'<span class="tsw" id="xdmode">(.*?)</span>', self.html, re.S).group(1)
        self.assertEqual(re.findall(r'data-d="([^"]+)"', deck), ["flat", "terrain"])
        for element_id in ("gterrain", "gt-opts", "gt-cv", "gt-side", "sterrain", "st-opts", "st-cv", "st-side", "xcvD", "xcvDT", "xdtheme"):
            self.assertIn(f'id="{element_id}"', self.html)
        for rule in ("#pg-graph.tmode #glay", "#pg-semantic.tmode #slay", '#x-deck[data-mode="terrain"] #xcvD'):
            self.assertIn(rule, self.html)
        terrain = self.js[self.js.index("const TERRAIN = (() => {"):self.js.index("/* ---------- 对照：")]
        for needle in ("EL_MIN = 24 * Math.PI / 180", "EL_MAX = 80 * Math.PI / 180", "function territoryRings(", "function frameRim(",
                       '"metalayer.terrain.theme"', "night:", "paper:", "const Mountains = {", "const Landscape = {", "const Strata = {", "function makeDeck(api)"):
            self.assertIn(needle, terrain)
        for key in ('"metalayer.gview"', '"metalayer.sview"', '"metalayer.deckmode"'):
            self.assertIn(key, self.js)
        cross = self.js[self.js.index("/* ---------- 对照："):]
        self.assertIn("TERRAIN.makeDeck({", cross)
        self.assertIn('if (deckMode === "terrain") tdeck.draw(); else drawDeck();', cross)
        self.assertIn("state: () => St", cross)                                   # 地形双层沿用对照页的选中状态与右栏

    def test_terrain_every_point_is_drawn_and_pickable(self):
        terrain = self.js[self.js.index("const TERRAIN = (() => {"):self.js.index("/* ---------- 对照：")]
        self.assertIn("class PtSet {", terrain); self.assertIn("function bucketPoints(rings, xs, ys, n)", terrain)       # 点按所在的那一圈等高线穿插着画，远处的点被近处的山挡住
        self.assertIn("function drawRings(cam, rings, z0, relief, styleOf, after)", terrain)
        for scene, kind in (("const Mountains = {", '"concept", N'), ("const Landscape = {", '"note", Q.n'), ("function makeDeck(api)", '"note", Q.n')):
            block = terrain[terrain.index(scene):]
            self.assertIn(f"new PtSet({kind}", block[:block.index("draw(cam, pick)")])
        self.assertIn("S.nearest(mx, my, 8)", terrain); self.assertIn('className = "t-hov"', terrain)                        # 悬停取最近的点并在点上画圈
        self.assertIn('Math.round((s && s.kind !== "concept" ? 40 : 26) * cam.k * cam.k)', terrain)                     # 放大后标签越标越多
        self.assertIn('key: "unit", label: "起山"', terrain); self.assertIn('["leaf", "子簇"]', terrain); self.assertIn('["sub", "子簇"]', terrain)
        self.assertIn("function resolveObject(v)", terrain); self.assertIn('dl.id = "t-olist"', terrain)                    # 找：语义大簇、子簇、概念、目录
        self.assertIn('if (e.key === "Enter") apply();', terrain)
        strata = terrain[terrain.index("const Strata = {"):terrain.index("/* ================= 视图宿主")]
        self.assertIn("全部语义大簇（${roots.length} 个", strata); self.assertNotIn(".slice(0, 14)", strata)                     # 时间地层列出全部大簇，不再只列最大的 14 个
        self.assertIn("selectObject(o)", strata); self.assertIn("dimensionTrend(s.notes)", strata)
        self.assertIn("function subsByRecency(s)", terrain)
        self.assertIn("function isolated(vi, kind", terrain); self.assertIn("const bench = ", terrain)
        cross = self.js[self.js.index("/* ---------- 对照："):]
        self.assertIn("pickNote: i => selectNote(i)", cross)

    def test_time_granularity_switch_reaches_every_time_view(self):
        self.assertIn('<span class="grain" id="grain"', self.js); self.assertIn('<button data-g="quarter">季</button><button data-g="month">月</button>', self.js)
        self.assertIn('document.querySelectorAll("#nav button[data-p]").forEach(b => b.onclick = () => go(b.dataset.p));', self.js)   # 页面按钮与粒度按钮分开绑定
        self.assertIn('localStorage.getItem("metalayer.grain")', self.js)
        trend = self.js[self.js.index("function dimensionTrend(noteIdx)"):self.js.index("/* ---------- 时间演变")]
        self.assertIn("GRAIN.key(YM[i])", trend); self.assertIn(".slice(-GRAIN.max())", trend); self.assertNotIn('"Q" +', trend)
        evo = self.js[self.js.index("const EVO_M = D.evo_m"):self.js.index("onShow.evolution")]
        self.assertIn("function evoMonths(i)", evo); self.assertIn("GRAIN.month()", evo)
        terrain = self.js[self.js.index("const TERRAIN = (() => {"):self.js.index("/* ---------- 对照：")]
        self.assertIn("CDATA.grain === GRAIN.get()", terrain); self.assertIn("D.evo_m", terrain); self.assertIn("const per = () =>", terrain)
        strata = terrain[terrain.index("const Strata = {"):terrain.index("/* ================= 视图宿主")]
        self.assertIn("P.list.slice(-(+this.st.nq))", strata); self.assertNotIn("Q.quarters.slice", strata)
        self.assertIn("GRAIN.on(() => { CDATA = null;", terrain)
        self.assertIn("GRAIN.on(() => { if (selCluster) showCluster(selCluster); });", self.js)
        self.assertIn("GRAIN.on(() => { if (inited && St.kind !== null) renderSide(); });", self.js)
        self.assertIn("nav.tabs .grain{", self.html)

    def test_terrain_time_axis_uses_material_dates_only(self):
        terrain = self.js[self.js.index("const TERRAIN = (() => {"):self.js.index("/* ---------- 对照：")]
        self.assertIn('const AXS = SM.axes && SM.axes.status === "ok"', terrain); self.assertIn("(AXS && AXS.ym)", terrain)   # 季度取自结构层的材料日期
        self.assertNotIn("mtime", terrain)
        self.assertIn("不用文件修改时间", terrain)

    def test_rank_page_is_wired(self):
        pages = re.search(r"const PAGES = \[(.*?)\];", self.js).group(1)
        self.assertIn('["evolution","演变"],["rank","排行"]', pages)                # 排行页紧跟在演变页之后
        self.assertIn('<section id="pg-rank">', self.html)
        for element_id in ("rk-kind", "rk-axis", "rk-period", "rk-within", "rk-sort", "rk-minn", "rk-limit", "rk-run", "rk-out", "rk-stat"):
            self.assertIn(f'id="{element_id}"', self.html)
        kinds = re.search(r'<span class="tsw" id="rk-kind">(.*?)</span>', self.html, re.S).group(1)
        self.assertEqual(re.findall(r'data-v="([^"]+)"', kinds), ["concept", "semantic", "cluster", "folder", "note", "day", "week", "month"])
        sorts = re.search(r'<span class="tsw" id="rk-sort">(.*?)</span>', self.html, re.S).group(1)
        self.assertEqual(re.findall(r'data-v="([^"]+)"', sorts), ["value", "bound", "change", "z"])
        self.assertIn("const RANK = (() => {", self.js)
        rank = self.js[self.js.index("const RANK = (() => {"):]
        rank = rank[:rank.index("\n})();") + 6]
        self.assertIn("function rankObjects(", rank)
        self.assertIn("window.rankObjects = rankObjects;", rank)                  # 控制台与检查脚本可直接调用
        self.assertIn("onShow.rank = () =>", rank)
        self.assertIn("GRAIN.on(() => { if (!inited) return; fillPeriods();", rank)  # 时间粒度切换时期的下拉随之更新
        self.assertIn("z[i] = (v / 10000 - mean) / sd;", rank)                    # 排行用绝对位置：只减全库均值，不扣来源基准，与 MCP 同一口径
        self.assertNotIn("bl[SRC[k]]", rank)                                      # 来源基准不参与排行页的读数
        self.assertIn("window.semanticAxes", rank); self.assertIn("window.semanticAddAxis", rank)   # 自定义维度与语义地图页、公司页共用
        self.assertIn("MIN_N = { concept: 10, semantic: 5, cluster: 5, folder: 5, note: 1, day: 1, week: 2, month: 3 }", rank)
        self.assertIn("sd > se ? sd : se", rank)                                  # 相对自身历史的分母取历史标准差与当期标准误中较大的一个
        self.assertIn('names.join("＝")', rank)                                   # 成员相同的对象合成一行
        self.assertIn("读数量的是措辞偏向，不是立场", rank)

    def test_javascript_parses(self):
        node = shutil.which("node") or next((p for p in ("/opt/homebrew/bin/node", "/usr/local/bin/node") if Path(p).is_file()), None)
        if not node:
            self.skipTest("node is not installed")
        done = subprocess.run([node, "--check", str(TPL / "app.js")], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr[-400:])


if __name__ == "__main__":
    unittest.main()
