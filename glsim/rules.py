# Author: t2b +Ai+ Ai. 2026
import re

from . import expr
from .variables import expand_variables

_glob_cache = {}


def _expand_braces(pat):
    """FNM_EXTGLOB: expand {a,b} (nested) into a list of patterns."""
    depth, start = 0, None
    i = 0
    while i < len(pat):
        c = pat[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            if depth == 0:
                start = i
            depth += 1
        elif c == "}" and depth:
            depth -= 1
            if depth == 0:
                inner, parts, d, last = pat[start + 1:i], [], 0, 0
                for j, ch in enumerate(inner):
                    if ch == "{":
                        d += 1
                    elif ch == "}":
                        d -= 1
                    elif ch == "," and d == 0:
                        parts.append(inner[last:j])
                        last = j + 1
                parts.append(inner[last:])
                out = []
                for p in parts:
                    out.extend(_expand_braces(pat[:start] + p + pat[i + 1:]))
                return out
        i += 1
    return [pat]


def _glob_to_regex(pat):
    out, i, n = [], 0, len(pat)
    while i < n:
        c = pat[i]
        if c == "\\" and i + 1 < n:
            out.append(re.escape(pat[i + 1]))
            i += 2
        elif c == "*":
            if pat.startswith("**/", i) and (i == 0 or pat[i - 1] == "/"):
                out.append("(?:[^/]+/)*")
                i += 3
            else:
                j = i
                while j < n and pat[j] == "*":
                    j += 1
                out.append("[^/]*")
                i = j
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = i + 1
            if j < n and pat[j] in "!^":
                j += 1
            if j < n and pat[j] == "]":
                j += 1
            while j < n and pat[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(c))
                i += 1
            else:
                body = pat[i + 1:j]
                neg = body[:1] in ("!", "^")
                if neg:
                    body = body[1:]
                body = body.replace("\\", "\\\\")
                out.append("[%s%s]" % ("^/" if neg else "", body))
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


def fnmatch(glob, path):
    rx = _glob_cache.get(glob)
    if rx is None:
        alts = _expand_braces(glob)
        rx = re.compile("(?:%s)" % "|".join(_glob_to_regex(a) for a in alts), re.S)
        _glob_cache[glob] = rx
    return rx.fullmatch(path) is not None


def pluralize(word):
    if re.search(r"(s|x|z|ch|sh)$", word):
        return word + "es"
    return word + "s"


class ParseError(Exception):
    """Build::Rules::Rule::Clause::ParseError"""


class Context:
    """Build::Context::{Global,Build}: raw (unexpanded) and expanded variable hashes."""

    def __init__(self, ev, variables, repo_files=None):
        self.ev = ev
        self.variables = variables
        self.raw = variables.to_hash()
        self._expanded = None
        self.warnings = []
        self.repo_files = repo_files if repo_files is not None else ev.repo_files

    @property
    def expanded(self):
        if self._expanded is None:
            c = self.variables.sort_and_expand_all()
            self._expanded = (c if not c.errors else self.variables).to_hash()
        return self._expanded

    def expand_existing(self, value):
        return expand_variables(value, self.expanded, keep_undefined=True)


def clause_if(expression, ctx):
    ok = expr.truthful(expression, ctx.raw)
    return ok, "if: %s" % expression


def clause_changes(spec, ctx):
    ev = ctx.ev
    if isinstance(spec, list):
        spec = {"paths": spec}
    globs = []
    for g in (spec.get("paths") or []):
        e = ctx.expand_existing(g)
        if e not in globs:
            globs.append(e)
    compare_to = spec.get("compare_to")
    paths = ev.modified_paths()
    note = ""
    if compare_to:
        ref = ctx.expand_existing(compare_to)
        table = getattr(ev, "compare_to", {}) or {}
        if ref in table:
            paths = table[ref]
            note = " (compare_to=%s)" % ref
        else:
            ctx.warnings.append("rules:changes:compare_to=%s: no diff supplied (--compare-to %s=FILES); falling back to the event's changed paths" % (ref, ref))
    if paths is None:
        return True, "changes: %s -> unknown diff for this event => true%s" % (globs, note)
    if not paths:
        return False, "changes: %s -> no changed files => false%s" % (globs, note)
    if not globs:
        return False, "changes: no globs => false"
    hit = [p for p in paths if any(fnmatch(g, p) for g in globs)]
    return bool(hit), "changes: %s -> %s%s" % (globs, ("matched " + ", ".join(hit[:3]) + (" ..." if len(hit) > 3 else "")) if hit else "no changed file matches", note)


def _is_exact(g):
    return not re.search(r"[*?\[{]", g)


def clause_exists(spec, ctx):
    if isinstance(spec, list):
        spec = {"paths": spec}
    globs = [ctx.expand_existing(g) for g in (spec.get("paths") or [])]
    if not globs:
        return False, "exists: no paths"
    project, files = spec.get("project"), ctx.repo_files
    if project:
        files = None
        ctx.warnings.append("rules:exists:project=%s cannot be read by the simulator => treated as false" % ctx.expand_existing(project))
        return False, "exists:project %s => unknown (false)" % project
    if files is None:
        ctx.warnings.append("rules:exists evaluated without a repository file list (use --repo / --files); treated as false")
        return False, "exists: %s -> no file list" % globs
    paths = sorted(set(files))
    exact = [g for g in globs if _is_exact(g)]
    pattern = [g for g in globs if not _is_exact(g)]
    ext = []
    for g in list(pattern):
        rest = g[3:] if g.startswith("**/*") else g
        if g.startswith("**/*") and rest.startswith(".") and "/" not in rest and _is_exact(rest):
            ext.append(rest)
            pattern.remove(g)
    for g in exact:
        if g in paths:
            return True, "exists: %s -> file %s" % (globs, g)
    for e in ext:
        hit = next((p for p in paths if p.endswith(e)), None)
        if hit:
            return True, "exists: %s -> %s" % (globs, hit)
    if pattern:
        if len(paths) * len(pattern) > 50000:
            ctx.warnings.append("rules:exists: %d paths x %d patterns > 50000 comparisons => GitLab ASSUMES a match" % (len(paths), len(pattern)))
            return True, "exists: >50000 comparisons => assumed true"
        for p in paths:
            for g in pattern:
                if fnmatch(g, p):
                    return True, "exists: %s -> %s" % (globs, p)
    return False, "exists: %s -> no matching file" % globs


class RuleResult:
    def __init__(self, when="never", **kw):
        self.when = when
        self.start_in = kw.get("start_in")
        self.allow_failure = kw.get("allow_failure")
        self.variables = kw.get("variables")
        self.needs = kw.get("needs")
        self.interruptible = kw.get("interruptible")
        self.auto_cancel = kw.get("auto_cancel")
        self.errors = kw.get("errors") or []
        self.matched = kw.get("matched")
        self.trace = kw.get("trace") or []

    def passes(self):
        return self.when != "never"


_CLAUSES = {"if": clause_if, "changes": clause_changes, "exists": clause_exists}


def evaluate_rules(rules, default_when, ctx):
    """Build::Rules#evaluate.  rules: list of dicts or None."""
    if rules is None:
        return RuleResult(default_when)
    trace = []
    try:
        for idx, rule in enumerate(rules):
            steps, ok = [], True
            for k, v in rule.items():
                if k in _CLAUSES:
                    r, text = _CLAUSES[k](v, ctx)
                    steps.append((text, r))
                    if not r:
                        ok = False
                        break
            trace.append((idx, steps, ok))
            if ok:
                return RuleResult(rule.get("when") or default_when, start_in=rule.get("start_in"),
                                  allow_failure=rule.get("allow_failure"), variables=rule.get("variables"),
                                  needs=rule.get("needs"), interruptible=rule.get("interruptible"),
                                  auto_cancel=rule.get("auto_cancel"), matched=idx, trace=trace)
    except ParseError as e:
        return RuleResult("never", errors=[str(e)], trace=trace)
    return RuleResult("never", trace=trace)


def policy_refs(patterns, ev):
    src = ev.source[:-6] if ev.source.endswith("_event") else ev.source
    for pattern in patterns:
        pat, _, path = pattern.partition("@") if "@" in pattern else (pattern, "", None)
        path = path or None
        if path and ev.project_path != path:
            continue
        if ev.tag and pat == "tags":
            return True
        if ev.branch and pat == "branches":
            return True
        if src == pat or pluralize(src) == pat:
            return True
        if ev.branch or ev.tag:
            rx = expr.fabricate_regexp_or_none(pat)
            if rx is not None:
                if rx.match_p(ev.ref):
                    return True
            elif pat == ev.ref:
                return True
    return False


def policy_changes(globs, ev):
    paths = ev.modified_paths()
    if paths is None:
        return True
    return any(fnmatch(g, p) for p in paths for g in globs)


def policy_variables(exprs, ctx):
    return any(expr.truthful(e, ctx.raw) for e in exprs)


def policy_kubernetes(value, ev):
    return bool(ev.kubernetes_active)


_SPECS = {"refs": lambda v, ev, ctx: policy_refs(v, ev),
          "changes": lambda v, ev, ctx: policy_changes(v, ev),
          "variables": lambda v, ev, ctx: policy_variables(v, ctx),
          "kubernetes": lambda v, ev, ctx: policy_kubernetes(v, ev)}


def eval_policy(policy, ev, ctx):
    """Return {spec: bool} for each spec type of the (only|except) policy."""
    return {k: _SPECS[k](v, ev, ctx) for k, v in (policy or {}).items() if v is not None}


def normalize_policy(value):
    """entry/policy.rb shapes: list => {refs: list}; hash => as is.  None stays None."""
    if value is None:
        return None
    if isinstance(value, list):
        return {"refs": value}
    if isinstance(value, dict):
        return {k: (v if isinstance(v, (list, str)) else v) for k, v in value.items()}
    return None
