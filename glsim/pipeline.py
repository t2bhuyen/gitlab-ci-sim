# Author: t2b +Ai+ Ai. 2026
import re
from dataclasses import dataclass, field

from .config import ConfigError, load_config
from .rules import Context, eval_policy, evaluate_rules
from .variables import (Collection, Item, expand_variables, global_variables, inherit_yaml_variables, job_variables,
                        merge_variables)

SKIP_PATTERN = re.compile(r"\[(ci[ _-]skip|skip[ _-]ci)\]", re.I)
EDGES = (".pre", ".post")
MAX_NEEDS = 50


@dataclass
class JobOutcome:
    job: object
    included: bool
    reason: str = ""
    when: str = "on_success"
    allow_failure: bool = False
    start_in: str = None
    needs: list = None
    needs_optional: dict = field(default_factory=dict)
    scheduling_type: str = "stage"
    interruptible: bool = None
    matched_rule: int = None
    trace: list = field(default_factory=list)
    variables: list = field(default_factory=list)
    env_name: str = None
    errors: list = field(default_factory=list)

    @property
    def name(self):
        return self.job.name

    @property
    def stage(self):
        return self.job.stage


@dataclass
class PipelineResult:
    status: str
    kind: str = None
    message: str = ""
    steps: list = field(default_factory=list)
    stages: list = field(default_factory=list)
    excluded: list = field(default_factory=list)
    workflow_trace: list = field(default_factory=list)
    workflow_name: str = None
    root_variables: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    config: object = None
    event: object = None
    errors: list = field(default_factory=list)

    @property
    def jobs(self):
        return [j for _, js in self.stages for j in js]


def _step(res, name, status, detail=""):
    res.steps.append((name, status, detail))


def _stop(res, status, kind, message, errors=None):
    res.status, res.kind, res.message = status, kind, message
    res.errors = errors or []
    return res


MSG_EMPTY = "The resulting pipeline would have been empty. Review the `rules` configuration for the relevant jobs."
MSG_WF = "The pipeline did not run. Review the `workflow:rules` configuration for the pipeline."


def _var_str(v):
    """rules / workflow:rules variables value -> string (null => "")."""
    if isinstance(v, dict):
        v = v.get("value")
    return "" if v is None else str(v)


def create(text, ev, opts, project_dir=None):
    res = PipelineResult(status="created", event=ev)

    if not ev.ignore_skip_ci and (SKIP_PATTERN.search(ev.commit_message or "") or ev.ci_skip_option):
        why = "push option ci.skip" if ev.ci_skip_option else "[ci skip] in commit message"
        _step(res, "Skip", "STOP", why)
        return _stop(res, "skipped", "skipped", "Pipeline is skipped (%s); nothing is created" % why)
    _step(res, "Skip", "pass")
    if ev.deleted:
        _step(res, "Validate::Repository", "STOP", "ref deleted")
        return _stop(res, "not_created", "invalid_ref", "A deleted ref cannot have a pipeline")

    try:
        cfg = load_config(text, ev, opts, project_dir)
    except ConfigError as e:
        _step(res, "Config::Process", "FAIL", str(e))
        return _stop(res, "failed", "config_error", "config_error: %s" % e, e.errors)
    res.config = cfg
    res.warnings.extend(cfg.warnings)
    _step(res, "Config::Process", "pass", "%d stages, %d jobs, %d includes" % (len(cfg.stages), len(cfg.jobs), len(cfg.includes)))

    root_vars = list(cfg.root_variables)
    wf = cfg.workflow
    wf_result = None
    if wf.get("rules") is not None:
        gctx = Context(ev, global_variables(ev, cfg.root_variables), ev.repo_files)
        wf_result = evaluate_rules(wf["rules"], "always", gctx)
        res.warnings.extend(gctx.warnings)
        res.workflow_trace = wf_result.trace
        if not wf_result.passes():
            detail = "no rule matched" if wf_result.matched is None else "rule #%d matched with when: never" % (wf_result.matched + 1)
            _step(res, "EvaluateWorkflowRules", "STOP", detail)
            return _stop(res, "not_created", "filtered_by_workflow_rules", MSG_WF)
        _step(res, "EvaluateWorkflowRules", "pass", "rule #%d matched" % (wf_result.matched + 1))
        if wf_result.variables:
            wv = [Item(k, _var_str(v), source="workflow:rules") for k, v in wf_result.variables.items()]
            root_vars = merge_variables(root_vars, wv)
    else:
        _step(res, "EvaluateWorkflowRules", "pass", "no workflow:rules")
    res.root_variables = root_vars

    errors = []
    stage_seeds = []
    seen_names = []
    all_out = []
    for sidx, stage in enumerate(cfg.stages):
        jobs = [j for j in cfg.jobs if j.stage == stage]
        outs = [_seed_job(ev, j, root_vars, errors) for j in jobs]
        all_out.extend(outs)
        incl_names = {o.name for o in outs if o.included}
        lookup = set(seen_names) | incl_names
        for o in outs:
            if o.included:
                _needs_errors(ev, o, lookup, errors)
        seen_names.extend(sorted(incl_names))
        stage_seeds.append((stage, outs))
    if errors:
        _step(res, "Seed", "FAIL", "; ".join(errors))
        return _stop(res, "failed", "config_error", "config_error: %s" % "; ".join(errors), errors)
    _step(res, "Seed", "pass", "%d included, %d excluded" % (sum(1 for o in all_out if o.included), sum(1 for o in all_out if not o.included)))

    res.excluded = [o for o in all_out if not o.included]
    res.stages = [(s, [o for o in outs if o.included]) for s, outs in stage_seeds if any(o.included for o in outs)]

    non_edge = [s for s, _ in res.stages if s not in EDGES]
    if not non_edge:
        _step(res, "Populate", "STOP", "no job included outside .pre/.post" if res.stages else "no job included")
        res.stages = []
        return _stop(res, "not_created", "filtered_by_rules", MSG_EMPTY)
    _step(res, "Populate", "pass", "%d stages" % len(res.stages))

    name = wf.get("name")
    if name:
        gctx = Context(ev, global_variables(ev, root_vars), ev.repo_files)
        n = expand_variables(str(name), gctx.expanded).strip()
        if n:
            res.workflow_name = n
    _step(res, "PopulateMetadata", "pass", "name=%r" % res.workflow_name if res.workflow_name else "")
    return res


