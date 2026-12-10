# Author: t2b +Ai+ Ai. 2026
import re
from dataclasses import dataclass

_ID = r"[a-zA-Z_][a-zA-Z0-9_]*"

_EXPAND_RE = re.compile(r"\$(%s)|\$\{(%s)\}|%%(%s)%%" % (_ID, _ID, _ID))
_ITEM_RE = re.compile(r"\$\$|%%|\$(?P<k1>%s)|\$\{(?P<k2>%s)?\}|%%(?P<k3>%s)%%" % (_ID, _ID, _ID))


@dataclass
class Item:
    key: str
    value: object = ""
    raw: bool = False
    file: bool = False
    masked: bool = False
    source: str = ""

    def depends_on(self):
        if self.raw or not isinstance(self.value, str):
            return None
        if "$" not in self.value and "%" not in self.value:
            return None
        refs = []
        for m in _ITEM_RE.finditer(self.value):
            k = m.group("k1") or m.group("k2") or m.group("k3")
            if k:
                refs.append(k)
        return refs

    def copy(self, **kw):
        d = dict(key=self.key, value=self.value, raw=self.raw, file=self.file, masked=self.masked, source=self.source)
        d.update(kw)
        return Item(**d)


class Collection:
    def __init__(self, items=(), errors=None):
        self.items = list(items)
        self.errors = errors or []

    def append(self, item):
        self.items.append(item)
        return self

    def extend(self, items):
        for i in items:
            self.append(i)
        return self

    def __iter__(self):
        return iter(self.items)

    def __len__(self):
        return len(self.items)

    def get(self, key):
        """Collection#[] -> the LAST item with that key."""
        for it in reversed(self.items):
            if it.key == key:
                return it
        return None

    def to_hash(self):
        out = {}
        for it in self.items:
            out[it.key] = it.value
        return out

    def _sorted_groups(self):
        """Return (order, errors). order = item indexes, dependencies first. errors on circular refs."""
        by_key = {}
        for i, it in enumerate(self.items):
            by_key.setdefault(it.key, []).append(i)
        deps = []
        for it in self.items:
            refs = it.depends_on() or []
            ch = []
            for r in refs:
                ch.extend(by_key.get(r, []))
            deps.append(ch)
        index, low, onstack, stack, counter = {}, {}, set(), [], [0]
        order, errors = [], []

        def strong(v):
            work = [(v, iter(deps[v]))]
            index[v] = low[v] = counter[0]
            counter[0] += 1
            stack.append(v)
            onstack.add(v)
            while work:
                node, it = work[-1]
                adv = False
                for w in it:
                    if w not in index:
                        index[w] = low[w] = counter[0]
                        counter[0] += 1
                        stack.append(w)
                        onstack.add(w)
                        work.append((w, iter(deps[w])))
                        adv = True
                        break
                    elif w in onstack:
                        low[node] = min(low[node], index[w])
                if adv:
                    continue
                work.pop()
                if work:
                    parent = work[-1][0]
                    low[parent] = min(low[parent], low[node])
                if low[node] == index[node]:
                    comp = []
                    while True:
                        w = stack.pop()
                        onstack.discard(w)
                        comp.append(w)
                        if w == node:
                            break
                    if len(comp) > 1:
                        errors.append(sorted(comp))
                    order.extend(sorted(comp))

        for v in range(len(self.items)):
            if v not in index:
                strong(v)
        return order, errors

    def sort_and_expand_all(self):
        """Collection#sort_and_expand_all.  Returns Collection (unexpanded + errors when circular)."""
        order, cycles = self._sorted_groups()
        if cycles:
            names = [[self.items[i].key for i in c] for c in cycles]
            return Collection(self.items, ["circular variable reference detected: %s" % names])
        out = Collection()
        for i in order:
            it = self.items[i]
            if it.depends_on() is None:
                out.append(it)
                continue
            out.append(it.copy(value=out.expand_value(it.value, keep_undefined=False)))
        return out

    def expand_value(self, value, keep_undefined=False):
        def sub(m):
            full = m.group(0)
            name = m.group("k1") or m.group("k2") or m.group("k3")
            if not name:
                return full
            v = self.get(name)
            if v is not None:
                return v.value if v.value is not None else ""
            return full if keep_undefined else ""
        return _ITEM_RE.sub(sub, value)


def expand_variables(value, variables, keep_undefined=False):
    if not isinstance(value, str):
        return value
    h = variables.to_hash() if isinstance(variables, Collection) else variables

    def sub(m):
        name = m.group(1) or m.group(2) or m.group(3)
        v = h.get(name)
        if v is None:
            return m.group(0) if keep_undefined else ""
        return v
    return _EXPAND_RE.sub(sub, value)


def merge_variables(current, new):
    """variables/helpers.rb merge_variables: (new + current).uniq by key  (first wins => `new` overrides)."""
    if not new:
        return list(current or [])
    seen, out = set(), []
    for it in list(new) + list(current or []):
        if it.key in seen:
            continue
        seen.add(it.key)
        out.append(it)
    return out


