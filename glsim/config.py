# Author: t2b +Ai+ Ai. 2026
import copy
import itertools
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import expr
from .rules import Context as RulesContext, evaluate_rules, fnmatch, normalize_policy
from .variables import Collection, Item, config_variables, expand_variables
from .yamlload import (InterpolationError, Reference, YamlError, interpolate, load_documents, resolve_inputs)

MAX_INCLUDES = 150
MAX_NEST_EXTENDS = 10
PARALLEL_LIMIT = 200
DEFAULT_ONLY = {"refs": ["branches", "tags"]}
EDGES = (".pre", ".post")


class ConfigError(Exception):
    def __init__(self, message, errors=None):
        super().__init__(message)
        self.errors = errors or [message]


class IncludeError(Exception):
    pass


@dataclass
class Options:
    repo_root: Path = None
    mono_root: Path = None
    includes: str = "worktree"
    allow_remote: bool = False
    gitlab_root: Path = None
    ignore_missing_includes: bool = False
    git_timeout: int = 20


@dataclass
class Job:
    name: str
    stage: str
    kind: str = "job"
    raw: dict = field(default_factory=dict)
    when: str = "on_success"
    allow_failure: bool = False
    allow_failure_exit_codes: list = None
    rules: list = None
    only: dict = None
    except_: dict = None
    needs: list = None
    cross_needs: list = field(default_factory=list)
    dependencies: list = None
    variables: list = field(default_factory=list)
    variables_inherit: object = True
    environment: dict = None
    trigger: dict = None
    resource_group: str = None
    start_in: str = None
    interruptible: bool = None
    tags: list = None
    image: object = None
    retry: object = None
    parallel_total: int = None
    instance: int = None
    base_name: str = None
    scheduling_type: str = "stage"
    inherit_default: object = True
    warnings: list = field(default_factory=list)

    @property
    def is_bridge(self):
        return self.kind == "bridge"

    @property
    def using_rules(self):
        return self.rules is not None


@dataclass
class ConfigResult:
    stages: list
    jobs: list
    root_variables: list
    workflow: dict
    warnings: list = field(default_factory=list)
    includes: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    header_inputs: dict = field(default_factory=dict)


def deep_merge(base, other):
    """ActiveSupport deep_merge: hashes merged recursively, everything else replaced."""
    out = dict(base)
    for k, v in other.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _wrap(x):
    if x is None:
        return []
    return list(x) if isinstance(x, list) else [x]


_URL = re.compile(r"^https?://[^\s]+$", re.I)
_YAML_EXT = re.compile(r".+\.(yml|yaml)$", re.I)


class Source:
    def __init__(self, opts):
        self.o = opts
        self.warned = set()

    def project_dir(self, path):
        if not self.o.mono_root:
            return None
        for cand in (path, path.lower()):
            d = Path(self.o.mono_root) / cand
            if d.is_dir():
                return d
        return None

    def _git(self, d, *args):
        r = subprocess.run(["git", "-C", str(d), *args], capture_output=True, text=True, timeout=self.o.git_timeout)
        return r.returncode, r.stdout, r.stderr

    def current_branch(self, d):
        rc, out, _ = self._git(d, "rev-parse", "--abbrev-ref", "HEAD")
        return out.strip() if rc == 0 else None

    def list_files(self, d, ref=None):
        if self.o.includes == "git" and ref:
            for r in (ref, "origin/" + ref):
                rc, out, _ = self._git(d, "ls-tree", "-r", "--name-only", r)
                if rc == 0:
                    return out.splitlines()
        rc, out, _ = self._git(d, "ls-files")
        if rc == 0:
            return out.splitlines()
        return sorted(str(p.relative_to(d)) for p in Path(d).rglob("*") if p.is_file() and ".git" not in p.parts)

    def read_project_file(self, project, ref, file, warnings):
        """Returns (text, resolved-description) or raises IncludeError."""
        d = self.project_dir(project)
        if d is None:
            raise IncludeError("Project `%s` not found or access denied! Make sure any includes in the pipeline "
                               "configuration are correctly defined." % project)
        file = file.lstrip("/")
        if self.o.includes == "git":
            used = None
            for r in ([ref, "origin/" + ref, "refs/tags/" + ref] if ref != "HEAD" else ["HEAD"]):
                if self._git(d, "rev-parse", "--verify", "--quiet", r + "^{commit}")[0] == 0:
                    used = r
                    break
            if used is None:
                raise IncludeError("Project `%s` reference `%s` does not exist!" % (project, ref))
            rc, out, _ = self._git(d, "show", "%s:%s" % (used, file))
            if rc != 0:
                raise IncludeError("Project `%s` file `/%s` does not exist!" % (project, file))
            return out, "git %s:%s" % (used, file)
        cur = self.current_branch(d)
        if ref not in ("HEAD", cur):
            key = (project, ref)
            if key not in self.warned:
                self.warned.add(key)
                warnings.append("include project `%s` ref `%s`: reading the working tree (checked-out: `%s`); "
                                "use --includes git to read the ref itself" % (project, ref, cur))
        p = d / file
        if not p.is_file():
            raise IncludeError("Project `%s` file `/%s` does not exist!" % (project, file))
        return p.read_text(encoding="utf-8"), str(p)


