# Author: t2b +Ai+ Ai. 2026
"""ci-sim command line.  Simulates GitLab pipeline creation + job processing; never executes any job script."""
import argparse
import dataclasses
import os
import subprocess
import sys
from pathlib import Path

from .config import Options, Source
from .event import Event
from .pipeline import create
from .process import simulate
from .report import render_json, render_mermaid, render_overview, render_pipeline

DEFAULT_MONO = Path.home() / "projects/tm-west/_mono"
DEFAULT_GITLAB = Path.home() / "projects/tm-west/gitlab"


def _kv(items, what):
    out = {}
    for it in items or []:
        if "=" not in it:
            sys.exit("ci-sim: %s expects KEY=VALUE, got %r" % (what, it))
        k, v = it.split("=", 1)
        out[k] = v
    return out


def _split(items):
    out = []
    for it in items or []:
        out.extend(x for x in it.split(",") if x)
    return out


def _git(repo, *a):
    r = subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def build_parser():
    p = argparse.ArgumentParser(prog="ci-sim", description="Simulate GitLab pipeline creation and job processing "
                                "(v17.7.7 semantics). No job script is ever executed.")
    p.add_argument("--repo", default=".", help="project checkout whose .gitlab-ci.yml is simulated (default: cwd)")
    p.add_argument("--file", help="pipeline file (default: <repo>/.gitlab-ci.yml); may be any YAML, e.g. an everything-gitlab master.yml")
    p.add_argument("--project", help="project path for CI_PROJECT_PATH (default: derived from --repo under --mono-root)")
    p.add_argument("--mono-root", help="dir holding <group>/<project> checkouts for include:project (default: $CISIM_MONO_ROOT or ~/projects/tm-west/_mono)")
    p.add_argument("--gitlab-root", help="GitLab source tree for include:template (default: $CISIM_GITLAB_ROOT or ~/projects/tm-west/gitlab)")
    p.add_argument("--includes", choices=("worktree", "git"), default="worktree",
                   help="include:project reads the checkout (worktree) or `git show <ref>:<file>` (git)")
    p.add_argument("--server-host", default="gitlab.com", help="CI_SERVER_HOST: Gitlab hostname, default to gitlab.com")
    p.add_argument("--allow-remote", action="store_true", help="fetch include:remote URLs (network)")
    p.add_argument("--ignore-missing-includes", action="store_true")

    e = p.add_argument_group("event")
    e.add_argument("--event", default="push", help="push | tag | mr | web | api | schedule | trigger | pipeline | external | chat | webide | parent_pipeline")
    e.add_argument("--branch", help="branch name (push/web/api/schedule/trigger)")
    e.add_argument("--tag", help="tag name (push of a tag)")
    e.add_argument("--ref", help="ref name (use with --tag-ref for tags)")
    e.add_argument("--default-branch", help="project default branch (default: from git origin/HEAD, else main)")
    e.add_argument("--protected", dest="protected", action="store_true", default=None)
    e.add_argument("--no-protected", dest="protected", action="store_false")
    e.add_argument("--new-branch", action="store_true", help="push creating the branch (changes: => unknown)")
    e.add_argument("--delete", action="store_true", help="ref deletion push")
    e.add_argument("--commit-message", default="simulated commit")
    e.add_argument("--ci-skip", action="store_true", help="git push -o ci.skip")
    e.add_argument("--ignore-skip-ci", action="store_true")
    e.add_argument("--sha", help="commit sha")
    e.add_argument("--mr-source"); e.add_argument("--mr-target"); e.add_argument("--mr-iid", type=int, default=1)
    e.add_argument("--mr-title", default=""); e.add_argument("--mr-label", action="append")
    e.add_argument("--mr-event", choices=("detached", "merged_result"), default="detached")

    c = p.add_argument_group("inputs for rules:changes / rules:exists / variables")
    c.add_argument("--changed", action="append", help="changed file (repeat or comma separated); omit => unknown")
    c.add_argument("--changed-git", metavar="RANGE", help="compute changed files with `git diff --name-only RANGE` in --repo")
    c.add_argument("--no-changes", action="store_true", help="the diff is known and empty")
    c.add_argument("--compare-to", action="append", metavar="REF=FILES", help="diff for rules:changes:compare_to (FILES comma separated)")
    c.add_argument("--files", action="append", help="repo file list for rules:exists (default: git ls-files of --repo)")
    c.add_argument("--var", action="append", help="pipeline variable KEY=VALUE (web/api/trigger)")
    c.add_argument("--schedule-var", action="append", help="schedule variable KEY=VALUE")
    c.add_argument("--ci-var", action="append", help="project/group/instance CI/CD variable KEY=VALUE")
    c.add_argument("--protected-var", action="append", help="protected CI/CD variable (only on protected refs)")
    c.add_argument("--input", action="append", help="spec:inputs KEY=VALUE for the main file")
    c.add_argument("--kubernetes", action="store_true", help="only:kubernetes active")

    r = p.add_argument_group("execution simulation (statuses only; nothing is run)")
    r.add_argument("--no-run", action="store_true", help="stop after creation processing (initial statuses)")
    r.add_argument("--play", action="append", help="manual job to play (repeat)")
    r.add_argument("--fail", action="append", help="job whose simulated run fails (repeat)")

    o = p.add_argument_group("output")
    o.add_argument("--json", action="store_true"); o.add_argument("--mermaid", action="store_true")
    o.add_argument("-v", "--verbose", action="store_true", help="rule traces, status history, include log")
    o.add_argument("--overview", action="store_true", help="matrix: every job x typical events (default branch, feature branch, MR, web, schedule + --overview-tag)")
    o.add_argument("--overview-tag", action="append", default=[], help="extra tag name column for --overview (repeat)")
    return p


