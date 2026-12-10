# Author: t2b +Ai+ Ai. 2026
import re


class ExpressionError(Exception):
    pass


MAX_TOKENS = 100


class Re2Regexp:
    """Stand-in for Gitlab::UntrustedRegexp. Rejects constructs RE2 rejects (lookaround, backrefs, atomic/possessive)."""

    _BAD = [
        (re.compile(r"\(\?<?[=!]"), "lookaround is not supported by RE2"),
        (re.compile(r"\(\?>"), "atomic groups are not supported by RE2"),
        (re.compile(r"(?<!\\)\\[1-9]"), "backreferences are not supported by RE2"),
        (re.compile(r"(?<!\\)(?:[*+?}])\+"), "possessive quantifiers are not supported by RE2"),
    ]

    def __init__(self, pattern, flags=""):
        self.source = pattern
        self.flags = flags
        for rx, why in self._BAD:
            if rx.search(pattern):
                raise ValueError(why)
        pyflags = 0
        if "i" in flags:
            pyflags |= re.I
        if "m" in flags:
            pyflags |= re.M
        if "s" in flags:
            pyflags |= re.S
        py = re.sub(r"\(\?<([A-Za-z_]\w*)>", r"(?P<\1>", pattern)
        py = py.replace(r"\z", r"\Z")
        try:
            self._rx = re.compile(py, pyflags)
        except re.error as e:
            raise ValueError(str(e))

    def scan(self, text):
        return [m.group(0) for m in self._rx.finditer(text)]

    def match_p(self, text):
        """UntrustedRegexp#match? : text.present? && scan(text).present?"""
        return bool(text and text.strip() and self._rx.search(text))

    def __repr__(self):
        return "/%s/%s" % (self.source, self.flags)


_RUBY_SYNTAX = re.compile(r"^/(?P<regexp>.*)/(?P<flags>[ismU]*)$", re.M)


def fabricate_regexp(value):
    """UntrustedRegexp::RubySyntax.fabricate! ; raises ValueError (RegexpError) on bad input."""
    if not isinstance(value, str):
        raise ValueError("Pattern is not string!")
    m = _RUBY_SYNTAX.search(value)
    if not m:
        raise ValueError("Invalid regular expression!")
    return Re2Regexp(m.group("regexp"), m.group("flags"))


def fabricate_regexp_or_none(value):
    try:
        return fabricate_regexp(value)
    except ValueError:
        return None


_WS = re.compile(r"\s+")
_LEXEMES = [
    ("paren_open", re.compile(r"\(")),
    ("paren_close", re.compile(r"\)")),
    ("variable", re.compile(r"\$(?P<name>\w+)")),
    ("string", re.compile(r"\"(?P<d>.*?)\"|'(?P<s>.*?)'")),
    ("pattern", re.compile(r"/([^/]|\\/)+[^\\]/[ismU]*")),
    ("null", re.compile(r"null")),
    ("==", re.compile(r"==")),
    ("=~", re.compile(r"=~")),
    ("!=", re.compile(r"!=")),
    ("!~", re.compile(r"!~")),
    ("&&", re.compile(r"&&")),
    ("||", re.compile(r"\|\|")),
]
PRECEDENCE = {"==": 10, "!=": 10, "=~": 10, "!~": 10, "&&": 11, "||": 12, "paren_open": 901, "paren_close": 900}
OPERATORS = {"==", "!=", "=~", "!~", "&&", "||"}


def tokenize(text):
    pos, tokens = 0, []
    for _ in range(MAX_TOKENS):
        m = _WS.match(text, pos)
        if m:
            pos = m.end()
        if pos >= len(text):
            return tokens
        for kind, rx in _LEXEMES:
            m = rx.match(text, pos)
            if m:
                tokens.append((kind, m))
                pos = m.end()
                break
        else:
            raise ExpressionError("Unknown lexeme found!")
    raise ExpressionError("Too many tokens!")


class Node:
    pass


class Var(Node):
    def __init__(self, name):
        self.name = name

    def evaluate(self, v):
        return v.get(self.name)


class Str(Node):
    def __init__(self, s):
        self.s = s

    def evaluate(self, v):
        return self.s


class Null(Node):
    def evaluate(self, v):
        return None


class Pat(Node):
    def __init__(self, raw):
        self.value = raw.replace("\\/", "/")
        try:
            self.rx = fabricate_regexp(self.value)
        except ValueError:
            raise ExpressionError("Invalid regular expression!")

    def evaluate(self, v):
        return self.rx


