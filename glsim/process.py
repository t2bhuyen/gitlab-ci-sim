# Author: t2b +Ai+ Ai. 2026
import dataclasses
import subprocess
from dataclasses import dataclass, field

import yaml

from .config import Options
from .event import Event
from .pipeline import create
from .variables import expand_variables, job_variables

COMPLETED = ("success", "failed", "canceled", "skipped")
MAX_NESTED_CHILDREN = 2
MAX_ROUNDS = 100


def composite(pairs, dag=False):
    """Gitlab::Ci::Status::Composite.  pairs: [(status, allow_failure)].  None for no jobs."""
    if not pairs:
        return None
    s = set()
    for st, af in pairs:
        if st in ("failed", "canceled") and af:
            s.add("success_with_warnings")
        elif st == "manual" and af:
            s.add("ignored")
        else:
            s.add(st)

    def only(*allowed):
        return s <= set(allowed)

    if dag and ("skipped" in s or "ignored" in s):
        return "skipped"
    if only("skipped", "ignored"):
        return "skipped"
    if only("success", "skipped", "success_with_warnings", "ignored"):
        return "success"
    if only("created", "success_with_warnings", "ignored"):
        return "created"
    if only("preparing", "success_with_warnings", "ignored"):
        return "preparing"
    if only("canceled", "success", "skipped", "success_with_warnings", "ignored"):
        return "canceled"
    if only("pending", "created", "skipped", "success_with_warnings", "ignored"):
        return "pending"
    if s & {"running", "pending"}:
        return "running"
    for st in ("waiting_for_resource", "waiting_for_callback", "manual", "scheduled", "preparing"):
        if st in s:
            return st
    if "created" in s:
        return "running"
    if "canceling" in s:
        return "canceling"
    return "failed"


def valid_statuses(when, dag):
    if when in ("on_success", "manual", "delayed"):
        return ("success",) if dag else ("success", "skipped")
    if when == "on_failure":
        return ("failed",)
    if when == "always":
        return ("success", "failed", "skipped")
    return ()


@dataclass
class SimJob:
    o: object
    status: str = "created"
    history: list = field(default_factory=list)
    child: object = None
    note: str = ""

    @property
    def name(self):
        return self.o.name

    @property
    def job(self):
        return self.o.job

    @property
    def allow_failure(self):
        return self.o.allow_failure

    def set(self, rnd, to, why):
        self.history.append((rnd, self.status, to, why))
        self.status = to


@dataclass
class SimPipeline:
    result: object
    jobs: list = field(default_factory=list)
    initial: dict = field(default_factory=dict)
    stage_status: dict = field(default_factory=dict)
    initial_stage_status: dict = field(default_factory=dict)
    status: str = "created"
    initial_status: str = None
    rounds: int = 0
    notes: list = field(default_factory=list)


def _process_status(sj):
    j, o = sj.job, sj.o
    if o.when == "delayed" and o.start_in:
        return "scheduled", "delayed with start_in=%s" % o.start_in
    if o.when in ("manual", "delayed"):
        return "manual", "%s action (blocking)" % o.when if not o.allow_failure else "%s action (allow_failure)" % o.when
    if j.resource_group:
        return "waiting_for_resource", "resource_group %s" % j.resource_group
    return "pending", "enqueued"


def _dag_sorted(jobs):
    names = {sj.name: sj for sj in jobs}
    out, seen = [], set()

    def visit(sj):
        if sj.name in seen:
            return
        seen.add(sj.name)
        for n in (sj.o.needs or []):
            if n in names:
                visit(names[n])
        out.append(sj)

    for sj in jobs:
        visit(sj)
    return out


