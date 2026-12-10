# Author: t2b +Ai+ Ai. 2026
"""Rendering: text / json / mermaid / overview matrix."""
import json

ICON = {"success": "OK ", "failed": "FAIL", "skipped": "skip", "manual": "MAN ", "pending": "pend", "created": "crt ",
        "scheduled": "sch ", "running": "run ", "canceled": "canc", "waiting_for_resource": "wait"}


def _when(o):
    w = o.when
    if o.start_in:
        w += "(%s)" % o.start_in
    if o.allow_failure:
        w += ", allow_failure"
    return w


def _trace_lines(o, indent):
    out = []
    t = o.trace
    if not t:
        return out
    if t and isinstance(t[0], tuple) and len(t[0]) == 3 and isinstance(t[0][0], int):
        for idx, steps, ok in t:
            body = "; ".join("%s=%s" % (txt, "T" if r else "F") for txt, r in steps) or "(no clauses: always matches)"
            out.append("%srule #%d %s: %s" % (indent, idx + 1, "MATCH" if ok else "no", body))
    else:
        for k, v in t:
            out.append("%s%s: %s" % (indent, k, v))
    return out


def render_pipeline(sp, verbose=False, indent="", show_run=True, title=None):
    res = sp.result
    ev = res.event
    L = []
    w = L.append
    if title:
        w("%s%s" % (indent, title))
    if not indent:
        w("[simulation only: no job script is executed; run statuses are modelled from the processing rules]")
    w("%sevent: %s" % (indent, ev.describe()))
    if getattr(ev, "changed", None) is not None and ev.modified_paths() is not None:
        w("%schanged files: %s" % (indent, ", ".join(ev.modified_paths()[:8]) + (" ..." if len(ev.modified_paths()) > 8 else "")))
    elif ev.modified_paths() is None:
        w("%schanged files: unknown for this event (rules:changes evaluate TRUE)" % indent)
    w("%screation chain:" % indent)
    for name, st, detail in res.steps:
        w("%s  %-22s %-5s %s" % (indent, name, st, detail))
    outcome = {"created": "PIPELINE CREATED", "skipped": "NO PIPELINE (skipped)", "not_created": "NO PIPELINE CREATED",
               "failed": "PIPELINE FAILED (config_error)"}[res.status]
    w("%s=> %s%s" % (indent, outcome, "" if res.status == "created" else " - %s" % res.message))
    if res.status == "created":
        if res.workflow_name:
            w("%spipeline name: %s" % (indent, res.workflow_name))
        w("%sstatus after creation: %s%s" % (indent, sp.initial_status, "  ->  after simulated run: %s" % sp.status if show_run else ""))
        for stage, jobs in res.stages:
            ss = sp.initial_stage_status.get(stage, "")
            w("%sstage %s  [%s%s]" % (indent, stage, ss, " -> %s" % sp.stage_status.get(stage) if show_run else ""))
            for o in jobs:
                sj = next(x for x in sp.jobs if x.name == o.name)
                kind = " (bridge)" if o.job.is_bridge else ""
                st = ICON.get(sp.initial[o.name], sp.initial[o.name])
                fin = " -> %s" % ICON.get(sj.status, sj.status) if show_run and sj.status != sp.initial[o.name] else ""
                needs = "  needs=[%s]" % ", ".join(o.needs) if o.needs is not None else ""
                w("%s  - %-34s %s%s  when=%s%s%s" % (indent, o.name, st, fin, _when(o), needs, kind))
                if o.matched_rule is not None:
                    w("%s      via rules #%d" % (indent, o.matched_rule + 1))
                if o.env_name:
                    w("%s      environment: %s" % (indent, o.env_name))
                if verbose:
                    for l in _trace_lines(o, indent + "      "):
                        w(l)
                    for h in sj.history:
                        w("%s      round %d: %s -> %s  (%s)" % (indent, h[0], h[1], h[2], h[3]))
                if sj.note:
                    w("%s      %s" % (indent, sj.note))
                if sj.child is not None:
                    w(render_pipeline(sj.child, verbose, indent + "      | ", show_run, title="downstream:"))
        if res.excluded:
            w("%sexcluded jobs (%d):" % (indent, len(res.excluded)))
            for o in res.excluded:
                w("%s  x %-34s %s" % (indent, o.name, o.reason))
                if verbose:
                    for l in _trace_lines(o, indent + "      "):
                        w(l)
    elif res.errors and len(res.errors) > 1:
        for e in res.errors:
            w("%s  - %s" % (indent, e))
    if verbose and res.config is not None:
        w("%sincludes:" % indent)
        for i in res.config.includes:
            w("%s  %s%s %-8s %s  [%s]" % (indent, "  " * i["depth"], "-", i["kind"], i["location"], i["status"]))
    seen = set()
    wl = [x for x in res.warnings if not (x in seen or seen.add(x))]
    if wl:
        w("%swarnings:" % indent)
        for x in wl:
            w("%s  ! %s" % (indent, x))
    return "\n".join(L)


