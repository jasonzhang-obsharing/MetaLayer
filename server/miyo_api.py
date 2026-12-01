"""Miyo 兼容 API（/v0/*）。契约从 Obsidian Copilot 插件逆向：字段名、状态枚举、404 detail 文本都按它读的来。"""
import os, time, json, threading, urllib.request
from mcp_http import parse_date_bounds, line_page


def search_filters(body):
    """Accept documented object filters and explicit legacy field/value entries."""
    allowed = {"path", "mtime_after", "mtime_before", "variants"}
    out = {k: body[k] for k in allowed if k in body}
    filters = body.get("filters") or {}
    if isinstance(filters, list):
        merged = {}
        for item in filters:
            if not isinstance(item, dict): raise ValueError("filters entries must be objects")
            if "field" in item:
                if set(item) - {"field", "value", "operator"}: raise ValueError("unknown filter key")
                if item.get("operator") not in (None, "eq", "prefix", "gte", "lte"):
                    raise ValueError("unsupported filter operator")
                field = item["field"]
                valid_ops = {"path": (None, "eq", "prefix"), "mtime_after": (None, "gte"), "mtime_before": (None, "lte"), "variants": (None,)}
                if field not in valid_ops or item.get("operator") not in valid_ops[field]:
                    raise ValueError("unsupported filter field/operator")
                merged[field] = item.get("value")
            else:
                if set(item) - allowed: raise ValueError("unknown filter key")
                merged.update(item)
        filters = merged
    if not isinstance(filters, dict): raise ValueError("filters must be an object or list")
    unknown = set(filters) - allowed
    if unknown: raise ValueError("unknown filter keys: " + ", ".join(sorted(unknown)))
    for k, v in filters.items():
        if k in out and out[k] != v: raise ValueError(f"conflicting {k} filter")
        out[k] = v
    return out


def file_date_bound(value, upper=False):
    """File enumeration also preserves the legacy epoch seconds/milliseconds form."""
    if value is None or value == "": return None
    try: number = float(value)
    except (ValueError, TypeError):
        return parse_date_bounds(None, value)[1] if upper else parse_date_bounds(value, None)[0]
    return number / 1000 if number > 1e11 else number

STATUS_INDEXED, STATUS_PENDING, STATUS_MISSING, STATUS_EXCLUDED = "indexed", "pending", "missing", "excluded"