def _process_pass(sp, rnd):
    by_name = {sj.name: sj for sj in sp.jobs}
    stages = [s for s, _ in sp.result.stages]
    changed_any = False
    changed = True
    while changed:
        changed = False
        for idx, stage in enumerate(stages):
            for sj in _dag_sorted([x for x in sp.jobs if x.o.stage == stage and x.status == "created"]):
                dag = sj.o.needs is not None
                if dag:
                    deps = [by_name[n] for n in sj.o.needs if n in by_name]
                    prev = composite([(d.status, d.allow_failure) for d in deps], dag=True)
                    prev_desc = "needs [%s]" % ", ".join("%s=%s" % (d.name, d.status) for d in deps)
                else:
                    prior = [x for x in sp.jobs if stages.index(x.o.stage) < idx]
                    prev = composite([(x.status, x.allow_failure) for x in prior])
                    prev_desc = "stages before `%s`" % stage
                prev = prev or "success"
                if prev not in COMPLETED:
                    continue
                if prev in valid_statuses(sj.o.when, dag):
                    to, why = _process_status(sj)
                    sj.set(rnd, to, "%s=%s -> %s" % (prev_desc, prev, why))
                else:
                    sj.set(rnd, "skipped", "%s=%s not accepted by when=%s%s" % (prev_desc, prev, sj.o.when, " (dag job)" if dag else ""))
                changed = changed_any = True
    return changed_any


def _status_by_stage(sp):
    out = {}
    for stage, _ in sp.result.stages:
        out[stage] = composite([(x.status, x.allow_failure) for x in sp.jobs if x.o.stage == stage]) or "created"
    return out


def _reset_dependents(sp, played, rnd):
    """ResetSkippedJobsService: skipped jobs after a played/retried job are processed again."""
    stages = [s for s, _ in sp.result.stages]
    pidx = stages.index(played.o.stage)
    desc = {played.name}
    grew = True
    while grew:
        grew = False
        for sj in sp.jobs:
            if sj.name not in desc and sj.o.needs and any(n in desc for n in sj.o.needs):
                desc.add(sj.name)
                grew = True
    for sj in sp.jobs:
        if sj.status == "skipped" and (stages.index(sj.o.stage) > pidx and sj.o.needs is None or sj.name in desc):
            sj.set(rnd, "created", "reset after %s was played" % played.name)


