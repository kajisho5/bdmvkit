"""README.md and README.ja.md say the same: as many points in every list, the
same examples but for their words, and in the Japanese every number and name the English gives."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FENCE = re.compile(r"^```(\w*)\n(.*?)^```$", re.M | re.S)


class Readme(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.english, cls.japanese = ((ROOT / name).read_text(encoding="utf-8") for name in ("README.md", "README.ja.md"))

    def both(self, what):
        return what(self.english), what(self.japanese)

    def test_as_many_points(self):
        def points(text):
            return len(re.findall(r"^\* ", text, re.M))
        self.assertEqual(*self.both(points))

    def test_the_same_examples(self):
        def examples(text):
            # (their words and languages differ, and so does how they are wrapped)
            return [re.sub(r'\s*#.*|"[^"]*"|\s+', "", body)
                    for kind, body in FENCE.findall(text) if kind == "python"]
        self.assertEqual(*self.both(examples))

    def test_what_the_parity_test_compares(self):
        def paragraph(text):
            return text[text.index("`tests/test_rust_parity.py`"):].split("```")[0]

        def named(text):
            return set(re.findall(r"\d+(?:\.\d+)*|`[^`]+`", paragraph(text)))
        english, japanese = self.both(named)
        self.assertIn("59.94", english)
        self.assertEqual(english - japanese, set())


if __name__ == "__main__":
    unittest.main()