def register(router, ctx, log=print):
    cfg, store, rt, ix = ctx["cfg"], ctx["store"], ctx["retriever"], ctx["indexer"]
    vault = os.path.expanduser(cfg["vault_path"]); folder = cfg["folder_name"]
    model_label = f"cloud/api.voyageai.com/v1/{cfg['embedding']['model']}"

    def norm_rel(p):
        """Copilot 传来的路径可能带文件夹前缀、可能是绝对路径。统一成库内相对路径。"""
        if not p: return ""
        p = p.replace("\\", "/")
        if p.startswith(vault.rstrip("/") + "/"): p = p[len(vault.rstrip("/")) + 1:]
        for pre in (folder + "/", folder.lower() + "/"):
            if p.lower().startswith(pre.lower()): p = p[len(pre):]; break
        return p.lstrip("/")

    def is_our_folder(path=None, name=None):
        if name and name.lower() == folder.lower(): return True
        if path:
            p = os.path.expanduser(path).rstrip("/")
            return p.lower() == vault.rstrip("/").lower() or os.path.basename(p).lower() == folder.lower()
        return False

    def to_miyo(x, score):
        """把检索结果换成 Copilot 读取的形状。score 落在 [0.5, 1]，避免被相似度阈值过滤。"""
        return {"path": x["path"], "score": round(score, 4), "title": x["title"], "mtime": x["mtime"], "ctime": None,
                "file_name": x["file_name"], "chunk_index": x["chunk_index"], "total_chunks": x["total_chunks"],
                "metadata": {"how": x.get("how"), "cosine": x.get("cosine", x.get("score"))}, "embedding_model": model_label,
                "chunk_id": x.get("chunk_id", f"{x['path']}#{x['chunk_index']}"), "start": x.get("start"), "end": x.get("end"),
                "tags": None, "extension": "md", "created_at": None, "nchars": x["nchars"],
                "chunk_text": x["chunk_text"], "snippet": x["snippet"], "id": f"{x['path']}#{x['chunk_index']}"}

    def rank_scores(results, key="fused"):
        if not results: return []
        vals = [r[key] for r in results]; lo, hi = min(vals), max(vals)
        return [0.5 + 0.5 * ((r[key] - lo) / (hi - lo) if hi > lo else 1.0) for r in results]

    # ---------- health / folder ----------
    def health(req):
        st = ctx["status_fn"]()
        return {"status": "ok", "service": "running", "qdrant": "not_applicable", "llama_server": "not_applicable",
                "llama_server_idle": False, "llama_server_idle_enabled": False, "model_download_progress": None,
                "embedding_model": model_label, "gpu_variant": None, "gpu_variant_reason": None, "metalayer": st}

    def get_folder(req):
        if is_our_folder(req["query"].get("path"), req["query"].get("name") or req["query"].get("folder_name")):
            return {"name": folder, "path": vault, "status": "registered", "file_count": store.stats()["notes"]}
        return 404, {"detail": "Folder not registered"}

    def add_folder(req):
        b = req["body"] or {}
        if is_our_folder(b.get("path"), b.get("name")):
            return 201, {"name": folder, "path": vault, "status": "registered"}
        return 400, {"detail": f"This server serves only '{folder}'"}

    def scan(req):
        b = req["body"] or {}
        if b.get("force"): ctx["reindex_fn"](full=False)
        return {"status": "scanning" if b.get("force") else "ok", "path": vault}

    # ---------- search / related ----------
    def search(req):
        b = req["body"] or {}
        q = (b.get("query") or "").strip()
        if not q: return 400, {"detail": "query required"}
        t0 = time.time()
        sc = cfg.get("search", {})
        try:
            limit = int(b.get("limit") or 10)
            f = search_filters(b)
            ma, mb = parse_date_bounds(f.get("mtime_after"), f.get("mtime_before"))
            r = rt.search(q, limit=limit, path_prefix=norm_rel(f.get("path")) or None,
                          mtime_after=ma, mtime_before=mb, variants=f.get("variants"), per_note=1,
                          granularity=(sc.get("granularity") or {}).get("copilot", "block"), rerank=bool((sc.get("rerank") or {}).get("copilot", False)))
        except (ValueError, TypeError) as e:
            return 400, {"detail": str(e)}
        res = [to_miyo(x, s) for x, s in zip(r["results"], rank_scores(r["results"]))]
        return {"results": res, "query": q, "count": len(res), "execution_time_ms": int((time.time() - t0) * 1000),
                "timing": r["timing"], "terms": r.get("terms"),
                **{k: r.get(k) for k in ("query_count", "rerank_applied", "errors", "graph")}}

    def related_for(rel, limit):
        n = store.note_by_path(rel)
        if not n: return {"status": "no_usable_context", "results": [], "reason": "not_indexed"}
        out = rt.related(rel, limit=limit)
        if not out: return {"status": "no_usable_context", "results": []}
        return {"status": "ok", "results": [to_miyo(x, s) for x, s in zip(out, rank_scores(out, key="score"))]}

    def recommend(req):
        b = req["body"] or {}
        paths = b.get("file_paths") or ([b["file_path"]] if b.get("file_path") else [])
        if not paths: return 400, {"detail": "file_paths required"}
        return related_for(norm_rel(paths[0]), int(b.get("limit") or 10))

    def search_related(req):
        b = req["body"] or {}
        if not b.get("file_path"): return 400, {"detail": "file_path required"}
        return related_for(norm_rel(b["file_path"]), int(b.get("limit") or 10))

    # ---------- files ----------
    def file_status(req):
        rel = norm_rel(req["query"].get("file_path", ""))
        if not rel: return 400, {"detail": "file_path required"}
        ap = os.path.join(vault, rel)
        if not ix.match.allowed(rel):
            return {"status": STATUS_EXCLUDED, "file_path": rel, "reason": "matched exclude pattern", "rule": "config.index.exclude", "total_chunks": 0}
        n = store.note_by_path(rel)
        if n: return {"status": STATUS_INDEXED, "file_path": rel, "total_chunks": n["chunk_count"], "indexed": True}
        if os.path.exists(ap): return {"status": STATUS_PENDING, "file_path": rel, "total_chunks": 0}
        return {"status": STATUS_MISSING, "file_path": rel, "total_chunks": 0}

    def files(req):
        q = req["query"]; sql = "SELECT path, title, mtime, size, chunk_count, indexed_at FROM notes WHERE 1=1"; args = []
        if q.get("title"): sql += " AND title LIKE ?"; args.append(f"%{q['title']}%")
        if q.get("file_path"):
            prefix = norm_rel(q["file_path"]).rstrip("/")
            sql += " AND substr(path,1,?) = ?"; args.extend((len(prefix), prefix))
        try:
            ma, mb = file_date_bound(q.get("mtime_after")), file_date_bound(q.get("mtime_before"), True)
            if ma is not None and mb is not None and ma > mb: raise ValueError("invalid mtime interval")
        except (ValueError, TypeError) as e: return 400, {"detail": str(e)}
        if ma is not None: sql += " AND mtime >= ?"; args.append(ma)
        if mb is not None:
            # Calendar dates use exclusive next midnight; legacy numeric timestamps stay inclusive.
            op = "<" if isinstance(q.get("mtime_before"), str) and "-" in q["mtime_before"] else "<="
            sql += f" AND mtime {op} ?"; args.append(mb)
        order = "mtime DESC" if (q.get("order_by") or "mtime").startswith("mtime") else "title ASC"
        lim, off = int(q.get("limit") or 100), int(q.get("offset") or 0)
        total = store.cx.execute("SELECT COUNT(*) FROM (" + sql + ")", args).fetchone()[0]
        rows = store.cx.execute(sql + f" ORDER BY {order} LIMIT ? OFFSET ?", args + [lim, off]).fetchall()
        items = [{"path": f"{folder}/{p}", "file_name": os.path.basename(p), "title": t, "mtime": int(m * 1000), "size": sz,
                  "total_chunks": c, "indexed_at": ia, "status": STATUS_INDEXED} for p, t, m, sz, c, ia in rows]
        return {"files": items, "results": items, "count": len(items), "total": total, "offset": off, "limit": lim}

    def documents(req):
        rel = norm_rel(req["query"].get("path", "")); n = store.note_by_path(rel)
        if not n: return 404, {"detail": "not indexed"}
        chs = [{"chunk_index": idx, "start": s, "end": e, "id": f"{folder}/{rel}#{idx}"} for cid, idx, s, e, _ in store.note_chunks(n["id"])]
        return {"path": f"{folder}/{rel}", "documents": chs, "chunks": chs, "total_chunks": len(chs)}

    def file_content(req):
        rel = norm_rel(req["query"].get("path") or req["query"].get("file_path") or "")
        t = rt.note_text(rel)
        if t is None: return 404, {"detail": "not found"}
        try: t = line_page(t, req["query"].get("offset"), req["query"].get("limit"))
        except (ValueError, TypeError) as e: return 400, {"detail": str(e)}
        return {"path": f"{folder}/{rel}", "content": t, "nchars": len(t)}

    def parse_doc(req):
        up = cfg.get("miyo_upstream")
        if not up: return 501, {"detail": "parse-doc not available", "error_code": "not_implemented"}
        try:
            headers = {"Content-Type": "application/json"}
            upstream_token = os.environ.get("MIYO_UPSTREAM_TOKEN")
            if upstream_token:
                headers["Authorization"] = "Bearer " + upstream_token
            r = urllib.request.Request(up.rstrip("/") + "/v0/parse-doc", data=req["raw"], method="POST", headers=headers)
            with urllib.request.urlopen(r, timeout=120) as resp:
                return resp.status, resp.read(), resp.headers.get("content-type", "application/json")
        except urllib.error.HTTPError as e:
            return e.code, e.read(), "application/json"
        except Exception as e:
            return 502, {"detail": f"miyo upstream unavailable: {e}"}

    router.add("GET", "/v0/health", health)
    router.add("GET", "/v0/folder", get_folder)
    router.add("POST", "/v0/folder", add_folder)
    router.add("POST", "/v0/scan", scan)
    router.add("POST", "/v0/search", search)
    router.add("POST", "/v0/recommend", recommend)
    router.add("POST", "/v0/search/related", search_related)
    router.add("GET", "/v0/folder/file-status", file_status)
    router.add("GET", "/v0/folder/files", files)
    router.add("GET", "/v0/folder/files-detailed", files)
    router.add("GET", "/v0/folder/documents", documents)
    router.add("GET", "/v0/file/content", file_content)
    router.add("POST", "/v0/parse-doc", parse_doc)