def _default_branch(opts, project):
    from .config import Source
    src = Source(opts)
    d = src.project_dir(project)
    if d is None:
        return None, None
    rc, out, _ = src._git(d, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if rc == 0 and out.strip():
        return d, out.strip().split("/", 1)[-1]
    return d, src.current_branch(d)


def _bridge_vars(sj, ev):
    c = job_variables(ev, sj.job, sj.o.variables, sj.o.env_name).sort_and_expand_all()
    h = c.to_hash() if not c.errors else job_variables(ev, sj.job, sj.o.variables, sj.o.env_name).to_hash()
    return h


def _trigger(sj, parent_sp, opts, rnd, play, fail):
    ev = parent_sp.result.event
    trig = sj.job.trigger
    h = _bridge_vars(sj, ev)
    fw = trig.get("forward") or {}
    fwd = {}
    if fw.get("yaml_variables", True):
        for it in sj.o.variables:
            fwd[it.key] = h.get(it.key, it.value)
    if fw.get("pipeline_variables", False):
        fwd.update(ev.variables)
    if trig.get("include"):
        if ev.depth >= MAX_NESTED_CHILDREN:
            return None, "reached_max_descendant_pipelines_depth (MAX_NESTED_CHILDREN=%d)" % MAX_NESTED_CHILDREN
        if any("artifact" in i for i in trig["include"]):
            return None, "NOTSIM child config comes from a job artifact (dynamic, generated at runtime): not simulated"
        text = yaml.safe_dump({"include": [dict(i) for i in trig["include"]]})
        cev = dataclasses.replace(ev, source="parent_pipeline", parent=ev, depth=ev.depth + 1, forwarded_variables=fwd,
                                  variables={}, schedule_variables={}, ignore_skip_ci=True, inputs={})
        res = create(text, cev, opts)
        return res, "child pipeline (parent_pipeline) from trigger:include"
    proj = expand_variables(str(trig.get("project", "")), h).lower()
    if not proj or "$" in proj:
        return None, "NOTSIM trigger:project `%s` is unresolved (pass --var / --ci-var for it); downstream not simulated" % trig.get("project")
    d, default = _default_branch(opts, proj)
    if d is None:
        return None, "NOTSIM downstream project `%s` not found in --mono-root; not simulated" % proj
    if proj == ev.project_path:
        return None, "invalid_bridge_trigger (cross-project trigger to the same project)"
    f = d / ".gitlab-ci.yml"
    if not f.is_file():
        return None, "NOTSIM downstream project `%s` has no .gitlab-ci.yml in its checkout; not simulated" % proj
    branch = expand_variables(str(trig["branch"]), h) if trig.get("branch") else default
    dev = Event(source="pipeline", ref=branch, tag=False, project_path=proj, default_branch=default or branch,
                forwarded_variables=fwd, ignore_skip_ci=True, server_host=ev.server_host, parent=ev, depth=0,
                project_variables=dict(ev.project_variables))
    dopts = dataclasses.replace(opts, repo_root=d)
    res = create(f.read_text(encoding="utf-8"), dev, dopts, project_dir=d)
    return res, "multi-project pipeline (source=pipeline) %s @ %s" % (proj, branch)


def _bridge_run(sj, sp, opts, rnd, play, fail):
    trig = sj.job.trigger
    if trig is None:
        sj.note = "needs:pipeline (upstream pipeline artifacts) is not simulated"
        sj.set(rnd, "success", sj.note)
        return
    res, desc = _trigger(sj, sp, opts, rnd, play, fail)
    if res is None and desc.startswith("NOTSIM "):
        sj.note = desc[7:]
        sj.set(rnd, "success", "assumed success; " + sj.note)
        return
    sj.note = desc
    if res is None:
        sj.set(rnd, "failed", "downstream not created: %s" % desc)
        return
    if res.status != "created":
        sj.set(rnd, "failed", "downstream_pipeline_creation_failed: %s" % res.message)
        sj.child = SimPipeline(result=res, status=res.status)
        return
    sj.child = simulate(res, opts, play, fail)
    cs = sj.child.status
    if trig.get("strategy") == "depend":
        to = {"success": "success", "canceled": "canceled"}.get(cs, "failed" if cs in ("failed", "skipped") else "running")
        sj.set(rnd, to, "%s; strategy: depend mirrors downstream status (%s)" % (desc, cs))
    else:
        sj.set(rnd, "success", "%s; downstream status %s is not mirrored (no strategy: depend)" % (desc, cs))


def simulate(result, opts, play=(), fail=(), execute=True):
    sp = SimPipeline(result=result, jobs=[SimJob(o) for o in result.jobs])
    play, fail = set(play), set(fail)
    rnd = 0
    _process_pass(sp, rnd)
    sp.initial = {sj.name: sj.status for sj in sp.jobs}
    sp.initial_stage_status = _status_by_stage(sp)
    sp.initial_status = composite([(x.status, x.allow_failure) for x in sp.jobs]) or "created"
    if execute:
        for rnd in range(1, MAX_ROUNDS):
            sp.rounds = rnd
            progressed = False
            for sj in sp.jobs:
                if sj.status == "manual" and sj.name in play:
                    sj.set(rnd, "pending", "played by user")
                    sj.o.__dict__["played"] = True
                    progressed = True
                elif sj.status == "waiting_for_resource":
                    sj.set(rnd, "pending", "resource group free (simulated)")
                    progressed = True
                elif sj.status == "scheduled":
                    sj.set(rnd, "pending", "start_in elapsed (simulated)")
                    progressed = True
            for sj in sp.jobs:
                if sj.status != "pending":
                    continue
                progressed = True
                if sj.job.is_bridge:
                    sj.set(rnd, "running", "bridge creates downstream pipeline")
                    _bridge_run(sj, sp, opts, rnd, play, fail)
                elif sj.name in fail or sj.job.base_name in fail:
                    sj.set(rnd, "failed", "simulated: forced failure by --fail (script is NOT executed)")
                else:
                    sj.set(rnd, "success", "simulated: assumed success (script is NOT executed)")
                if sj.o.__dict__.get("played") and sj.status == "success":
                    _reset_dependents(sp, sj, rnd)
            if _process_pass(sp, rnd):
                progressed = True
            if not progressed:
                break
    sp.stage_status = _status_by_stage(sp)
    sp.status = composite([(x.status, x.allow_failure) for x in sp.jobs]) or "created"
    return sp
