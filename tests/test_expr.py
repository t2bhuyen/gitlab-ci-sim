# Author: t2b +Ai+ Ai. 2026
import unittest

from glsim import expr


class ExprTest(unittest.TestCase):
    def t(self, text, **v):
        return expr.truthful(text, v)

    def test_equality_and_logic(self):
        self.assertTrue(self.t('$A == "x" && $B != "y"', A="x", B="z"))
        self.assertFalse(self.t('$A == "x" && $B == "y"', A="x", B="z"))
        self.assertTrue(self.t('$A == "q" || $B == "z"', A="x", B="z"))

    def test_undefined_is_null(self):
        self.assertTrue(self.t("$NOPE == null"))
        self.assertFalse(self.t("$NOPE"))

    def test_regex(self):
        self.assertTrue(self.t(r"$T =~ /^widget\.[0-9]{4}\.[0-9]{2}\.[0-9]+$/", T="widget.2026.12.1"))
        self.assertTrue(self.t(r"$T !~ /^widget/", T="other"))

    def test_parens(self):
        self.assertTrue(self.t('($A == "1" || $A == "2") && $B', A="2", B="v"))


if __name__ == "__main__":
    unittest.main()