def inherit_yaml_variables(root, job, inheritance):
    if inheritance is True or inheritance is None:
        base = list(root)
    elif inheritance is False:
        base = []
    else:
        base = [v for v in root if v.key in inheritance]
    return merge_variables(base, job)


def slugify(s):
    s = re.sub(r"[^a-z0-9]", "-", (s or "").lower())[:63]
    return s.strip("-")


VERSION = "17.7.7-ee"


def project_predefined(ev):
    path = ev.project_path
    name = path.rsplit("/", 1)[-1]
    ns = path.rsplit("/", 1)[0] if "/" in path else ""
    host = ev.server_host
    url = "https://%s" % host
    v = [
        ("CI", "true"), ("GITLAB_CI", "true"), ("CI_SERVER", "yes"),
        ("CI_SERVER_URL", url), ("CI_SERVER_HOST", host), ("CI_SERVER_PORT", "443"), ("CI_SERVER_PROTOCOL", "https"),
        ("CI_SERVER_FQDN", host), ("CI_SERVER_NAME", "GitLab"), ("CI_SERVER_VERSION", VERSION),
        ("CI_SERVER_VERSION_MAJOR", "17"), ("CI_SERVER_VERSION_MINOR", "7"), ("CI_SERVER_VERSION_PATCH", "7"),
        ("CI_SERVER_REVISION", "simulated"),
        ("CI_API_V4_URL", url + "/api/v4"), ("CI_API_GRAPHQL_URL", url + "/api/graphql"),
        ("CI_PROJECT_ID", "1"), ("CI_PROJECT_NAME", name), ("CI_PROJECT_TITLE", name),
        ("CI_PROJECT_PATH", path), ("CI_PROJECT_PATH_SLUG", slugify(path)),
        ("CI_PROJECT_NAMESPACE", ns), ("CI_PROJECT_ROOT_NAMESPACE", ns.split("/")[0] if ns else ""),
        ("CI_PROJECT_URL", "%s/%s" % (url, path)), ("CI_PROJECT_VISIBILITY", "private"),
        ("CI_PROJECT_DESCRIPTION", ""), ("CI_PROJECT_REPOSITORY_LANGUAGES", ""),
        ("CI_DEFAULT_BRANCH", ev.default_branch), ("CI_CONFIG_PATH", ".gitlab-ci.yml"),
    ]
    return [Item(k, val, source="predefined") for k, val in v]


def pipeline_predefined(ev, persisted=False, iid_known=True):
    src = ev.source
    v = [("CI_PIPELINE_IID", str(ev.iid) if iid_known else ""), ("CI_PIPELINE_SOURCE", src),
         ("CI_PIPELINE_CREATED_AT", None), ("CI_PIPELINE_NAME", None)]
    if persisted:
        v += [("CI_PIPELINE_ID", "1"), ("CI_PIPELINE_URL", "https://%s/%s/-/pipelines/1" % (ev.server_host, ev.project_path))]
    ref_name = (ev.mr or {}).get("source_branch", ev.ref) if ev.merge_request else ev.ref
    msg = ev.commit_message or ""
    title = ev.commit_title or msg.split("\n", 1)[0]
    desc = msg[len(title):].lstrip("\n") if msg.startswith(title) else ""
    v += [("CI_COMMIT_SHA", ev.sha), ("CI_COMMIT_SHORT_SHA", ev.sha[:8]),
          ("CI_COMMIT_BEFORE_SHA", ev.effective_before_sha),
          ("CI_COMMIT_REF_NAME", ref_name), ("CI_COMMIT_REF_SLUG", slugify(ref_name))]
    if ev.branch:
        v.append(("CI_COMMIT_BRANCH", ev.ref))
    v += [("CI_COMMIT_MESSAGE", msg), ("CI_COMMIT_TITLE", title), ("CI_COMMIT_DESCRIPTION", desc),
          ("CI_COMMIT_REF_PROTECTED", "true" if ev.protected else "false"),
          ("CI_COMMIT_TIMESTAMP", "2026-01-01T00:00:00+00:00"), ("CI_COMMIT_AUTHOR", ev.commit_author)]
    if ev.tag:
        v.append(("CI_COMMIT_TAG", ev.ref))
    if ev.merge_request:
        mr = ev.mr or {}
        iid = str(mr.get("iid", 1))
        v += [("CI_MERGE_REQUEST_EVENT_TYPE", "merged_result" if ev.merged_result else "detached"),
              ("CI_MERGE_REQUEST_SOURCE_BRANCH_SHA", ev.sha if not ev.merged_result else ev.sha),
              ("CI_MERGE_REQUEST_TARGET_BRANCH_SHA", mr.get("target_sha", "") if ev.merged_result else ""),
              ("CI_MERGE_REQUEST_ID", iid), ("CI_MERGE_REQUEST_IID", iid),
              ("CI_MERGE_REQUEST_REF_PATH", "refs/merge-requests/%s/head" % iid),
              ("CI_MERGE_REQUEST_PROJECT_ID", "1"), ("CI_MERGE_REQUEST_PROJECT_PATH", ev.project_path),
              ("CI_MERGE_REQUEST_PROJECT_URL", "https://%s/%s" % (ev.server_host, ev.project_path)),
              ("CI_MERGE_REQUEST_TARGET_BRANCH_NAME", mr.get("target_branch", ev.default_branch)),
              ("CI_MERGE_REQUEST_TARGET_BRANCH_PROTECTED", "true" if mr.get("target_protected", True) else "false"),
              ("CI_MERGE_REQUEST_TITLE", mr.get("title", "")), ("CI_MERGE_REQUEST_DESCRIPTION", mr.get("description", "")),
              ("CI_MERGE_REQUEST_SQUASH_ON_MERGE", "false"),
              ("CI_MERGE_REQUEST_SOURCE_PROJECT_ID", "1"), ("CI_MERGE_REQUEST_SOURCE_PROJECT_PATH", ev.project_path),
              ("CI_MERGE_REQUEST_SOURCE_PROJECT_URL", "https://%s/%s" % (ev.server_host, ev.project_path)),
              ("CI_MERGE_REQUEST_SOURCE_BRANCH_NAME", mr.get("source_branch", ev.ref)),
              ("CI_MERGE_REQUEST_SOURCE_BRANCH_PROTECTED", "false")]
        if mr.get("labels"):
            v.append(("CI_MERGE_REQUEST_LABELS", ",".join(mr["labels"])))
        if mr.get("milestone"):
            v.append(("CI_MERGE_REQUEST_MILESTONE", mr["milestone"]))
        if mr.get("assignees"):
            v.append(("CI_MERGE_REQUEST_ASSIGNEES", ",".join(mr["assignees"])))
    if ev.kubernetes_active:
        v.append(("CI_KUBERNETES_ACTIVE", "true"))
    return [Item(k, val, source="predefined") for k, val in v]


