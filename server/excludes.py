"""通配符包含/排除。glob 相对库根，大小写不敏感，** 跨任意层级。"""
import re
from pathlib import Path


def glob_to_re(pat: str) -> re.Pattern:
    pat = pat.replace("\\", "/").strip("/")
    out, i = [], 0
    while i < len(pat):
        c = pat[i]
        if pat.startswith("**/", i):
            out.append("(?:.*/)?"); i += 3
        elif pat.startswith("**", i):
            out.append(".*"); i += 2
        elif c == "*":
            out.append("[^/]*"); i += 1
        elif c == "?":
            out.append("[^/]"); i += 1
        else:
            out.append(re.escape(c)); i += 1
    return re.compile("^" + "".join(out) + "$", re.I)


class Matcher:
    def __init__(self, include, exclude):
        self.inc = [glob_to_re(p) for p in (include or ["**/*"])]
        self.exc = [glob_to_re(p) for p in (exclude or [])]

    def allowed(self, relpath: str) -> bool:
        p = relpath.replace("\\", "/").lstrip("/")
        if not any(r.match(p) for r in self.inc):
            return False
        return not any(r.match(p) for r in self.exc)


def note_path(vault, relative, matcher):
    """Return a readable Markdown path confined to the configured index scope."""
    root = Path(vault).resolve()
    relative = Path(relative)
    if relative.is_absolute() or ".." in relative.parts:
        return None
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path.suffix.casefold() != ".md":
        return None
    if not matcher.allowed(relative.as_posix()) or not matcher.allowed(path.relative_to(root).as_posix()):
        return None
    return path if path.is_file() else None


if __name__ == "__main__":
    m = Matcher(["**/*.md"], ["**/Attachment/**", "**/*attach*/**", "**/.*/**", "MetaLayer/**"])
    for p, want in [("Projects/A/Attachment/x.md", False), ("Projects/A/attachments/x.md", False),
                    ("Attachment/x.md", False), ("Projects/A/Note.md", True), (".tmp/a/x.md", False),
                    ("a/.obsidian/x.md", False), ("MetaLayer/README.md", False), ("Projects/Attachments Archive/x.md", False),
                    ("Projects/A/x.canvas", False)]:
        got = m.allowed(p); print(("OK " if got == want else "BAD"), p, got)
