# Author: t2b +Ai+ Ai. 2026
import unittest

from .helpers import run

J = "job:\n  script: [x]\n"


def job(res, name="job"):
    return next(o.job for o in res.jobs if o.name == name)


def assert_config_error(tc, y, files=None, **kw):
    res, _ = run(y, files=files, **kw)
    tc.assertEqual((res.status, res.kind), ("failed", "config_error"), y)
    return res


class NullEqualsAbsentTest(unittest.TestCase):
    def test_job_keys(self):
        for key in ("when", "tags", "image", "services", "extends", "before_script", "after_script", "artifacts", "cache",
                    "environment", "retry", "interruptible", "parallel", "resource_group", "inherit", "variables",
                    "needs", "dependencies", "allow_failure", "stage", "rules", "only", "except", "timeout", "coverage"):
            res, _ = run("job:\n  script: [x]\n  %s:\n" % key)
            self.assertEqual(res.status, "created", key)

    def test_root_keys(self):
        for key in ("variables", "stages", "workflow", "default", "before_script", "after_script", "image", "services",
                    "cache", "include"):
            res, _ = run("%s:\n%s" % (key, J))
            self.assertEqual(res.status, "created", key)

    def test_stage_null_is_test(self):
        res, _ = run("job:\n  script: [x]\n  stage:\n")
        self.assertEqual(job(res).stage, "test")

    def test_allow_failure_null_is_default(self):
        res, _ = run("job:\n  script: [x]\n  when: manual\n  allow_failure:\n")
        self.assertTrue(job(res).allow_failure)
        res, _ = run("job:\n  script: [x]\n  allow_failure:\n")
        self.assertFalse(job(res).allow_failure)

    def test_dependencies_null_is_absent(self):
        res, _ = run("job:\n  script: [x]\n  dependencies:\n")
        self.assertIsNone(job(res).dependencies)

    def test_only_null_gets_default_only(self):
        res, _ = run("job:\n  script: [x]\n  only:\n")
        self.assertEqual(job(res).only, {"refs": ["branches", "tags"]})
        res, _ = run("job:\n  script: [x]\n  except:\n")
        self.assertEqual(job(res).only, {"refs": ["branches", "tags"]})

    def test_null_rules_does_not_conflict_with_only(self):
        res, _ = run("job:\n  script: [x]\n  rules:\n  only: [main]\n")
        self.assertEqual(res.status, "created")
        self.assertEqual(job(res).only, {"refs": ["main"]})

    def test_null_only_except_do_not_conflict_with_rules(self):
        for key in ("only", "except"):
            res, _ = run("job:\n  script: [x]\n  rules:\n    - when: always\n  %s:\n" % key)
            self.assertEqual(res.status, "created", key)

    def test_job_null_inherits_default(self):
        y = "default:\n  tags: [a]\n  image: img\n  interruptible: true\n  retry: 2\njob:\n  script: [x]\n  tags:\n  image:\n  interruptible:\n  retry:\n"
        res, _ = run(y)
        j = job(res)
        self.assertEqual((j.tags, j.image, j.interruptible, j.retry), (["a"], "img", True, 2))

    def test_empty_array_tags_overrides_default(self):
        res, _ = run("default:\n  tags: [a]\njob:\n  script: [x]\n  tags: []\n")
        self.assertEqual(job(res).tags, [])

    def test_inherit_default_null_is_true(self):
        res, _ = run("default:\n  tags: [a]\njob:\n  script: [x]\n  inherit:\n    default:\n")
        self.assertEqual(job(res).tags, ["a"])

    def test_inherit_variables_null_is_true(self):
        res, _ = run("variables:\n  A: b\njob:\n  script: [x]\n  inherit:\n    variables:\n")
        o = next(o for o in res.jobs if o.name == "job")
        self.assertEqual({i.key: i.value for i in o.variables}["A"], "b")

    def test_top_level_null_does_not_clash_with_default(self):
        for y in ("image:\ndefault:\n  image: a\n", "image: a\ndefault:\n  image:\n"):
            res, _ = run(y + J)
            self.assertEqual(res.status, "created", y)
        assert_config_error(self, "image: a\ndefault:\n  image: b\n" + J)

    def test_bridge_with_null_trigger(self):
        assert_config_error(self, "job:\n  stage: test\n  trigger:\n")


