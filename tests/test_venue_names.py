"""Offline comparison of invented names. No private text in reports."""
import json
import shutil
from unittest import TestCase, skipUnless
from unittest.mock import patch

from crumbs import checkins, venue_names as vn
from test_checkins import add, fixture


class NameTests(TestCase):
    @skipUnless(shutil.which("uconv"), "ICU command line tools")
    def test_kana_romaji_and_chinese(self):
        pairs = [("光明餃子館", "光明饺子馆", "script"), ("かざぐるま", "カザグルマ", "script"),
                 ("ﾂﾊﾞｷ", "Tsubaki", "romaji"), ("青空", "Aozora", None), ("すし", "Sushi", None),
                 ("合成うなぎ", "合成ウナギ", "script"), ("珈琲", "Coffee", None)]
        lookup = vn.forms(name for a, b, _ in pairs for name in (a, b))
        for a, b, rule in pairs:
            with self.subTest(a=a, b=b):
                self.assertEqual(vn.match(lookup[a], lookup[b]), rule)
                self.assertEqual(vn.match(lookup[b], lookup[a]), rule)

    def test_generic_and_prefix_matches_stay_out(self):
        for a, b, rule in [("Cafe", "Cafe", "strict"), ("Cafe", "Coffee", None),
                           ("The Fictional", "Fictional", "core"), ("Glint Moon", "Moon Glint", "tokens"),
                           ("ＧＬＩＮＴ", "Glint", "strict"), ("Glint-Moon", "GlintMoon", "compact"),
                           ("Pola", "Amapola", None), ("Bar 1991", "Cafe 1991", None),
                           ("Northern Pine", "Northern Pine Hill", None)]:
            with self.subTest(a=a, b=b):
                lookup = vn.forms([a, b])
                self.assertEqual(vn.match(lookup[a], lookup[b]), rule)

    def test_transform_input_is_private_and_no_incomplete_results(self):
        with patch.object(vn.subprocess, "run", side_effect=FileNotFoundError) as invoke:
            with self.assertRaisesRegex(ValueError, "uconv") as err:
                vn.forms(["秘密の架空店"])
        self.assertNotIn("秘密", str(err.exception))
        self.assertNotIn("秘密", str(invoke.call_args.args))
        self.assertIn("秘密".encode(), invoke.call_args.kwargs["input"])

    def test_counts_rank_and_text_without_changing_guesses(self):
        c = fixture()
        self.addCleanup(c.close)
        add(c, name="Synthetic")
        before, revisions = checkins.evaluate(c), c.total_changes
        report = vn.evaluate(c)
        self.assertEqual(c.total_changes, revisions)
        rules = report["food"]["cumulative"]
        self.assertEqual(report["food"]["references"], 1)
        self.assertEqual(rules["strict"]["candidate"], 0)
        self.assertEqual(rules["core"], {"candidate": 1, "multiple": 0, "top1": 1, "photo_text": 1})
        self.assertEqual(checkins.evaluate(c), before)
        self.assertNotIn("Synthetic", json.dumps(report))
        with c:
            c.execute("UPDATE places SET lat=20")
        self.assertEqual(vn.evaluate(c)["all"]["cumulative"]["core"]["candidate"], 0)

    def test_no_references_still_reports_zero(self):
        c = fixture()
        self.addCleanup(c.close)
        self.assertEqual(vn.evaluate(c)["food"]["cumulative"]["romaji"]["candidate"], 0)