def ruby_present(val):
    if val is None or val is False:
        return False
    if isinstance(val, str):
        return val.strip() != ""
    return True


def _resolve(data):
    """Lexeme::Pattern.build_and_evaluate"""
    if isinstance(data, Re2Regexp):
        return data
    if not isinstance(data, str):
        data = str(data).lower() if isinstance(data, bool) else data
    try:
        return Pat(data).evaluate({})
    except ExpressionError:
        return data


class Op(Node):
    def __init__(self, kind, left, right):
        if left is None or right is None:
            raise ExpressionError("Invalid left operand" if left is None else "Invalid right operand")
        self.kind, self.left, self.right = kind, left, right
        self.notes = []

    def evaluate(self, v):
        k = self.kind
        if k == "==":
            return self.left.evaluate(v) == self.right.evaluate(v)
        if k == "!=":
            return self.left.evaluate(v) != self.right.evaluate(v)
        if k == "&&":
            lv = self.left.evaluate(v)
            return lv if not ruby_present_truthy(lv) else self.right.evaluate(v)
        if k == "||":
            lv = self.left.evaluate(v)
            return lv if ruby_present_truthy(lv) else self.right.evaluate(v)
        text = self.left.evaluate(v)
        rx = self.right.evaluate(v)
        if rx is None or rx is False:
            return k == "!~"
        rx = _resolve(rx)
        text_s = "" if text is None else (str(text).lower() if isinstance(text, bool) else str(text))
        if isinstance(rx, Re2Regexp):
            hit = len(rx.scan(text_s)) > 0
        else:
            hit = (len(rx) + 1 if text_s == "" else rx.count(text_s)) > 0
        return hit if k == "=~" else not hit


def ruby_present_truthy(val):
    """Ruby truthiness for && / ||: only nil and false are falsy."""
    return not (val is None or val is False)


def parse(text):
    tokens = tokenize(text)
    if not tokens:
        raise ExpressionError("Statement is empty")
    output, ops = [], []
    for tok in tokens:
        kind = tok[0]
        if kind in OPERATORS:
            while ops and PRECEDENCE[kind] >= PRECEDENCE[ops[-1][0]]:
                output.append(ops.pop())
            ops.append(tok)
        elif kind == "paren_open":
            ops.append(tok)
        elif kind == "paren_close":
            while ops and PRECEDENCE["paren_close"] >= PRECEDENCE[ops[-1][0]]:
                output.append(ops.pop())
            if not ops:
                raise ExpressionError("Unmatched parenthesis")
            if ops[-1][0] == "paren_open":
                ops.pop()
        else:
            output.append(tok)
    output.extend(reversed(ops))
    results = []
    for kind, m in output:
        if kind == "variable":
            results.append(Var(m.group("name")))
        elif kind == "string":
            results.append(Str(m.group("d") if m.group("d") is not None else m.group("s")))
        elif kind == "null":
            results.append(Null())
        elif kind == "pattern":
            results.append(Pat(m.group(0)))
        elif kind in OPERATORS:
            right = results.pop() if results else None
            left = results.pop() if results else None
            results.append(Op(kind, left, right))
        else:
            raise ExpressionError("Unprocessable token found in parse tree: parenthesis_open")
    if len(results) > 1:
        raise ExpressionError("Unreachable nodes in parse tree")
    if len(results) < 1:
        raise ExpressionError("Empty parse tree")
    return results[0]


def evaluate(text, variables):
    return parse(text).evaluate(variables)


def truthful(text, variables):
    """Statement#truthful? (errors => False)."""
    try:
        return ruby_present(evaluate(text, variables))
    except ExpressionError:
        return False


def valid(text):
    """Statement#valid?"""
    try:
        parse(text)
        return True
    except ExpressionError:
        return False


def error_of(text):
    try:
        parse(text)
        return None
    except ExpressionError as e:
        return str(e)


def string_regex_quirk(text):
    """True if `text` contains `=~`/`!~` with a non-regexp literal on the right (reversed-scan quirk)."""
    try:
        node = parse(text)
    except ExpressionError:
        return False

    def walk(n):
        if isinstance(n, Op):
            if n.kind in ("=~", "!~") and isinstance(n.right, Str) and not _RUBY_SYNTAX.search(n.right.s):
                return True
            return walk(n.left) or walk(n.right)
        return False

    return walk(node)