def to_dict(sp):
    res = sp.result
    d = {"status": res.status, "kind": res.kind, "message": res.message,
         "event": res.event.describe(), "steps": [{"step": a, "status": b, "detail": c} for a, b, c in res.steps],
         "warnings": res.warnings, "pipeline_name": res.workflow_name}
    if res.status == "created":
        d["initial_status"], d["final_status"] = sp.initial_status, sp.status
        d["stages"] = []
        for stage, jobs in res.stages:
            js = []
            for o in jobs:
                sj = next(x for x in sp.jobs if x.name == o.name)
                j = {"name": o.name, "when": o.when, "allow_failure": o.allow_failure, "start_in": o.start_in,
                     "needs": o.needs, "scheduling_type": o.scheduling_type, "bridge": o.job.is_bridge,
                     "matched_rule": None if o.matched_rule is None else o.matched_rule + 1,
                     "initial_status": sp.initial[o.name], "final_status": sj.status, "environment": o.env_name,
                     "history": [{"round": h[0], "from": h[1], "to": h[2], "why": h[3]} for h in sj.history]}
                if sj.child is not None:
                    j["downstream"] = to_dict(sj.child)
                js.append(j)
            d["stages"].append({"name": stage, "initial_status": sp.initial_stage_status.get(stage),
                                "final_status": sp.stage_status.get(stage), "jobs": js})
        d["excluded"] = [{"name": o.name, "reason": o.reason} for o in res.excluded]
    else:
        d["errors"] = res.errors
    return d


def render_json(sp):
    return json.dumps(to_dict(sp), indent=2, ensure_ascii=False)


def render_mermaid(sp):
    res = sp.result
    L = ["flowchart LR"]
    if res.status != "created":
        L.append('  none["%s"]' % res.message.replace('"', "'"))
        return "\n".join(L)
    ids = {}
    n = 0
    for stage, jobs in res.stages:
        L.append('  subgraph S%d["%s"]' % (n, stage.replace('"', "'")))
        for o in jobs:
            ids[o.name] = "J%d" % len(ids)
            shape = '["%s\\n(%s)"]' % (o.name.replace('"', "'"), _when(o))
            L.append("    %s%s" % (ids[o.name], shape))
        L.append("  end")
        n += 1
    prev_stage_jobs = []
    for stage, jobs in res.stages:
        for o in jobs:
            if o.needs is not None:
                for nm in o.needs:
                    if nm in ids:
                        L.append("  %s --> %s" % (ids[nm], ids[o.name]))
            else:
                for p in prev_stage_jobs:
                    L.append("  %s -.-> %s" % (ids[p.name], ids[o.name]))
        prev_stage_jobs = jobs
    return "\n".join(L)


def render_overview(config_jobs, columns):
    """columns: [(label, PipelineResult)] -> table of every config job x event."""
    names = []
    for _, res in columns:
        for j in (res.config.jobs if res.config else []):
            if j.name not in names:
                names.append(j.name)
    cells = {}
    for label, res in columns:
        if res.status != "created":
            continue
        for stage, jobs in res.stages:
            for o in jobs:
                cells[(o.name, label)] = "manual" if o.when == "manual" else ("delayed" if o.when == "delayed" else
                                                                             ("on_failure" if o.when == "on_failure" else
                                                                              ("always" if o.when == "always" else "yes")))
    w0 = max([len(n) for n in names] + [10])
    hdr = "%-*s  " % (w0, "job") + "  ".join("%-10s" % l[:10] for l, _ in columns)
    L = [hdr, "-" * len(hdr)]
    L.append("%-*s  " % (w0, "(pipeline)") + "  ".join("%-10s" % {"created": "created", "skipped": "skipped", "not_created": "none",
                                                                  "failed": "ERROR"}[r.status] for _, r in columns))
    for n in names:
        L.append("%-*s  " % (w0, n) + "  ".join("%-10s" % cells.get((n, l), ".") for l, _ in columns))
    L.append("")
    for l, r in columns:
        if r.status != "created":
            L.append("%s: %s" % (l, r.message))
    return "\n".join(L)