@dataclass
class IncCtx:
    project: str
    project_dir: Path
    ref: str
    variables: Collection
    depth: int = 0
    top: bool = False
    parent_pipeline: bool = False


class Includer:
    def __init__(self, ev, opts, warnings):
        self.ev, self.o, self.warnings = ev, opts, warnings
        self.src = Source(opts)
        self.seen = set()
        self.count = 0
        self.log = []

    def _expand(self, ctx, value):
        c = ctx.variables.sort_and_expand_all()
        h = (c if not c.errors else ctx.variables).to_hash()
        if isinstance(value, str):
            return expand_variables(value, h)
        if isinstance(value, list):
            return [self._expand(ctx, v) for v in value]
        return value

    def _record(self, ctx, kind, loc, status, detail=""):
        self.log.append({"depth": ctx.depth, "kind": kind, "location": loc, "status": status, "detail": detail})

    def process(self, values, ctx):
        if "include" not in values:
            return values
        locs = [l for l in _wrap(values["include"]) if l is not None]
        norm = []
        for l in locs:
            if isinstance(l, str):
                l = self._expand(ctx, l)
                norm.append({"remote": l} if _URL.match(l) else {"local": l})
            elif isinstance(l, dict):
                norm.append(dict(l))
            else:
                raise IncludeError("Each include must be a hash or a string")
        kept = []
        for l in norm:
            rules = l.get("rules")
            if rules:
                if not all(isinstance(r, dict) and r for r in rules):
                    raise IncludeError("include:rules:rule config should be a non-empty hash")
                rc = RulesContext(self.ev, ctx.variables, repo_files=self.ev.repo_files)
                res = evaluate_rules([{k: v for k, v in r.items() if v is not None} for r in rules], "always", rc)
                self.warnings.extend(rc.warnings)
                if not res.passes():
                    self._record(ctx, self._kind(l), self._label(l), "excluded by include:rules")
                    continue
            kept.append(l)
        expanded = []
        for l in kept:
            if "project" in l and "file" in l:
                if not _wrap(l["file"]):
                    raise IncludeError("include config must specify the file where to fetch the config from")
                for f in _wrap(l["file"]):
                    n = dict(l)
                    n["file"] = f
                    expanded.append(n)
            elif "local" in l and isinstance(l["local"], str) and "*" in self._expand(ctx, l["local"]):
                pat = self._expand(ctx, l["local"]).lstrip("/")
                files = [f for f in self.src.list_files(ctx.project_dir, ctx.ref) if fnmatch(pat, f)] \
                    if ctx.project_dir else []
                if not files:
                    self._record(ctx, "local", pat, "wildcard matched nothing")
                for f in sorted(files):
                    n = dict(l)
                    n["local"] = "/" + f
                    expanded.append(n)
            else:
                expanded.append(l)
        content = {}
        for l in expanded:
            l = {k: (self._expand(ctx, v) if k not in ("rules", "inputs") else v) for k, v in l.items()}
            kind = self._kind(l, strict=True)
            self.count += 1
            if self.count > MAX_INCLUDES:
                raise IncludeError("Maximum of %d nested includes are allowed!" % MAX_INCLUDES)
            try:
                h = self._load(l, kind, ctx)
            except IncludeError as e:
                if self.o.ignore_missing_includes:
                    self.warnings.append("include skipped: %s" % e)
                    self._record(ctx, kind, self._label(l), "ERROR (ignored)", str(e))
                    continue
                self._record(ctx, kind, self._label(l), "ERROR", str(e))
                raise
            if h is not None:
                content = deep_merge(content, h)
        own = {k: v for k, v in values.items() if k != "include"}
        return deep_merge(content, own)

    SUBKEYS = ("local", "project", "remote", "template", "artifact", "component")

    def _kind(self, l, strict=False):
        found = [k for k in self.SUBKEYS if k in l and (k != "project" or "file" in l)]
        if len(found) == 1:
            return found[0]
        if strict:
            if not found:
                raise IncludeError("`%s` does not have a valid subkey for include. Valid subkeys are: %s"
                                   % (json.dumps(l, separators=(",", ":")), ", ".join("`%s`" % k for k in self.SUBKEYS)))
            raise IncludeError("Each include must use only one of: %s" % ", ".join(self.SUBKEYS))
        return found[0] if found else "?"

    def _label(self, l):
        k = self._kind(l)
        if k == "project":
            return "%s:%s @%s" % (l.get("project"), l.get("file"), l.get("ref", "HEAD"))
        return str(l.get(k, l))

    def _load(self, l, kind, ctx):
        label = self._label(l)
        nested = ctx
        if kind == "local":
            loc = l["local"]
            if not isinstance(loc, str):
                raise IncludeError("Included file `%s` needs to be a string" % loc)
            if ctx.project is None or ctx.project_dir is None:
                raise IncludeError("Local file `%s` does not have project!" % loc)
            ident = ("local", ctx.project, ctx.ref, loc.lstrip("/"))
            if not _YAML_EXT.match(loc):
                raise IncludeError("Included file `%s` does not have YAML extension!" % loc)
            p = Path(ctx.project_dir) / loc.lstrip("/")
            if self.o.includes == "git" and ctx.depth > 0 and ctx.ref:
                text, _ = self.src.read_project_file(ctx.project, ctx.ref, loc, self.warnings) if not ctx.top else (None, None)
            else:
                text = p.read_text(encoding="utf-8") if p.is_file() else None
            if text is None:
                raise IncludeError("Local file `%s` does not exist!" % loc)
            origin = str(p)
            nested = IncCtx(ctx.project, ctx.project_dir, ctx.ref, ctx.variables, ctx.depth + 1)
        elif kind == "project":
            proj, ref, f = l["project"].lower(), l.get("ref") or "HEAD", l["file"]
            if not isinstance(f, str):
                raise IncludeError("Included file `%s` needs to be a string" % f)
            ident = ("project", proj, ref, f.lstrip("/"))
            if not _YAML_EXT.match(f):
                raise IncludeError("Included file `%s` does not have YAML extension!" % f)
            text, origin = self.src.read_project_file(proj, ref, f, self.warnings)
            nested = IncCtx(proj, self.src.project_dir(proj), ref, ctx.variables, ctx.depth + 1)
        elif kind == "remote":
            url = l["remote"]
            ident = ("remote", url)
            if not _URL.match(url):
                raise IncludeError("Remote file `%s` does not have a valid address!" % url)
            if not _YAML_EXT.match(url.split("?")[0]):
                raise IncludeError("Included file `%s` does not have YAML extension!" % url)
            if not self.o.allow_remote:
                self.warnings.append("remote include `%s` not fetched (use --allow-remote); its jobs are MISSING from the result" % url)
                self._record(ctx, kind, url, "skipped (remote not fetched)")
                return None
            text = self._fetch_remote(url)
            origin = url
            nested = IncCtx(None, None, None, Collection(), ctx.depth + 1)
        elif kind == "template":
            name = l["template"]
            ident = ("template", name)
            if not isinstance(name, str) or not name.endswith(".gitlab-ci.yml"):
                raise IncludeError("Template file `%s` is not a valid location!" % name)
            root = self.o.gitlab_root
            p = Path(root) / "lib/gitlab/ci/templates" / name if root else None
            if not p or not p.is_file():
                raise IncludeError("Included file `%s` is empty or does not exist!" % name)
            text = p.read_text(encoding="utf-8")
            origin = str(p)
            nested = IncCtx(None, None, None, Collection(), ctx.depth + 1)
        elif kind == "artifact":
            if not ctx.parent_pipeline:
                raise IncludeError("Including configs from artifacts is only allowed when triggering child pipelines")
            if not l.get("job"):
                raise IncludeError("Job must be provided when including configs from artifacts")
            self.warnings.append("include:artifact `%s` (job `%s`) is generated at runtime; not simulated" % (l["artifact"], l["job"]))
            self._record(ctx, kind, l["artifact"], "skipped (runtime artifact)")
            return None
        else:
            self.warnings.append("include:component `%s` is not simulated (components are not resolved)" % l.get("component"))
            self._record(ctx, "component", str(l.get("component")), "skipped (component)")
            return None
        if ident in self.seen:
            self._record(ctx, kind, label, "duplicate (skipped)")
            return None
        self.seen.add(ident)
        if not text or not text.strip():
            raise IncludeError("Included file `%s` is empty or does not exist!" % (l.get(kind) or l.get("file")))
        try:
            header, content = load_documents(text)
            if header is None and l.get("inputs"):
                raise InterpolationError("Given inputs not defined in the `spec` section of the included configuration file")
            if header is not None or l.get("inputs"):
                inputs = resolve_inputs(header, l.get("inputs"), included=True)
                content = interpolate(content, inputs)
        except YamlError as e:
            raise IncludeError("Included file `%s` does not have valid YAML syntax!" % label)
        except InterpolationError as e:
            raise IncludeError("`%s`: %s" % (label, e))
        if not content:
            raise IncludeError("Included file `%s` does not have valid YAML syntax!" % label)
        self._record(ctx, kind, label, "included", origin)
        return self.process(content, nested)

    def _fetch_remote(self, url):
        import urllib.request
        try:
            with urllib.request.urlopen(url, timeout=15) as r:
                return r.read().decode("utf-8")
        except Exception as e:
            raise IncludeError("Remote file `%s` could not be fetched because of %s" % (url, e))