class RuleNullTest(unittest.TestCase):
    def test_null_clause_keys_are_absent(self):
        for body in ("- if:", "- if:\n      when: always", "- when:", "- changes:", "- exists:",
                     "- when: always\n      start_in:\n      allow_failure:\n      interruptible:\n      needs:"):
            res, _ = run("job:\n  script: [x]\n  rules:\n    %s\n" % body)
            self.assertEqual(res.status, "created", body)
            self.assertTrue(all(v is not None for r in job(res).rules for v in r.values()), body)

    def test_rule_with_null_if_matches(self):
        res, sim = run("job:\n  script: [x]\n  rules:\n    - if:\n      when: manual\n")
        self.assertEqual(res.status, "created")
        self.assertEqual(next(o for o in res.jobs if o.name == "job").when, "manual")

    def test_empty_rule_hash_is_error(self):
        assert_config_error(self, "job:\n  script: [x]\n  rules:\n    - {}\n")

    def test_null_rule_entry_is_error(self):
        assert_config_error(self, "job:\n  script: [x]\n  rules:\n    -\n")

    def test_empty_rules_list_is_error(self):
        assert_config_error(self, "job:\n  script: [x]\n  rules: []\n")

    def test_workflow_rule_null_if(self):
        res, _ = run("workflow:\n  rules:\n    - if:\n" + J)
        self.assertEqual(res.status, "created")

    def test_workflow_rule_null_when(self):
        res, _ = run("workflow:\n  rules:\n    - when:\n" + J)
        self.assertEqual(res.status, "created")

    def test_workflow_rules_key_present_drops_default_only(self):
        ev = dict(source="merge_request_event", mr={"iid": 1, "source_branch": "f", "target_branch": "main"})
        res, _ = run("workflow:\n  rules:\n" + J, **ev)
        self.assertEqual(res.status, "created")
        self.assertIsNone(job(res).only)
        res, _ = run(J, **ev)
        self.assertEqual(res.status, "not_created")


class NeedsNullTest(unittest.TestCase):
    A = "a:\n  script: [x]\n"

    def test_empty_list_starts_immediately(self):
        res, sim = run(self.A + "job:\n  script: [x]\n  stage: deploy\n  needs: []\n", execute=False)
        o = next(o for o in res.jobs if o.name == "job")
        self.assertEqual((o.needs, o.scheduling_type), ([], "dag"))
        self.assertEqual(sim.initial["job"], "pending")

    def test_null_entries_are_ignored(self):
        res, _ = run(self.A + "job:\n  script: [x]\n  stage: deploy\n  needs:\n    -\n    - a\n")
        self.assertEqual(next(o for o in res.jobs if o.name == "job").needs, ["a"])
        res, _ = run(self.A + "job:\n  script: [x]\n  stage: deploy\n  needs:\n    -\n")
        self.assertEqual(res.status, "created")
        self.assertEqual(next(o for o in res.jobs if o.name == "job").needs, [])

    def test_empty_hash_is_error(self):
        assert_config_error(self, self.A + "job:\n  script: [x]\n  needs: {}\n")

    def test_null_job_name_is_error(self):
        res = assert_config_error(self, self.A + "job:\n  script: [x]\n  needs:\n    - job:\n")
        self.assertNotIn("None", res.message)

    def test_empty_need_hash_is_error(self):
        assert_config_error(self, self.A + "job:\n  script: [x]\n  needs:\n    - {}\n")

    def test_null_artifacts_and_optional(self):
        res, _ = run(self.A + "job:\n  script: [x]\n  stage: deploy\n  needs:\n    - job: a\n      artifacts:\n      optional:\n")
        n = job(res).needs[0]
        self.assertEqual((n["artifacts"], n["optional"]), (True, False))


class ScriptNullTest(unittest.TestCase):
    def test_script_null_or_empty_is_error(self):
        for s in ("script:\n", "script: []\n", "script: ''\n"):
            assert_config_error(self, "job:\n  %s" % s)

    def test_null_in_script_lists_is_error(self):
        for key in ("script", "before_script", "after_script"):
            y = "job:\n  script: [x]\n  %s:\n    -\n" % key
            assert_config_error(self, y)
        assert_config_error(self, "default:\n  before_script:\n    -\n" + J)
        assert_config_error(self, "before_script:\n  - [a, ~]\n" + J)

    def test_empty_before_after_script_ok(self):
        res, _ = run("job:\n  script: [x]\n  before_script: []\n  after_script: []\n")
        self.assertEqual(res.status, "created")

    def test_nested_script_ok(self):
        res, _ = run("job:\n  script:\n    - [a, [b]]\n  before_script: x\n")
        self.assertEqual(res.status, "created")


