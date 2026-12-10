# Author: t2b +Ai+ Ai. 2026
import unittest

from .helpers import names, run

BASIC = """
stages: [build, test, deploy]
build:
  stage: build
  script: [x]
test:
  stage: test
  script: [x]
deploy:
  stage: deploy
  script: [x]
  rules:
    - if: '$CI_COMMIT_BRANCH == "main"'
      when: manual
"""


class CreationTest(unittest.TestCase):
    def test_branch_push_default_only_refs(self):
        res, sp = run(BASIC, ref="feature")
        self.assertEqual(names(res), ["build", "test"])

    def test_main_has_manual_deploy_and_pipeline_is_blocked(self):
        res, sp = run(BASIC, ref="main")
        self.assertEqual(names(res), ["build", "test", "deploy"])
        self.assertEqual(sp.initial["deploy"], "created")
        self.assertEqual(sp.status, "manual")

    def test_ci_skip(self):
        res, _ = run(BASIC, commit_message="wip [ci skip]")
        self.assertEqual(res.status, "skipped")

    def test_ci_skip_ignored_for_ignore_flag(self):
        res, _ = run(BASIC, commit_message="wip [ci skip]", ignore_skip_ci=True)
        self.assertEqual(res.status, "created")

    def test_workflow_rules_filter(self):
        y = "workflow:\n  rules:\n    - if: '$CI_COMMIT_TAG'\njob:\n  script: [x]\n"
        res, _ = run(y, ref="main")
        self.assertEqual((res.status, res.kind), ("not_created", "filtered_by_workflow_rules"))
        res, _ = run(y, ref="v1", tag=True)
        self.assertEqual(res.status, "created")

    def test_all_jobs_filtered_is_empty_pipeline(self):
        y = "job:\n  script: [x]\n  rules:\n    - if: '$CI_COMMIT_TAG'\n"
        res, _ = run(y, ref="main")
        self.assertEqual((res.status, res.kind), ("not_created", "filtered_by_rules"))

    def test_only_pre_post_is_empty(self):
        y = "job:\n  stage: .pre\n  script: [x]\n"
        res, _ = run(y)
        self.assertEqual(res.kind, "filtered_by_rules")

    def test_needs_on_excluded_job_is_config_error(self):
        y = ("stages: [a, b]\n"
             "a:\n  stage: a\n  script: [x]\n  rules:\n    - if: '$CI_COMMIT_TAG'\n"
             "b:\n  stage: b\n  script: [x]\n  needs: [a]\n")
        res, _ = run(y, ref="main")
        self.assertEqual(res.status, "failed")
        self.assertIn("'b' job needs 'a' job, but 'a' is not in any previous stage", res.message)

    def test_optional_need_is_fine(self):
        y = ("stages: [a, b]\n"
             "a:\n  stage: a\n  script: [x]\n  rules:\n    - if: '$CI_COMMIT_TAG'\n"
             "b:\n  stage: b\n  script: [x]\n  needs:\n    - job: a\n      optional: true\n")
        res, _ = run(y, ref="main")
        self.assertEqual(res.status, "created")

    def test_rule_needs_replaces_job_needs(self):
        y = ("stages: [a, b]\n"
             "a:\n  stage: a\n  script: [x]\n"
             "b:\n  stage: b\n  script: [x]\n  rules:\n    - if: '$CI_COMMIT_BRANCH'\n      needs: [a]\n")
        res, _ = run(y)
        b = [o for o in res.jobs if o.name == "b"][0]
        self.assertEqual(b.needs, ["a"])
        self.assertEqual(b.scheduling_type, "dag")

    def test_changes_unknown_is_true_known_is_matched(self):
        y = "job:\n  script: [x]\n  rules:\n    - changes: ['src/**/*']\n"
        res, _ = run(y)
        self.assertEqual(res.status, "created")
        res, _ = run(y, changed=["docs/a.md"])
        self.assertEqual(res.kind, "filtered_by_rules")
        res, _ = run(y, changed=["src/a/b.go"])
        self.assertEqual(res.status, "created")

    def test_exists(self):
        y = "job:\n  script: [x]\n  rules:\n    - exists: [Dockerfile]\n"
        res, _ = run(y, files={"Dockerfile": "FROM scratch"})
        self.assertEqual(res.status, "created")
        res, _ = run(y, files={"README": "x"})
        self.assertEqual(res.status, "not_created")

    def test_mr_event_with_only_branches_job_excluded(self):
        y = "job:\n  script: [x]\n"
        res, _ = run(y, source="merge_request_event", ref="feat", mr={"iid": 1, "source_branch": "feat", "target_branch": "main"})
        self.assertEqual(res.kind, "filtered_by_rules")

    def test_extends_and_hidden_non_hash_keys(self):
        y = (".anchor:\n  - a\n  - b\n.base:\n  script: [x]\n  when: manual\njob:\n  extends: .base\n  stage: test\n")
        res, sp = run(y)
        self.assertEqual(res.status, "created")
        self.assertEqual(res.jobs[0].when, "manual")

    def test_parallel_matrix(self):
        y = "job:\n  script: [x]\n  parallel:\n    matrix:\n      - A: [1, 2]\n        B: [x]\n"
        res, _ = run(y)
        self.assertEqual(len(res.jobs), 2)

    def test_parallel_int(self):
        res, _ = run("job:\n  script: [x]\n  parallel: 3\n")
        self.assertEqual(len(res.jobs), 3)

    def test_include_local_and_rules(self):
        y = "include:\n  - local: a.yml\n  - local: b.yml\n    rules:\n      - if: '$CI_COMMIT_TAG'\n"
        files = {"a.yml": "ja:\n  script: [x]\n", "b.yml": "jb:\n  script: [x]\n"}
        res, _ = run(y, files=files, ref="main")
        self.assertEqual(names(res), ["ja"])
        res, _ = run(y, files=files, ref="v1", tag=True)
        self.assertEqual(sorted(names(res)), ["ja", "jb"])

    def test_missing_include_is_config_error(self):
        res, _ = run("include: {local: nope.yml}\njob:\n  script: [x]\n")
        self.assertEqual(res.status, "failed")

    def test_unknown_stage_is_config_error(self):
        res, _ = run("job:\n  stage: nope\n  script: [x]\n")
        self.assertEqual(res.status, "failed")

    def test_workflow_name(self):
        y = "workflow:\n  name: 'run $CI_COMMIT_BRANCH'\njob:\n  script: [x]\n"
        res, _ = run(y, ref="main")
        self.assertEqual(res.workflow_name, "run main")


if __name__ == "__main__":
    unittest.main()