def extend_all(config):
    out = dict(config)

    def resolve(key, stack):
        val = out[key]
        if not isinstance(val, dict) or "extends" not in val:
            return val
        if key in stack:
            raise ConfigError("%s: circular dependency detected in `extends`" % key)
        if len(stack) >= MAX_NEST_EXTENDS:
            raise ConfigError("%s: nesting too deep in `extends`" % key)
        bases = _wrap(val["extends"])
        unknown = [b for b in bases if b not in out]
        if unknown:
            raise ConfigError("%s: unknown keys in `extends` (%s)" % (key, ", ".join(map(str, unknown))))
        invalid = [b for b in bases if not isinstance(out[b], dict)]
        if invalid:
            raise ConfigError("%s: invalid base hashes in `extends` (%s)" % (key, ", ".join(map(str, invalid))))
        merged = {}
        for b in bases:
            merged = deep_merge(merged, resolve(b, stack + [key]))
        own = {k: v for k, v in val.items() if k != "extends"}
        merged = deep_merge(merged, own)
        out[key] = merged
        return merged

    for k in list(out):
        resolve(k, [])
    return out


def resolve_references(config):
    def dig(path, root):
        cur = root
        for p in path:
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            elif isinstance(cur, list) and isinstance(p, int) and -len(cur) <= p < len(cur):
                cur = cur[p]
            else:
                return None, False
        return cur, True

    def walk(node, stack):
        if isinstance(node, Reference):
            return resolve_ref(node, stack)
        if isinstance(node, dict):
            return {k: walk(v, stack) for k, v in node.items()}
        if isinstance(node, list):
            out = []
            for v in node:
                r = walk(v, stack)
                if isinstance(v, Reference) and isinstance(r, list):
                    out.extend(r)
                else:
                    out.append(r)
            return out
        return node

    def resolve_ref(ref, stack):
        p = ref.path
        if not isinstance(p, list) or not p or not all(isinstance(x, str) for x in p):
            raise ConfigError("!reference %s is not valid" % json.dumps(p))
        key = tuple(p)
        if key in stack:
            raise ConfigError("!reference %s is part of a circular chain" % json.dumps(p))
        val, ok = dig(p, config)
        if not ok:
            raise ConfigError("!reference %s could not be found" % json.dumps(p))
        return walk(copy.deepcopy(val), stack + [key])

    return walk(config, [])