def make_event(a, repo, project_path, default_branch, repo_files):
    kind = a.event
    src = {"mr": "merge_request_event", "tag": "push"}.get(kind, kind)
    tag = False
    ref = a.ref or a.branch
    if kind == "tag" or a.tag:
        tag, ref = True, a.tag or a.ref
        if not ref:
            sys.exit("ci-sim: --tag NAME required for a tag event")
    if src == "merge_request_event":
        ref = a.mr_source or a.branch or a.ref
        if not ref:
            sys.exit("ci-sim: --mr-source required for --event mr")
    elif ref is None:
        ref = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        ref = ref.strip() if ref else default_branch
    changed = None
    if a.changed:
        changed = _split(a.changed)
    elif a.changed_git:
        out = _git(repo, "diff", "--name-only", a.changed_git)
        changed = out.split() if out is not None else None
    elif a.no_changes:
        changed = []
    protected = a.protected if a.protected is not None else (not tag and ref == default_branch and src != "merge_request_event")
    mr = None
    if src == "merge_request_event":
        mr = {"iid": a.mr_iid, "source_branch": ref, "target_branch": a.mr_target or default_branch, "title": a.mr_title,
              "labels": a.mr_label or [], "event_type": a.mr_event}
        if changed is not None:
            mr["changed"] = changed
    ev = Event(source=src, ref=ref, tag=tag, default_branch=default_branch, project_path=project_path, protected=protected,
               commit_message=a.commit_message, ci_skip_option=a.ci_skip, ignore_skip_ci=a.ignore_skip_ci,
               new_branch=a.new_branch, deleted=a.delete, changed=changed, repo_files=repo_files, mr=mr,
               variables=_kv(a.var, "--var"), schedule_variables=_kv(a.schedule_var, "--schedule-var"),
               project_variables=_kv(a.ci_var, "--ci-var"), protected_variables=_kv(a.protected_var, "--protected-var"),
               inputs=_kv(a.input, "--input"), kubernetes_active=a.kubernetes, server_host=a.server_host)
    if a.sha:
        ev.sha = a.sha
    for item in a.compare_to or []:
        k, _, v = item.partition("=")
        ev.compare_to[k] = [x for x in v.split(",") if x]
    return ev


def main(argv=None):
    a = build_parser().parse_args(argv)
    repo = Path(a.repo).resolve()
    mono = Path(a.mono_root or os.environ.get("CISIM_MONO_ROOT") or DEFAULT_MONO)
    gl = Path(a.gitlab_root or os.environ.get("CISIM_GITLAB_ROOT") or DEFAULT_GITLAB)
    pfile = Path(a.file) if a.file else repo / ".gitlab-ci.yml"
    if not pfile.is_file():
        sys.exit("ci-sim: pipeline file not found: %s" % pfile)
    project = a.project
    if not project:
        try:
            project = str(repo.relative_to(mono.resolve()))
        except ValueError:
            project = "group/" + repo.name
    default_branch = a.default_branch
    if not default_branch:
        o = _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
        default_branch = o.strip().split("/", 1)[-1] if o else "main"
    files = _split(a.files) if a.files else None
    if files is None:
        o = _git(repo, "ls-files")
        files = o.split("\n") if o else None
        files = [f for f in files if f] if files else None
    opts = Options(repo_root=repo, mono_root=mono, includes=a.includes, allow_remote=a.allow_remote, gitlab_root=gl,
                   ignore_missing_includes=a.ignore_missing_includes)
    text = pfile.read_text(encoding="utf-8")

    if a.overview:
        base = argparse.Namespace(**vars(a))
        cols = []
        specs = [("push:" + default_branch, dict(event="push", branch=default_branch, tag=None, ref=None)),
                 ("push:feature", dict(event="push", branch="feature/x", tag=None, ref=None)),
                 ("mr", dict(event="mr", mr_source="feature/x", branch=None, tag=None, ref=None)),
                 ("web", dict(event="web", branch=default_branch, tag=None, ref=None)),
                 ("schedule", dict(event="schedule", branch=default_branch, tag=None, ref=None))]
        specs += [("tag:" + t, dict(event="push", tag=t, branch=None, ref=None)) for t in a.overview_tag]
        for label, kw in specs:
            ns = argparse.Namespace(**{**vars(base), **kw})
            if kw.get("tag"):
                ns.event = "tag"
            ev = make_event(ns, repo, project, default_branch, files)
            cols.append((label, create(text, ev, opts)))
        print(render_overview(None, cols))
        return 0

    ev = make_event(a, repo, project, default_branch, files)
    res = create(text, ev, opts)
    if res.status == "created":
        sp = simulate(res, opts, play=a.play or (), fail=a.fail or (), execute=not a.no_run)
    else:
        from .process import SimPipeline
        sp = SimPipeline(result=res, status=res.status)
    if a.json:
        print(render_json(sp))
    elif a.mermaid:
        print(render_mermaid(sp))
    else:
        print(render_pipeline(sp, verbose=a.verbose, show_run=not a.no_run))
    return 0 if res.status in ("created", "skipped", "not_created") else 2


if __name__ == "__main__":
    sys.exit(main())
