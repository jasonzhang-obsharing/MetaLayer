"""按 config 选择向量后端。"""
import os


def make_store(cfg):
    dim = cfg["embedding"]["dimension"]; data_dir = os.path.expanduser(cfg["data_dir"])
    if cfg.get("vector_store", "numpy") == "qdrant":
        from store_qdrant import Store
        q = cfg.get("qdrant", {})
        return Store(data_dir, dim, qdrant_url=q.get("url", "http://127.0.0.1:6333"), collection=q.get("collection", "metalayer_public_chunks"),
                     api_key=os.environ.get("QDRANT_API_KEY"))
    from store import Store
    return Store(data_dir, dim)