def inject_edge_stages(config):
    stages = config.get("stages", config.get("types"))
    if isinstance(stages, list) and stages:
        flat = []
        for s in stages:
            flat.extend(s if isinstance(s, list) else [s])
        s2 = ([".pre"] + [s for s in flat if s not in EDGES] + [".post"])
        out = dict(config)
        out["stages"] = s2
        out.pop("types", None)
        return out
    return config


RESERVED = ("default", "include", "before_script", "image", "services", "after_script", "variables", "stages", "cache", "workflow")
DEFAULT_KEYS = ("before_script", "after_script", "hooks", "cache", "image", "services", "interruptible", "timeout",
                "retry", "tags", "artifacts", "id_tokens")
PROCESSABLE = {"extends", "stage", "only", "except", "rules", "variables", "inherit", "allow_failure", "when", "needs",
               "resource_group", "environment", "interruptible"}
JOB_KEYS = PROCESSABLE | {"tags", "script", "image", "services", "start_in", "artifacts", "cache", "dependencies",
                          "before_script", "after_script", "hooks", "coverage", "retry", "parallel", "timeout", "release",
                          "id_tokens", "publish", "pages", "manual_confirmation", "run", "dast_configuration", "identity", "secrets"}
BRIDGE_KEYS = PROCESSABLE | {"trigger", "parallel"}
JOB_WHEN = ("on_success", "on_failure", "always", "manual", "delayed")
BRIDGE_WHEN = ("on_success", "on_failure", "always", "manual")
RULE_KEYS = {"if", "changes", "exists", "when", "start_in", "allow_failure", "variables", "needs", "interruptible", "auto_cancel"}
RULE_WHEN = ("on_success", "on_failure", "always", "never", "manual", "delayed")
POLICY_KEYS = {"refs", "kubernetes", "variables", "changes"}


def norm_variables(vs, where, errs, root=False):
    out = []
    if vs is None:
        return out
    if not isinstance(vs, dict):
        errs.append("%s variables config should be a hash of key value pairs" % where)
        return out
    for k, v in vs.items():
        if v is None:
            v = ""
        if isinstance(v, bool) or isinstance(v, (list,)):
            errs.append("%s variables:%s config should be a string or a hash" % (where, k))
            continue
        if isinstance(v, dict):
            allowed = {"value", "description", "expand", "options"} if root else {"value", "expand"}
            bad = [x for x in v if x not in allowed]
            if bad:
                errs.append("%s variables:%s config uses invalid keys: %s" % (where, k, ", ".join(bad)))
                continue
            val = v.get("value")
            if val is None:
                if not v.get("options"):
                    errs.append("%s variables:%s config value is missing" % (where, k))
                    continue
                val = ""
            out.append(Item(k, str(val), raw=(v.get("expand") is False), source="yaml"))
        else:
            out.append(Item(k, str(v), source="yaml"))
    return out


