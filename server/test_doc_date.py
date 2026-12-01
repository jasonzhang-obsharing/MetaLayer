"""材料日期解析与区间：文件名年月日优先，其次 frontmatter，最后修改时间；区间两端都含。"""
import unittest
from datetime import date

from doc_date import material_date, parse_material_bounds, is_trusted

TODAY = date(2026, 9, 18)
EPOCH_2026_09_14 = 1789344000       # 2026-09-14T00:00:00Z


class MaterialDateTests(unittest.TestCase):
    def test_filename_day_forms_win_over_everything(self):
        for name in ("Lab run 20250612.md", "2025-06-12 daily.md", "2025_06_12.md", "x 2025.06.12 y.md", "Repeat 20250612 (2).md"):
            self.assertEqual(material_date("A/" + name, "---\ncreated: 2024-01-01\n---\n", EPOCH_2026_09_14, today=TODAY), ("2025-06-12", "filename"))

    def test_filename_month_only(self):
        self.assertEqual(material_date("A/lab report - 202506.md", "", EPOCH_2026_09_14, today=TODAY), ("2025-06-01", "filename_month"))
        self.assertEqual(material_date("A/2025-06 outlook.md", "", EPOCH_2026_09_14, today=TODAY), ("2025-06-01", "filename_month"))

    def test_invalid_day_and_digit_runs_fall_through(self):
        self.assertEqual(material_date("A/x 20250631.md", "", EPOCH_2026_09_14, today=TODAY), ("2026-09-14", "mtime"))
        self.assertEqual(material_date("A/ISBN 9787020250612.md", "", EPOCH_2026_09_14, today=TODAY), ("2026-09-14", "mtime"))
        self.assertEqual(material_date("A/Batch100 vs Batch200.md", "", EPOCH_2026_09_14, today=TODAY), ("2026-09-14", "mtime"))

    def test_year_guard(self):
        self.assertEqual(material_date("A/19990101.md", "", EPOCH_2026_09_14, today=TODAY)[1], "mtime")
        self.assertEqual(material_date("A/2099-01-01.md", "", EPOCH_2026_09_14, today=TODAY)[1], "mtime")
        self.assertEqual(material_date("A/2027-01-01.md", "", EPOCH_2026_09_14, today=TODAY), ("2027-01-01", "filename"))

    def test_frontmatter_day_and_month(self):
        self.assertEqual(material_date("A/plain.md", "---\ntitle: x\ncreated: 2024-03-05\n---\nbody", 0, today=TODAY), ("2024-03-05", "frontmatter"))
        self.assertEqual(material_date("A/plain.md", "---\ndate: 2024/3\n---\n", 0, today=TODAY), ("2024-03-01", "frontmatter_month"))
        self.assertEqual(material_date("A/plain.md", "---\n发布日期: '2025-11-30'\n---\n", 0, today=TODAY), ("2025-11-30", "frontmatter"))
        self.assertEqual(material_date("A/plain.md", "no frontmatter\ncreated: 2024-03-05", EPOCH_2026_09_14, today=TODAY), ("2026-09-14", "mtime"))

    def test_mtime_fallback_is_utc_and_optional(self):
        self.assertEqual(material_date("A/plain.md", "", EPOCH_2026_09_14 - 1, today=TODAY), ("2026-09-13", "mtime"))
        self.assertEqual(material_date("A/plain.md", "", None, today=TODAY), (None, None))

    def test_trusted_sources(self):
        self.assertTrue(is_trusted("filename") and is_trusted("frontmatter_month"))
        self.assertFalse(is_trusted("mtime") or is_trusted(None))


class BoundsTests(unittest.TestCase):
    def test_month_and_day_forms_inclusive(self):
        self.assertEqual(parse_material_bounds("2025-06", "2025-06"), ("2025-06-01", "2025-06-30"))
        self.assertEqual(parse_material_bounds("2024-02", "2024-02"), ("2024-02-01", "2024-02-29"))
        self.assertEqual(parse_material_bounds("2025-02-10", None), ("2025-02-10", None))
        self.assertEqual(parse_material_bounds(None, "2025-02-10"), (None, "2025-02-10"))
        self.assertEqual(parse_material_bounds("", ""), (None, None))

    def test_invalid_values(self):
        for value in ("2025-13", "2025-02-30", "2025/02/10", "20250210", 2025, "bad"):
            with self.assertRaises(ValueError): parse_material_bounds(value, None)
        with self.assertRaises(ValueError): parse_material_bounds("2025-07", "2025-06-30")


if __name__ == "__main__": unittest.main()
