# Author: t2b +Ai+ Ai. 2026
import unittest

from .helpers import run


def yaml_vars(res, job="job"):
    o = next(o for o in res.jobs if o.name == job)
    return {i.key: i.value for i in o.variables}


class NullVariableTest(unittest.TestCase):
    """`KEY:` with no value parses as null; GitLab accepts it and the variable is an empty string."""

    def test_global_null_variable(self):
        res, _ = run("variables:\n  MYSQL_DATABASE:\njob:\n  script: [x]\n")
        self.assertEqual(res.status, "created")
        self.assertEqual(yaml_vars(res)["MYSQL_DATABASE"], "")

    def test_job_null_variable(self):
        res, _ = run("job:\n  script: [x]\n  variables:\n    EMPTY:\n    SET: a\n")
        self.assertEqual(res.status, "created")
        self.assertEqual(yaml_vars(res), {"EMPTY": "", "SET": "a"})

    def test_default_and_include_null_variable(self):
        files = {"a.yml": "variables:\n  FROM_INC:\nj2:\n  script: [x]\n"}
        res, _ = run("include: {local: a.yml}\njob:\n  script: [x]\n", files=files)
        self.assertEqual(res.status, "created")
        self.assertEqual(yaml_vars(res, "j2")["FROM_INC"], "")

    def test_reference_copies_null_variable(self):
        y = ".t:\n  variables:\n    EMPTY:\njob:\n  variables: !reference [.t, variables]\n  script: [x]\n"
        res, _ = run(y)
        self.assertEqual(res.status, "created")
        self.assertEqual(yaml_vars(res)["EMPTY"], "")

    def test_rules_variables_null_is_empty_string(self):
        y = "job:\n  script: [x]\n  rules:\n    - when: always\n      variables:\n        EMPTY:\n"
        res, _ = run(y)
        self.assertEqual(res.status, "created")
        self.assertEqual(yaml_vars(res)["EMPTY"], "")

    def test_workflow_rules_variables_null_is_empty_string(self):
        y = "workflow:\n  rules:\n    - when: always\n      variables:\n        EMPTY:\njob:\n  script: [x]\n"
        res, _ = run(y)
        self.assertEqual(res.status, "created")
        self.assertEqual(yaml_vars(res)["EMPTY"], "")

    def test_invalid_values_still_rejected(self):
        for bad in ("[a, b]", "{nested: {a: b}}", "true", "{value: a, bogus: b}"):
            res, _ = run("variables:\n  BAD: %s\njob:\n  script: [x]\n" % bad)
            self.assertEqual((res.status, res.kind), ("failed", "config_error"), bad)


if __name__ == "__main__":
    unittest.main()