def norm_policy(value, which, name, errs):
    if value is None:
        return None
    p = normalize_policy(value)
    if p is None:
        errs.append("jobs:%s:%s has to be either an array of conditions or a hash" % (name, which))
        return None
    bad = [k for k in p if k not in POLICY_KEYS]
    if bad:
        errs.append("jobs:%s:%s config contains unknown keys: %s" % (name, which, ", ".join(bad)))
        return None
    for e in _wrap(p.get("variables")):
        if not isinstance(e, str) or not expr.valid(e):
            errs.append("jobs:%s:%s:variables invalid expression syntax" % (name, which))
    for r in _wrap(p.get("refs")):
        if not isinstance(r, str):
            errs.append("jobs:%s:%s:refs config should be an array of strings or regexps" % (name, which))
    for k in ("refs", "variables", "changes"):
        if k in p and not isinstance(p[k], list):
            p[k] = _wrap(p[k])
    return p


def check_rules(rules, name, errs, allowed_when=RULE_WHEN, allowed=RULE_KEYS, where="jobs"):
    if rules is None:
        return None
    if not isinstance(rules, list) or not rules:
        errs.append("%s:%s:rules config should be a non-empty array" % (where, name))
        return None
    out = []
    for i, r in enumerate(rules):
        if not isinstance(r, dict):
            errs.append("%s:%s:rules:rule config should be a hash" % (where, name))
            continue
        if not r:
            errs.append("%s:%s:rules:rule config can't be blank" % (where, name))
            continue
        bad = [k for k in r if k not in allowed]
        if bad:
            errs.append("%s:%s:rules:rule config contains unknown keys: %s" % (where, name, ", ".join(bad)))
            continue
        if r.get("if") is not None:
            if not isinstance(r["if"], str):
                errs.append("%s:%s:rules:rule:if should be a string" % (where, name))
            elif not expr.valid(r["if"]):
                errs.append("%s:%s:rules:rule if invalid expression syntax" % (where, name))
        if r.get("when") is not None and r["when"] not in allowed_when:
            errs.append("%s:%s:rules:rule when unknown value: %s" % (where, name, r["when"]))
        if r.get("when") == "delayed" and r.get("start_in") is None:
            errs.append("%s:%s:rules:rule start_in must be specified for delayed rules" % (where, name))
        if r.get("start_in") is not None and r.get("when") != "delayed":
            errs.append("%s:%s:rules:rule start_in may only be used with `when: delayed`" % (where, name))
        out.append({k: v for k, v in r.items() if v is not None})
    return out


def norm_needs(name, needs, errs):
    if needs is None:
        return None, []
    if isinstance(needs, dict):
        if not needs:
            errs.append("jobs:%s:needs config can not be an empty hash" % name)
            return None, []
        needs = _wrap(needs.get("job"))
    if not isinstance(needs, list):
        errs.append("jobs:%s:needs config can only be a hash or an array" % name)
        return None, []
    jobs, cross = [], []
    for n in needs:
        if n is None:
            continue
        if isinstance(n, str):
            jobs.append({"name": n, "artifacts": True, "optional": False})
        elif isinstance(n, dict):
            if "pipeline" in n or "project" in n:
                cross.append(dict(n))
            elif "job" in n:
                if not isinstance(n["job"], str) or not n["job"]:
                    errs.append("jobs:%s:needs:need job should be a string" % name)
                    continue
                jobs.append({"name": n["job"], "artifacts": n.get("artifacts") is not False,
                             "optional": bool(n.get("optional", False)), "parallel": n.get("parallel")})
            else:
                errs.append("jobs:%s:needs:need config has an unsupported shape" % name)
        else:
            errs.append("jobs:%s:needs config uses invalid types" % name)
    if len(cross) > 5:
        errs.append("jobs:%s:needs config has too many entries (maximum 5)" % name)
    return jobs, cross


def norm_environment(name, env, errs):
    if env is None:
        return None
    if isinstance(env, str):
        return {"name": env, "action": "start"}
    if isinstance(env, dict):
        e = dict(env)
        e.setdefault("action", "start")
        if "name" not in e:
            errs.append("jobs:%s:environment name can't be blank" % name)
        if e["action"] not in ("start", "stop", "prepare", "verify", "access"):
            errs.append("jobs:%s:environment action should be one of start, stop, prepare, verify, access" % name)
        return e
    errs.append("jobs:%s:environment config should be a hash or a string" % name)
    return None


def norm_trigger(name, trig, errs):
    if trig is None:
        return None
    if isinstance(trig, str):
        return {"project": trig}
    if isinstance(trig, dict):
        t = dict(trig)
        if "include" in t:
            inc = _wrap(t["include"])
            if len(inc) > 3:
                errs.append("jobs:%s:trigger:include config has too many entries (maximum 3)" % name)
            t["include"] = [({"local": i} if isinstance(i, str) else i) for i in inc]
        elif "project" not in t:
            errs.append("jobs:%s:trigger config must specify either project or include" % name)
        fw = t.get("forward") or {}
        t["forward"] = {"yaml_variables": fw.get("yaml_variables", True), "pipeline_variables": fw.get("pipeline_variables", False)}
        return t
    errs.append("jobs:%s:trigger config should be a hash or a string" % name)
    return None


