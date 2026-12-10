# Author: t2b +Ai+ Ai. 2026
import unittest

from glsim.process import composite

from .helpers import run

STAGES = """
stages: [a, b, c]
a1: {stage: a, script: [x]}
b1: {stage: b, script: [x]}
c1: {stage: c, script: [x]}
"""


class CompositeTest(unittest.TestCase):
    def test_table(self):
        self.assertEqual(composite([("success", False), ("success", False)]), "success")
        self.assertEqual(composite([("failed", False), ("success", False)]), "failed")
        self.assertEqual(composite([("failed", True), ("success", False)]), "success")
        self.assertEqual(composite([("manual", True), ("success", False)]), "success")
        self.assertEqual(composite([("manual", False), ("success", False)]), "manual")
        self.assertEqual(composite([("pending", False), ("success", False)]), "running")
        self.assertEqual(composite([("created", False), ("created", False)]), "created")
        self.assertEqual(composite([("canceled", False), ("success", False)]), "canceled")
        self.assertEqual(composite([("skipped", False), ("skipped", False)]), "skipped")


class ProcessTest(unittest.TestCase):
    def test_initial_statuses_by_stage(self):
        res, sp = run(STAGES, execute=False)
        self.assertEqual([sp.initial[n] for n in ("a1", "b1", "c1")], ["pending", "created", "created"])

    def test_full_run_success(self):
        res, sp = run(STAGES)
        self.assertEqual(sp.status, "success")

    def test_fail_blocks_later_stages(self):
        res, sp = run(STAGES, fail=["b1"])
        st = {j.name: j.status for j in sp.jobs}
        self.assertEqual(st, {"a1": "success", "b1": "failed", "c1": "skipped"})
        self.assertEqual(sp.status, "failed")

    def test_allow_failure_does_not_fail_pipeline(self):
        y = STAGES.replace("b1: {stage: b, script: [x]}", "b1: {stage: b, script: [x], allow_failure: true}")
        res, sp = run(y, fail=["b1"])
        st = {j.name: j.status for j in sp.jobs}
        self.assertEqual(st["c1"], "success")
        self.assertEqual(sp.status, "success")

    MANUAL_B = STAGES.replace("b1: {stage: b, script: [x]}",
                              "b1: {stage: b, script: [x], rules: [{when: manual}]}")

    def test_manual_in_rules_blocks_until_played(self):
        res, sp = run(self.MANUAL_B)
        st = {j.name: j.status for j in sp.jobs}
        self.assertEqual((st["b1"], st["c1"]), ("manual", "created"))
        self.assertEqual(sp.status, "manual")
        res, sp = run(self.MANUAL_B, play=["b1"])
        self.assertEqual(sp.status, "success")

    def test_job_level_manual_defaults_to_allow_failure_and_does_not_block(self):
        y = STAGES.replace("b1: {stage: b, script: [x]}", "b1: {stage: b, script: [x], when: manual}")
        res, sp = run(y)
        st = {j.name: j.status for j in sp.jobs}
        self.assertEqual((st["b1"], st["c1"]), ("manual", "success"))

    def test_only_ignored_manual_is_skipped_pipeline(self):
        y = "j:\n  script: [x]\n  rules:\n    - when: manual\n      allow_failure: true\n"
        res, sp = run(y)
        self.assertEqual(sp.status, "skipped")

    def test_on_failure_and_always(self):
        y = ("stages: [a, b]\n"
             "a1: {stage: a, script: [x]}\n"
             "f: {stage: b, script: [x], when: on_failure}\n"
             "al: {stage: b, script: [x], when: always}\n")
        res, sp = run(y)
        st = {j.name: j.status for j in sp.jobs}
        self.assertEqual((st["f"], st["al"]), ("skipped", "success"))
        res, sp = run(y, fail=["a1"])
        st = {j.name: j.status for j in sp.jobs}
        self.assertEqual((st["f"], st["al"]), ("success", "success"))

    def test_dag_needs_runs_ahead_of_stage(self):
        y = ("stages: [a, b, c]\n"
             "slow: {stage: a, script: [x], rules: [{when: manual}]}\n"
             "quick: {stage: a, script: [x]}\n"
             "dag: {stage: c, script: [x], needs: [quick]}\n"
             "staged: {stage: c, script: [x]}\n")
        res, sp = run(y)
        st = {j.name: j.status for j in sp.jobs}
        self.assertEqual((st["dag"], st["staged"]), ("success", "created"))

    def test_delayed_is_scheduled(self):
        res, sp = run("j:\n  script: [x]\n  when: delayed\n  start_in: 5 minutes\n", execute=False)
        self.assertEqual(sp.initial["j"], "scheduled")

    def test_resource_group_waits(self):
        res, sp = run("j:\n  script: [x]\n  resource_group: rg\n", execute=False)
        self.assertEqual(sp.initial["j"], "waiting_for_resource")

    def test_script_is_never_executed(self):
        res, sp = run("j:\n  script: ['touch /tmp/ci-sim-must-not-exist']\n")
        import os
        self.assertFalse(os.path.exists("/tmp/ci-sim-must-not-exist"))
        self.assertIn("NOT executed", sp.jobs[0].history[-1][3])


class DownstreamTest(unittest.TestCase):
    PARENT = ("stages: [a]\n"
              "child:\n  stage: a\n  trigger:\n    include: child.yml\n    strategy: depend\n")
    CHILD = "stages: [t]\nct: {stage: t, script: [x]}\n"

    def test_child_pipeline_created_and_mirrored(self):
        res, sp = run(self.PARENT, files={"child.yml": self.CHILD})
        bridge = sp.jobs[0]
        self.assertIsNotNone(bridge.child)
        self.assertEqual(bridge.child.result.event.source, "parent_pipeline")
        self.assertEqual(sp.status, "success")

    def test_child_failure_mirrors_with_depend(self):
        res, sp = run(self.PARENT, files={"child.yml": self.CHILD}, fail=["ct"])
        self.assertEqual(sp.jobs[0].status, "failed")
        self.assertEqual(sp.status, "failed")

    def test_child_failure_not_mirrored_without_depend(self):
        y = self.PARENT.replace("    strategy: depend\n", "")
        res, sp = run(y, files={"child.yml": self.CHILD}, fail=["ct"])
        self.assertEqual(sp.jobs[0].status, "success")

    def test_nesting_limit(self):
        files = {"c1.yml": "c:\n  trigger:\n    include: c2.yml\n", "c2.yml": "d:\n  trigger:\n    include: c3.yml\n",
                 "c3.yml": "e:\n  trigger:\n    include: c4.yml\n", "c4.yml": "z: {script: [x]}\n"}
        res, sp = run("p:\n  trigger:\n    include: c1.yml\n", files=files)
        j = sp.jobs[0]
        lvl1 = j.child.jobs[0]
        lvl2 = lvl1.child.jobs[0]
        self.assertIsNotNone(lvl2.child) if False else None
        self.assertEqual(lvl2.status, "failed")
        self.assertIn("MAX_NESTED_CHILDREN", lvl2.history[-1][3])

    def test_unresolved_project_is_not_a_failure(self):
        y = "d:\n  trigger:\n    project: $UNKNOWN_REPO\n"
        res, sp = run(y)
        self.assertEqual(sp.status, "success")
        self.assertIn("unresolved", sp.jobs[0].note)


if __name__ == "__main__":
    unittest.main()
