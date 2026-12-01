"""语义层：合成近邻数据上验证分簇、子簇、ID 继承、增量布局、对照与命名（假模型）。不联网，不读磁盘。"""
import collections
import json
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import note_vectors
import semantic_layer as sl
import semantic_labels
import structure_api as api

REV = "a" * 64


def blobs(seed=0, sizes=(120, 90, 60), dim=16, noise=0.25):
    """三团随机向量：同团相似度高。返回 (paths, vecs, truth)。"""
    rng = np.random.default_rng(seed)
    centers = rng.normal(size=(len(sizes), dim))
    paths, vecs, truth = [], [], []
    for g, n in enumerate(sizes):
        for k in range(n):
            v = centers[g] + rng.normal(scale=noise, size=dim)
            paths.append(f"Dir{g}/sub{k % 3}/note-{g}-{k}.md"); vecs.append(v); truth.append(g)
    return paths, np.asarray(vecs, np.float32), truth


def data_for(paths, truth):
    """最小结构快照：每篇笔记带 2–4 个概念，概念按团分组；层级里每团一个叶子簇。"""
    notes, per_note, notes_of, ym = {}, {}, collections.defaultdict(set), {}
    for i, (p, g) in enumerate(zip(paths, truth), start=1):
        notes[i] = {"path": p, "folder": p.rsplit("/", 1)[0], "q": f"2025Q{g + 1}", "title": p.rsplit("/", 1)[-1][:-3], "src": "sellside" if i % 2 else "primary"}
        cs = {f"C{g}a", f"C{g}b", f"C{g}c"} if i % 5 else {f"C{g}a", f"C{g}b", f"C{g}c", "Shared"}
        per_note[i] = cs; ym[i] = (2025, 3 * g + 1)
        for c in cs: notes_of[c].add(i)
    names = sorted(notes_of)
    idx = {n: k for k, n in enumerate(names)}
    nodes = [{"id": f"r{g}", "parent_id": None, "root_id": g, "level": 1, "members": [idx[f"C{g}a"], idx[f"C{g}b"], idx[f"C{g}c"]], "representatives": [idx[f"C{g}a"]],
              "children": [], "concept_count": 3, "display_name": f"链接簇{g}"} for g in range(3)]
    g_ = {"names": names, "nd": [[len(notes_of[n]), 0, 1.0, 0, 0] for n in names], "ed": [],
          "comms": [{"id": 0, "size": len(names), "top": list(range(len(names)))}],
          "hierarchy": {"version": api.VERSION, "structure_revision": REV, "roots": ["r0", "r1", "r2"], "nodes": nodes,
                        "node_paths": [[f"r{names[k][1]}"] if names[k].startswith("C") else ["r0"] for k in range(len(names))], "edges": []}}
    return {"g": g_, "notes": notes, "per_note": per_note, "notes_of": notes_of, "df": {c: len(v) for c, v in notes_of.items()},
            "canon": {c: c for c in names}, "ym": ym, "snapshot_id": "sem-test", "snapshot_revision": REV}