def compose(config, warnings, errs):
    """Entry::Root#compose!  Returns (stages, root_variables, workflow, jobs[normalised, pre-parallel])."""
    stages = config.get("stages")
    if stages is None:
        stages = [".pre", "build", "test", "deploy", ".post"]
    else:
        flat = []
        for s in stages:
            flat.extend(s if isinstance(s, list) else [s])
        stages = flat
        if not all(isinstance(s, str) for s in stages):
            errs.append("stages config should be an array of strings")
        if ".pre" not in stages:
            stages = [".pre"] + stages
        if ".post" not in stages:
            stages = stages + [".post"]
    root_vars = norm_variables(config.get("variables"), "root", errs, root=True)

    wf = config.get("workflow")
    workflow = {"rules": None, "name": None, "auto_cancel": None, "has_rules": False}
    if wf is not None:
        if not isinstance(wf, dict):
            errs.append("workflow config should be a hash")
        else:
            bad = [k for k in wf if k not in ("rules", "name", "auto_cancel")]
            if bad:
                errs.append("workflow config contains unknown keys: %s" % ", ".join(bad))
            workflow["has_rules"] = "rules" in wf
            workflow["rules"] = check_rules(wf.get("rules"), "rules", errs, allowed_when=("always", "never"), where="workflow")
            workflow["name"] = wf.get("name")
            workflow["auto_cancel"] = wf.get("auto_cancel")

    default = config.get("default") or {}
    if not isinstance(default, dict):
        errs.append("default config should be a hash")
        default = {}
    defaults = {k: v for k, v in default.items() if v is not None}
    for k in ("before_script", "image", "services", "after_script", "cache"):
        if config.get(k) is not None:
            if k in defaults:
                errs.append("%s is defined in top-level and `default:` entry" % k)
            else:
                defaults[k] = config[k]

    raw_jobs = {k: v for k, v in config.items() if k not in RESERVED}
    jobs = []
    for name, cfg in raw_jobs.items():
        if str(name).startswith("."):
            if cfg is None or cfg in ({}, [], ""):
                errs.append("jobs:%s config can't be blank" % name)
            continue
        if not isinstance(cfg, dict):
            errs.append("jobs:%s config should implement the script:, run:, or trigger: keyword" % name)
            continue
        cfg = {k: v for k, v in cfg.items() if v is not None}
        if "script" in cfg or "run" in cfg:
            kind = "job"
        elif "trigger" in cfg or "needs" in cfg:
            kind = "bridge"
        else:
            errs.append("jobs:%s config should implement the script:, run:, or trigger: keyword" % name)
            continue
        jobs.append(_compose_job(name, kind, cfg, defaults, workflow, warnings, errs))
    jobs = [j for j in jobs if j is not None]
    if not any(True for _ in jobs) and not errs:
        errs.append("jobs config should contain at least one visible job")
    return stages, root_vars, workflow, jobs


def _script_ok(v):
    if isinstance(v, list):
        return all(_script_ok(x) if isinstance(x, list) else isinstance(x, str) for x in v)
    return True


