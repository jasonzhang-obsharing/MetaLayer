"""Note readers honor the configured Markdown scope and canonical vault paths."""
import tempfile
import unittest
from pathlib import Path

from excludes import Matcher, note_path


class NoteScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.vault = Path(temp.name)
        self.scope = Matcher(["**/*.md"], ["Drafts/**"])
        self.note = self.vault / "Example.md"
        self.note.write_text("Example fixture.", encoding="utf-8")
        drafts = self.vault / "Drafts"
        drafts.mkdir()
        self.draft = drafts / "Draft.md"
        self.draft.write_text("Draft fixture.", encoding="utf-8")

    def test_in_scope(self):
        self.assertEqual(note_path(self.vault, "Example.md", self.scope), self.note.resolve())

    def test_excluded_note(self):
        self.assertIsNone(note_path(self.vault, "Drafts/Draft.md", self.scope))

    def test_resolved_path_respects_scope(self):
        (self.vault / "Alias.md").symlink_to(self.draft)
        self.assertIsNone(note_path(self.vault, "Alias.md", self.scope))

    def test_unavailable_paths(self):
        for item in ("missing.md", "", "Drafts", "image.png"):
            with self.subTest(path=item):
                self.assertIsNone(note_path(self.vault, item, self.scope))


if __name__ == "__main__":
    unittest.main()