def fake_provider(body):
    members = json.loads(body["messages"][1]["content"])["members"]
    return {"model": body["model"], "choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps({"display_name": "测试主题", "label_status": "supported", "label_evidence": [members[0]["name"]]})}}]}


class SemanticLayerTests(unittest.TestCase):
    def setUp(self):
        import relations
        self.saved = relations.MIN_LEAF_CONCEPTS; relations.MIN_LEAF_CONCEPTS = 2; relations._cache.clear()
        self.paths, self.vecs, self.truth = blobs()
        self.knn = note_vectors.knn_from_vectors(self.paths, self.vecs, k=20)
        self.data = data_for(self.paths, self.truth)
        self.params = {"sub_min_root": 50, "sub_min_size": 8, "k_cluster": 10, "k_layout": 15, "perplexity": 4}

    def tearDown(self):
        import relations
        relations.MIN_LEAF_CONCEPTS = self.saved; relations._cache.clear()

    def test_folder_key_uses_directories_only(self):
        self.assertEqual(sl.folder_of("Script/财报/NVDA 3Q25.md"), "Script/财报")
        self.assertEqual(sl.folder_of("Script/a.md"), sl.folder_of("Script/b.md"))          # 浅层路径不能把文件名算成目录
        self.assertEqual(sl.folder_of("a/b/c/d/e/f/g.md"), "a/b/c/d/e")
        self.assertEqual(sl.folder_of("a/b/c/d/e/f/g.md", 4), "a/b/c/d")
        self.assertEqual(sl.folder_of("root-note.md"), "")

    def test_knn_from_vectors_is_exact_and_excludes_self(self):
        k = self.knn
        self.assertEqual(k["idx"].shape, (270, 20))
        self.assertTrue(all(k["idx"][i, 0] != i for i in range(270)))
        same = np.mean([self.truth[i] == self.truth[k["idx"][i, 0]] for i in range(270)])
        self.assertGreater(same, 0.95)
        self.assertTrue(np.all(np.diff(k["sim"], axis=1) <= 1e-6))

    def test_clusters_match_truth_and_output_shape(self):
        sem = sl.build_semantic(self.data, self.knn, None, params=self.params, log=lambda m: None)
        self.assertEqual(sem["version"], "semantic-clusters-1.0")
        self.assertEqual(sem["stats"]["notes"], 270)
        roots = [n[2] for n in sem["nodes"]]
        pairs = collections.Counter((t, r) for t, r in zip(self.truth, roots))
        purity = sum(max(v for (t, r), v in pairs.items() if r == rr) for rr in set(roots)) / 270
        self.assertGreater(purity, 0.95)
        self.assertGreaterEqual(len(sem["subs"]), 2)                                  # 120 篇的团 ≥ sub_min_root，分出子簇
        self.assertEqual(len(sem["paths"]), len(sem["nodes"]))
        self.assertTrue(all(len(r["hull"]) >= 3 for r in sem["roots"]))
        self.assertTrue(all(r["id"].startswith("s") for r in sem["roots"]))
        self.assertTrue(all(s["id"].startswith(s["root"] + "/") for s in sem["subs"]))
        self.assertIn("ami", sem["contrast"]); self.assertGreater(sem["contrast"]["ami"]["root_vs_link_leaf"], 0.9)
        self.assertEqual(sem["layout_mode"], "tsne_spectral")
        self.assertTrue(np.isfinite(np.array([n[:2] for n in sem["nodes"]])).all())
        big = max(sem["roots"], key=lambda r: r["size"])
        self.assertTrue(big["concept_counts"] and big["reps"] and big["link_groups"])

    def test_members_list_each_notes_graph_concepts(self):
        self.assertEqual(sl.encode_members([{"b", "zz", "a"}, set(), {"c"}], ["a", "b", "c", "d"]), [[0, 1], [], [2]])      # 不在图里的概念（zz）不计；差分编码
        self.assertEqual(sl.encode_members([{"d", "a", "c"}], ["a", "b", "c", "d"]), [[0, 2, 1]])
        sem = sl.build_semantic(self.data, self.knn, None, params=self.params, log=lambda m: None)
        self.assertEqual(sem["members_encoding"], "delta")
        self.assertEqual(len(sem["members"]), len(sem["paths"]))
        names = self.data["g"]["names"]; by_path = {v["path"]: k for k, v in self.data["notes"].items()}
        for path, delta in list(zip(sem["paths"], sem["members"]))[:40]:
            decoded, value = [], 0
            for j, step in enumerate(delta):
                value = step if j == 0 else value + step
                decoded.append(value)
            self.assertEqual(decoded, sorted(decoded))
            expect = sorted(names.index(c) for c in self.data["per_note"].get(by_path[path], ()) if c in names)
            self.assertEqual(decoded, expect)
        self.assertGreater(sum(len(d) for d in sem["members"]), 0)

    def test_second_build_inherits_ids_and_keeps_coordinates(self):
        first = sl.build_semantic(self.data, self.knn, None, params=self.params, log=lambda m: None)
        paths2, vecs2, truth2 = blobs(seed=1, sizes=(120, 90, 60, 12))          # 加一小团新笔记，其余完全相同
        paths2 = self.paths + [p.replace("Dir3", "DirNew") for p in paths2[270:]]
        vecs2 = np.vstack([self.vecs, vecs2[270:]])
        knn2 = note_vectors.knn_from_vectors(paths2, vecs2, k=20)
        data2 = data_for(paths2, self.truth + [0] * 12)
        second = sl.build_semantic(data2, knn2, first, params=self.params, log=lambda m: None)
        st = second["stability"]
        self.assertEqual(st["common_notes"], 270); self.assertEqual(st["new_notes"], 12)
        self.assertGreater(st["same_root_share"], 0.95)
        self.assertEqual(second["layout_mode"], "incremental")
        pos1 = {p: n[:2] for p, n in zip(first["paths"], first["nodes"])}
        moved = sum(1 for p, n in zip(second["paths"], second["nodes"]) if p in pos1 and (abs(n[0] - pos1[p][0]) > 1e-6 or abs(n[1] - pos1[p][1]) > 1e-6))
        self.assertEqual(moved, 0)
        self.assertEqual({r["id"] for r in first["roots"]} & {r["id"] for r in second["roots"]}, {r["id"] for r in first["roots"]})
        third = sl.build_semantic(data2, knn2, second, relayout=True, params=self.params, log=lambda m: None)
        self.assertEqual(third["layout_mode"], "tsne_from_previous")

    def test_labels_with_fake_transport_and_validation(self):
        sem = sl.build_semantic(self.data, self.knn, None, params=self.params, log=lambda m: None)
        named = semantic_labels.ensure_semantic_labels(sem, cache_path=None, request_fn=fake_provider, workers=2)
        self.assertEqual(named["labeling_version"], "semantic-labels-1.0")
        self.assertTrue(all(n["display_name"] == "测试主题" for n in named["roots"] + named["subs"]))
        self.assertEqual(semantic_labels.validate_semantic_labels(named)["labeling_revision"], named["labeling_revision"])
        broken = json.loads(json.dumps(named)); broken["roots"][0]["display_name"] = "改过的名字"
        with self.assertRaises(ValueError): semantic_labels.validate_semantic_labels(broken)
        self.assertEqual(semantic_labels.validate_semantic_labels(sem), {})
        self.assertNotIn("display_name", sem["roots"][0])                       # 原输入未被改动
        with self.assertRaises(semantic_labels.LabelingError):
            semantic_labels.ensure_semantic_labels(sem, cache_path=None, request_fn=lambda body: (_ for _ in ()).throw(RuntimeError("down")), workers=1)

    def test_second_build_keeps_semantic_names_without_calls(self):
        """成员基本不变的语义簇沿用上一代名称；新出现的簇才调用模型。"""
        first = sl.build_semantic(self.data, self.knn, None, params=self.params, log=lambda m: None)
        named = semantic_labels.ensure_semantic_labels(first, cache_path=None, request_fn=fake_provider, workers=2)
        paths2, vecs2, _ = blobs(seed=1, sizes=(120, 90, 60, 12))
        paths2 = self.paths + [p.replace("Dir3", "DirNew") for p in paths2[270:]]
        vecs2 = np.vstack([self.vecs, vecs2[270:]])
        knn2 = note_vectors.knn_from_vectors(paths2, vecs2, k=20)
        second = sl.build_semantic(data_for(paths2, self.truth + [0] * 12), knn2, named, params=self.params, log=lambda m: None)
        calls, stats = [], {}
        def counted(body):
            calls.append(body)
            return fake_provider(body)
        again = semantic_labels.ensure_semantic_labels(second, cache_path=None, request_fn=counted, workers=2, previous=named, stats=stats)
        total = len(again["roots"]) + len(again["subs"])
        self.assertLess(len(calls), total)
        self.assertGreater(stats["reused"], 0)
        self.assertEqual(stats["reused"] + stats["model"] + stats["cache"], total)
        self.assertEqual(semantic_labels.validate_semantic_labels(again)["labeling_revision"], again["labeling_revision"])
        self.assertEqual(again["labeling_reuse_policy"], "label-reuse-1.0")
        reused = [n for n in again["roots"] + again["subs"] if n.get("label_reused_from")]
        self.assertLessEqual(len(reused), stats["reused"])           # 输入与命名时完全相同的簇不记来源（名称本来就对应这份输入）
        broken = json.loads(json.dumps(again)); broken["roots"][0]["label_reused_from"] = "zz"
        broken["labeling_revision"] = semantic_labels.labels_revision(broken)
        with self.assertRaises(ValueError): semantic_labels.validate_semantic_labels(broken)
        no_reuse = semantic_labels.ensure_semantic_labels(second, cache_path=None, request_fn=counted, workers=2, previous=named, reuse=False)
        self.assertFalse(any(n.get("label_reused_from") for n in no_reuse["roots"] + no_reuse["subs"]))

    def test_audit_sections_and_semantic_api(self):
        sem = sl.build_semantic(self.data, self.knn, None, params=self.params, log=lambda m: None)
        sections = sl.audit_sections(sem, self.data)
        for k in ("semantic_contrast", "misfiled", "hubs", "near_duplicates", "rising_relations"): self.assertIn(k, sections)
        import semantic_api
        d = dict(self.data); d["g"] = dict(self.data["g"], semantic=sem)
        self.assertTrue(semantic_api.available(d))
        listing = semantic_api.clusters(d, {"limit": 10})
        self.assertEqual(listing["total"], len(sem["roots"])); self.assertEqual(listing["view"], "semantic")
        ref = listing["items"][0]["cluster_id"]
        self.assertTrue(semantic_api.is_semantic_ref(ref)); self.assertFalse(semantic_api.is_semantic_ref(REV + ":r0"))
        detail = semantic_api.cluster(d, {"cluster_id": ref})
        self.assertEqual(detail["size"], listing["items"][0]["size"]); self.assertIn("related_clusters", detail)
        self.assertEqual(len(semantic_api.paths_of(d, semantic_api.resolve(d, ref))), detail["size"])
        self.assertEqual(len(semantic_api.note_ids_of(d, semantic_api.resolve(d, ref))), detail["size"])
        subs = semantic_api.clusters(d, {"parent_id": ref, "limit": 10})
        self.assertEqual(subs["total"], detail["child_count"])
        with self.assertRaises(api.StructureError): semantic_api.resolve(d, "b" * 64 + ":s0")
        with self.assertRaises(api.StructureError): semantic_api.resolve(d, REV + ":s99")
        dist = semantic_api.distribution(d, self.data["notes_of"]["C0a"])
        self.assertEqual(dist["covered"], 120); self.assertGreater(dist["roots"][0]["share"], 0.9)
        text = semantic_api.dispatch("clusters", {}, d); self.assertIn("语义簇", text)
        self.assertIn("语义视角", semantic_api.render_distribution(dist))
        import evolve2
        r = evolve2.evolve(d, "cluster", ref, min_total=3)
        self.assertEqual(r["membership"], "semantic_cluster"); self.assertEqual(r["notes"], detail["size"])


if __name__ == "__main__": unittest.main()