def _seed_job(ev, j, root_vars, errors):
    yaml_vars = inherit_yaml_variables(root_vars, j.variables, j.variables_inherit)
    env_name = None
    if j.environment and j.environment.get("name"):
        c = job_variables(ev, j, yaml_vars).sort_and_expand_all()
        env_name = expand_variables(str(j.environment["name"]), (c if not c.errors else job_variables(ev, j, yaml_vars)).to_hash())
    coll = job_variables(ev, j, yaml_vars, env_name)
    ctx = Context(ev, coll, ev.repo_files)
    o = JobOutcome(job=j, included=True, when=j.when, allow_failure=j.allow_failure, start_in=j.start_in,
                   interruptible=j.interruptible, scheduling_type=j.scheduling_type, env_name=env_name)
    o.needs = None if j.needs is None else [n["name"] for n in j.needs]
    o.needs_optional = {n["name"]: n.get("optional", False) for n in (j.needs or [])}

    if j.using_rules:
        r = evaluate_rules(j.rules, j.when, ctx)
        o.trace = r.trace
        if r.errors:
            errors.append("Failed to parse rule for %s: %s" % (j.name, ", ".join(r.errors)))
        if not r.passes():
            o.included = False
            o.reason = "no rule matched" if r.matched is None else "rule #%d matched with when: never" % (r.matched + 1)
        else:
            o.matched_rule = r.matched
            o.when = r.when
            if r.start_in:
                o.start_in = r.start_in
            if r.allow_failure is not None:
                o.allow_failure = r.allow_failure
            if r.interruptible is not None:
                o.interruptible = r.interruptible
            if r.needs is not None:
                nn = r.needs if isinstance(r.needs, list) else [r.needs]
                o.needs, o.needs_optional = [], {}
                for n in nn:
                    nm = n if isinstance(n, str) else n.get("job") or n.get("name")
                    o.needs.append(nm)
                    o.needs_optional[nm] = False if isinstance(n, str) else bool(n.get("optional"))
                o.scheduling_type = "dag"
            if r.variables:
                rv = [Item(k, _var_str(v), source="rules:variables") for k, v in r.variables.items()]
                yaml_vars = merge_variables(yaml_vars, rv)
    elif j.only is not None or j.except_ is not None:
        only = eval_policy(j.only, ev, ctx) if j.only else {}
        exc = eval_policy(j.except_, ev, ctx) if j.except_ else {}
        o.trace = [("only", only), ("except", exc)]
        failed_only = [k for k, v in only.items() if not v]
        hit_except = [k for k, v in exc.items() if v]
        if failed_only:
            o.included, o.reason = False, "only: %s not satisfied" % ", ".join(failed_only)
        elif hit_except:
            o.included, o.reason = False, "except: %s matched" % ", ".join(hit_except)
        else:
            o.reason = "only/except satisfied"
    else:
        o.reason = "no rules/only/except"
    o.variables = yaml_vars
    o.errors = list(ctx.warnings)
    return o


def _needs_errors(ev, o, lookup, errors):
    j = o.job
    if j.needs is not None:
        if len(j.needs) > MAX_NEEDS:
            errors.append("%s: one job can only need %d others, but you have listed %d. See needs keyword documentation for more details"
                          % (j.name, MAX_NEEDS, len(j.needs)))
        else:
            for n in j.needs:
                if not n.get("optional") and n["name"] not in lookup:
                    errors.append("'%s' job needs '%s' job, but '%s' is not in any previous stage" % (j.name, n["name"], n["name"]))
    c = job_variables(ev, j, o.variables, o.env_name).sort_and_expand_all()
    for e in c.errors:
        errors.append("%s: %s" % (j.name, e))
