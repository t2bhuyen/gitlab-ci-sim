# Author: t2b +Ai+ Ai. 2026
import tempfile
from pathlib import Path

from glsim.config import Options
from glsim.event import Event
from glsim.pipeline import create
from glsim.process import simulate


def run(yaml_text, files=None, execute=True, play=(), fail=(), **ev):
    """Create + simulate a pipeline from YAML text in a temp repo."""
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        for name, body in (files or {}).items():
            p = root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body)
        ev.setdefault("repo_files", sorted((files or {}).keys()))
        e = Event(**ev)
        opts = Options(repo_root=root, mono_root=root, includes="worktree")
        res = create(yaml_text, e, opts, project_dir=root)
        return res, simulate(res, opts, play=play, fail=fail, execute=execute)


def names(res):
    return [o.name for o in res.jobs]