def _compose_job(name, kind, cfg, defaults, workflow, warnings, errs):
    where = "jobs:%s" % name
    if len(str(name)) > 255:
        errs.append("%s name is too long (maximum is 255 characters)" % where)
    allowed = JOB_KEYS if kind == "job" else BRIDGE_KEYS
    bad = [k for k in cfg if k not in allowed]
    if bad:
        errs.append("%s config contains unknown keys: %s" % (where, ", ".join(bad)))
        return None
    if kind == "job" and "trigger" in cfg:
        errs.append("%s config these keys cannot be used together: script, trigger" % where)
        return None
    j = Job(name=name, stage=cfg.get("stage", "test"), kind=kind, raw=cfg, base_name=name)
    if not isinstance(j.stage, str):
        errs.append("%s:stage config should be a string" % where)
    has_rules = "rules" in cfg
    wf_rules = workflow.get("rules") is not None
    wf_has_rules = workflow.get("has_rules")
    if has_rules and ("only" in cfg or "except" in cfg):
        errs.append("%s config key may not be used with `rules`: %s" % (where, ", ".join(k for k in ("only", "except") if k in cfg)))
        return None
    j.rules = check_rules(cfg.get("rules"), name, errs)
    only = norm_policy(cfg.get("only"), "only", name, errs)
    exc = norm_policy(cfg.get("except"), "except", name, errs)
    if only is not None:
        j.only = deep_merge(DEFAULT_ONLY, only)
    elif not has_rules and not wf_has_rules and "only" not in cfg:
        j.only = dict(DEFAULT_ONLY)
    j.except_ = exc
    when = cfg.get("when")
    allowed_when = JOB_WHEN if kind == "job" else BRIDGE_WHEN
    if when is not None and when not in allowed_when:
        errs.append("%s:when config should be one of: %s" % (where, ", ".join(allowed_when)))
    j.when = when or "on_success"
    j.start_in = cfg.get("start_in")
    if j.start_in is not None and when != "delayed":
        errs.append("%s config start_in should be used with when: delayed" % where)
    if when == "delayed" and j.start_in is None and not has_rules:
        errs.append("%s config must specify start_in when when: delayed" % where)
    if "allow_failure" in cfg:
        af = cfg["allow_failure"]
        if isinstance(af, dict):
            j.allow_failure = False
            j.allow_failure_exit_codes = _wrap(af.get("exit_codes"))
        elif isinstance(af, bool):
            j.allow_failure = af
        else:
            errs.append("%s:allow_failure config should be a boolean value or a hash" % where)
    else:
        j.allow_failure = (j.when == "manual")
    j.needs, j.cross_needs = norm_needs(name, cfg.get("needs"), errs)
    if kind == "bridge" and "trigger" not in cfg and not any("pipeline" in c for c in j.cross_needs):
        errs.append("%s should contain either a trigger or a needs:pipeline" % where)
        return None
    if "dependencies" in cfg:
        if not isinstance(cfg["dependencies"], list):
            errs.append("%s:dependencies config should be an array of strings" % where)
        else:
            j.dependencies = list(cfg["dependencies"])
            if j.needs is not None:
                nn = {n["name"] for n in j.needs}
                for d in j.dependencies:
                    if d not in nn:
                        errs.append("%s config the %s should be part of needs" % (where, d))
    if kind == "job" and "script" in cfg and not (isinstance(cfg["script"], (str, list)) and cfg["script"]):
        errs.append("%s:script config should be a string or a nested array of strings up to 10 levels deep" % where)
    for k in ("script", "before_script", "after_script"):
        if not _script_ok(cfg.get(k)) or (k != "script" and not _script_ok(defaults.get(k))):
            errs.append("%s:%s config should be a string or a nested array of strings up to 10 levels deep" % (where, k))
    j.variables = norm_variables(cfg.get("variables"), where, errs)
    inh = cfg.get("inherit") or {}
    if not isinstance(inh, dict):
        errs.append("%s:inherit config should be a hash" % where)
        inh = {}
    j.inherit_default = True if inh.get("default") is None else inh["default"]
    j.variables_inherit = True if inh.get("variables") is None else inh["variables"]
    j.environment = norm_environment(name, cfg.get("environment"), errs)
    j.trigger = norm_trigger(name, cfg.get("trigger"), errs) if kind == "bridge" else None
    j.resource_group = cfg.get("resource_group")
    for k in DEFAULT_KEYS:
        inherits = j.inherit_default is True or (isinstance(j.inherit_default, list) and k in j.inherit_default)
        if k in cfg:
            val = cfg[k]
        elif inherits and k in defaults:
            val = defaults[k]
        else:
            continue
        if k == "interruptible":
            j.interruptible = val
        elif k == "tags":
            j.tags = val
        elif k == "image":
            j.image = val
        elif k == "retry":
            j.retry = val
    if j.interruptible is None and "interruptible" in cfg:
        j.interruptible = cfg["interruptible"]
    par = cfg.get("parallel")
    if par is not None:
        if isinstance(par, bool):
            errs.append("%s:parallel config should be an integer or a hash" % where)
        elif isinstance(par, int):
            if kind == "bridge":
                errs.append("%s:parallel config must use matrix for trigger jobs" % where)
            elif not 1 <= par <= PARALLEL_LIMIT:
                errs.append("%s:parallel config must be between 1 and %d" % (where, PARALLEL_LIMIT))
        elif isinstance(par, dict):
            if "matrix" not in par:
                errs.append("%s:parallel config missing required keys: matrix" % where)
            elif isinstance(par["matrix"], list):
                for m in par["matrix"]:
                    if not isinstance(m, dict) or not m or any(not _wrap(v) or any(c is None or c == "" for c in _wrap(v)) for v in m.values()):
                        errs.append("%s:parallel:matrix config should be a non-empty hash of non-empty values" % where)
                        break
        else:
            errs.append("%s:parallel config should be an integer or a hash" % where)
    j.scheduling_type = "dag" if (j.needs is not None and not (kind == "bridge" and any("pipeline" in c for c in j.cross_needs))) else "stage"
    if j.rules and not wf_rules:
        last = j.rules[-1]
        if not any(k in last for k in ("if", "changes", "exists")) and last.get("when") != "never" and "when" in last:
            j.warnings.append("%s: may allow multiple pipelines to run for a single action due to `rules:when` clause with no "
                              "`workflow:rules` - read more: https://docs.gitlab.com/ee/ci/troubleshooting.html#pipeline-warnings" % name)
    return j


def _matrix_combos(matrix):
    out = []
    for entry in matrix:
        keys = list(entry.keys())
        lists = [_wrap(entry[k]) for k in keys]
        for combo in itertools.product(*lists):
            out.append(dict(zip(keys, [str(c) for c in combo])))
    return out