class IncludeNullTest(unittest.TestCase):
    F = {"a.yml": "j2:\n  script: [x]\n"}

    def test_null_include_entries_are_dropped(self):
        res, _ = run("include:\n  -\n  - local: a.yml\n" + J, files=self.F)
        self.assertEqual(sorted(o.name for o in res.jobs), ["j2", "job"])
        res, _ = run("include:\n  -\n" + J)
        self.assertEqual(res.status, "created")

    def test_project_with_null_file_is_error(self):
        assert_config_error(self, "include:\n  - project: a/b\n    file:\n" + J)
        assert_config_error(self, "include:\n  - project: a/b\n    file: []\n" + J)

    def test_null_local_is_error(self):
        assert_config_error(self, "include:\n  - local:\n" + J)

    def test_empty_included_file_is_error(self):
        for body in ("# nothing\n", "~\n", "---\n", "{}\n"):
            res = assert_config_error(self, "include: {local: a.yml}\n" + J, files={"a.yml": body})
            self.assertIn("a.yml", res.message)

    def test_include_rule_null_if_matches(self):
        y = "include:\n  - local: a.yml\n    rules:\n      - if:\n" + J
        res, _ = run(y, files=self.F)
        self.assertEqual(sorted(o.name for o in res.jobs), ["j2", "job"])

    def test_include_rule_null_when_and_changes(self):
        y = "include:\n  - local: a.yml\n    rules:\n      - when:\n        changes:\n" + J
        res, _ = run(y, files=self.F)
        self.assertEqual(sorted(o.name for o in res.jobs), ["j2", "job"])

    def test_include_rule_null_entry_is_error(self):
        assert_config_error(self, "include:\n  - local: a.yml\n    rules:\n      -\n" + J, files=self.F)

    def test_include_null_rules_is_absent(self):
        res, _ = run("include:\n  - local: a.yml\n    rules:\n" + J, files=self.F)
        self.assertEqual(sorted(o.name for o in res.jobs), ["j2", "job"])


class StagesNullTest(unittest.TestCase):
    def test_stages_null_is_default(self):
        res, _ = run("stages:\n" + J)
        self.assertEqual(res.status, "created")

    def test_stages_empty_or_null_entry_is_error(self):
        assert_config_error(self, "stages: []\n" + J)
        assert_config_error(self, "stages:\n  -\n" + J)


class MatrixNullTest(unittest.TestCase):
    def test_invalid_matrix_entries_are_errors(self):
        for m in ("      -\n", "      - {}\n", "      - A:\n", "      - A: []\n", "      - A: [~]\n", "      - A: ''\n"):
            assert_config_error(self, "job:\n  script: [x]\n  parallel:\n    matrix:\n" + m)

    def test_valid_matrix_still_expands(self):
        res, _ = run("job:\n  script: [x]\n  parallel:\n    matrix:\n      - A: [1, 2]\n        B: x\n")
        self.assertEqual([o.name for o in res.jobs], ["job: [1, x]", "job: [2, x]"])

    def test_matrix_null_is_unchanged(self):
        res, _ = run("job:\n  script: [x]\n  parallel:\n    matrix:\n")
        self.assertEqual(res.status, "created")


class AnchorNullTest(unittest.TestCase):
    def test_merge_key_resolving_to_null_is_config_error(self):
        assert_config_error(self, "x: &x\njob:\n  <<: *x\n  script: [x]\n")
        assert_config_error(self, "job:\n  script: [x]\n  variables:\n    <<:\n    A: b\n")

    def test_null_anchor_value_is_absent(self):
        res, _ = run("job:\n  script: [x]\n  variables: &v\n  tags: *v\n  needs: *v\n")
        self.assertEqual(res.status, "created")
        self.assertIsNone(job(res).needs)

    def test_hidden_job_null_anchor_is_error(self):
        assert_config_error(self, ".v: &v\njob:\n  script: [x]\n  variables: *v\n")


if __name__ == "__main__":
    unittest.main()