def job_predefined(job, env_name=None):
    v = [("CI_JOB_NAME", job.name), ("CI_JOB_NAME_SLUG", slugify(job.name)), ("CI_JOB_STAGE", job.stage)]
    if job.when in ("manual", "delayed"):
        v.append(("CI_JOB_MANUAL", "true"))
    v.append(("CI_NODE_TOTAL", str(job.parallel_total or 1)))
    if job.instance:
        v.append(("CI_NODE_INDEX", str(job.instance)))
    if env_name:
        v.append(("CI_ENVIRONMENT_NAME", env_name))
    return [Item(k, val, source="job") for k, val in v]


def user_variables(ev):
    return [Item("GITLAB_USER_ID", "1", source="user"), Item("GITLAB_USER_EMAIL", ev.user_email, source="user"),
            Item("GITLAB_USER_LOGIN", ev.user_login, source="user"), Item("GITLAB_USER_NAME", ev.user_name, source="user")]


def secret_variables(ev):
    out = [Item(k, v, source="project/group/instance setting") for k, v in ev.project_variables.items()]
    if ev.protected:
        out += [Item(k, v, source="protected CI/CD setting") for k, v in ev.protected_variables.items()]
    return out


def user_supplied(ev):
    out = [Item(k, v, source="pipeline variable") for k, v in ev.variables.items()]
    out += [Item(k, v, source="forwarded from parent") for k, v in ev.forwarded_variables.items()]
    return out


def schedule_variables(ev):
    return [Item(k, v, source="schedule variable") for k, v in ev.schedule_variables.items()]


def config_variables(ev):
    """Builder#config_variables -- what include: (rules / paths) can see. No yaml vars, no user vars."""
    return Collection(project_predefined(ev) + pipeline_predefined(ev) + secret_variables(ev)
                      + user_supplied(ev) + schedule_variables(ev))


def global_variables(ev, root_yaml):
    """workflow:rules context (Build::Context::Global): job vars stripped, root yaml variables only."""
    items = project_predefined(ev) + pipeline_predefined(ev, iid_known=False) + list(root_yaml) \
        + user_variables(ev) + secret_variables(ev) + user_supplied(ev) + schedule_variables(ev)
    return Collection([i for i in items if not re.match(r"CI_(JOB|BUILD)", i.key)])


def job_variables(ev, job, yaml_vars, env_name=None):
    """Builder#scoped_variables_for_pipeline_seed (Build::Context::Build)."""
    return Collection(job_predefined(job, env_name) + project_predefined(ev) + pipeline_predefined(ev)
                      + list(yaml_vars) + user_variables(ev) + secret_variables(ev)
                      + user_supplied(ev) + schedule_variables(ev))
