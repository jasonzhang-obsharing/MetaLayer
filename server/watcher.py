"""文件监听：watchdog 收事件 → 每路径 debounce → 批量交给 Indexer；删除与改名同步处理。"""
import os, time, threading, collections
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler


class Watcher(FileSystemEventHandler):
    def __init__(self, cfg, indexer, store, log=print, on_batch=None):
        self.cfg, self.ix, self.store, self.log, self.on_batch = cfg, indexer, store, log, on_batch
        self.vault = os.path.expanduser(cfg["vault_path"]); self.debounce = cfg["index"].get("debounce_seconds", 10)
        self.pending = {}                 # rel → deadline
        self.deleted = set(); self.lock = threading.Lock(); self.stop = threading.Event()
        self.changed_since_rebuild = 0; self.last_flush = None

    def _rel(self, p):
        try: r = os.path.relpath(p, self.vault).replace(os.sep, "/")
        except ValueError: return None
        return r if (r.endswith(".md") and self.ix.match.allowed(r)) else None

    def on_any_event(self, ev):
        if ev.is_directory: return
        et = ev.event_type
        with self.lock:
            if et in ("created", "modified", "closed"):
                r = self._rel(ev.src_path)
                if r: self.pending[r] = time.time() + self.debounce; self.deleted.discard(r)
            elif et == "deleted":
                r = self._rel(ev.src_path)
                if r: self.deleted.add(r); self.pending.pop(r, None)
            elif et == "moved":
                r0 = self._rel(ev.src_path); r1 = self._rel(getattr(ev, "dest_path", ""))
                if r0: self.deleted.add(r0); self.pending.pop(r0, None)
                if r1: self.pending[r1] = time.time() + self.debounce; self.deleted.discard(r1)

    def _tick(self):
        while not self.stop.is_set():
            time.sleep(2)
            now = time.time()
            with self.lock:
                ready = [r for r, d in self.pending.items() if d <= now]
                for r in ready: self.pending.pop(r, None)
                gone = list(self.deleted); self.deleted.clear()
            if not ready and not gone: continue
            try:
                n_del = sum(1 for r in gone if self.store.delete_note(r))
                notes = [n for n in (self.ix.read_note(r) for r in ready) if n and self.ix.needs_index(n)]
                n_idx = self.ix.index_notes(notes) if notes else 0
                self.store.flush()
                self.changed_since_rebuild += n_idx + n_del; self.last_flush = time.time()
                if n_idx or n_del:
                    self.log(f"watch: 重索引 {n_idx} 篇, 删除 {n_del} 篇, 待重建计数 {self.changed_since_rebuild}")
                    if self.on_batch: self.on_batch(n_idx + n_del)
            except Exception as e:
                self.log(f"watch flush failed: {e}")

    def start(self):
        self.obs = Observer(); self.obs.schedule(self, self.vault, recursive=True); self.obs.start()
        threading.Thread(target=self._tick, daemon=True).start()
        self.log(f"watch: {self.vault}（debounce {self.debounce}s）")

    def shutdown(self):
        self.stop.set()
        try: self.obs.stop(); self.obs.join(timeout=5)
        except Exception: pass