def normalize_parallel(jobs, errs):
    expanded = {}
    out = []
    for j in jobs:
        par = j.raw.get("parallel")
        if par is None:
            out.append(j)
            continue
        if isinstance(par, int) and not isinstance(par, bool):
            total = par
            variants = [(f"{j.name} {i}/{total}", i, {}) for i in range(1, total + 1)]
        elif isinstance(par, dict) and isinstance(par.get("matrix"), list):
            combos = _matrix_combos(par["matrix"])
            if len(combos) > PARALLEL_LIMIT:
                errs.append("jobs:%s:parallel config must be a valid matrix with no more than %d jobs" % (j.name, PARALLEL_LIMIT))
                continue
            total = len(combos)
            variants = [("%s: [%s]" % (j.name, ", ".join(c.values())), i + 1, c) for i, c in enumerate(combos)]
        else:
            out.append(j)
            continue
        for nm, inst, mv in variants:
            n = copy.deepcopy(j)
            n.name, n.instance, n.parallel_total = nm, inst, total
            if mv:
                n.variables = [v for v in n.variables if v.key not in mv] + [Item(k, v, source="parallel:matrix") for k, v in mv.items()]
                n.__dict__["matrix_vars"] = mv
            expanded.setdefault(j.name, []).append(n)
            out.append(n)
    for j in out:
        if j.needs:
            new = []
            for nd in j.needs:
                if nd["name"] in expanded:
                    targets = expanded[nd["name"]]
                    flt = (nd.get("parallel") or {}).get("matrix")
                    if flt:
                        targets = [t for t in targets if any(
                            all(t.__dict__.get("matrix_vars", {}).get(k) in [str(x) for x in _wrap(v)] for k, v in f.items())
                            for f in flt)]
                    for t in targets:
                        new.append({**nd, "name": t.name})
                else:
                    new.append(nd)
            j.needs = new
        if j.dependencies:
            deps = []
            for d in j.dependencies:
                deps.extend([t.name for t in expanded[d]] if d in expanded else [d])
            j.dependencies = deps
    return out


def logical_validations(jobs, stages, errs):
    by_name = {j.name: j for j in jobs}
    sidx = {s: i for i, s in enumerate(stages)}
    for j in jobs:
        if j.stage not in sidx:
            errs.append("%s job: chosen stage %s does not exist; available stages are %s" % (j.name, j.stage, ", ".join(stages)))
            continue
        for d in (j.dependencies or []):
            if d not in by_name:
                errs.append("%s job: undefined dependency: %s" % (j.name, d))
            elif sidx.get(by_name[d].stage, 0) > sidx[j.stage]:
                errs.append("%s job: dependency %s is not defined in current or prior stages" % (j.name, d))
        if j.needs:
            nn = {n["name"] for n in j.needs}
            for nd in j.needs:
                if nd["name"] not in by_name:
                    errs.append("%s job: `%s` needs undefined job: `%s`" % (j.name, nd["name"], nd["name"]))
                else:
                    nj = by_name[nd["name"]]
                    if sidx.get(nj.stage, 0) > sidx[j.stage]:
                        errs.append("%s job: `%s` needs job `%s` from a later stage" % (j.name, nd["name"], nd["name"]))
                    if nj.parallel_total and not nd.get("parallel"):
                        errs.append("%s job: `%s` needs `%s` which has been parallelized; use parallel:matrix" % (j.name, nd["name"], nd["name"]))
            if len(nn) > MAX_NEEDS:
                errs.append("%s: one job can only need %d others, but you have listed %d. See needs keyword documentation for more details"
                            % (j.name, MAX_NEEDS, len(nn)))
    return errs


MAX_NEEDS = 50


def load_config(text, ev, opts, project_dir=None):
    from .yamlload import _stringify_keys

    warnings = []
    errs = []
    header_inputs = {}
    try:
        header, content = load_documents(text)
        if header is not None or ev.inputs:
            header_inputs = resolve_inputs(header, ev.inputs, included=False)
            content = interpolate(content, header_inputs)
    except (YamlError, InterpolationError) as e:
        raise ConfigError(str(e))
    if not content:
        raise ConfigError("Please provide content of .gitlab-ci.yml")

    inc = Includer(ev, opts, warnings)
    ctx = IncCtx(project=opts.repo_root.name if opts.repo_root else None,
                 project_dir=project_dir or opts.repo_root,
                 ref=ev.ref, variables=config_variables(ev), top=True,
                 parent_pipeline=(ev.source == "parent_pipeline"))
    try:
        content = inc.process(_stringify_keys(content), ctx)
        content = extend_all(content)
        content = resolve_references(content)
    except IncludeError as e:
        raise ConfigError(str(e))
    content = inject_edge_stages(content)

    stages, root_vars, workflow, jobs = compose(content, warnings, errs)
    if errs:
        raise ConfigError("; ".join(errs), errs)
    jobs = normalize_parallel(jobs, errs)
    if errs:
        raise ConfigError("; ".join(errs), errs)
    errs = logical_validations(jobs, stages, errs)
    if errs:
        raise ConfigError("; ".join(errs), errs)
    for j in jobs:
        warnings.extend(j.warnings)
    return ConfigResult(stages=stages, jobs=jobs, root_variables=root_vars, workflow=workflow,
                        warnings=warnings, includes=inc.log, header_inputs=header_inputs)


IncludeCtx = Includer

from .yamlload import _stringify_keys
