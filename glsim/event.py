# Author: t2b +Ai+ Ai. 2026
from dataclasses import dataclass, field
from typing import Optional

ZERO_SHA = "0" * 40
DEFAULT_SHA = "0123456789abcdef0123456789abcdef01234567"

SOURCES = ("push", "web", "trigger", "schedule", "api", "external", "pipeline", "chat", "webide",
           "merge_request_event", "external_pull_request_event", "parent_pipeline")


@dataclass
class Event:
    source: str = "push"
    ref: str = "main"
    tag: bool = False
    sha: str = DEFAULT_SHA
    before_sha: Optional[str] = None
    default_branch: str = "main"
    project_path: str = "group/project"
    protected: bool = False
    commit_message: str = "simulated commit"
    commit_title: Optional[str] = None
    commit_author: str = "Simulated User <user@example.com>"
    ci_skip_option: bool = False
    ignore_skip_ci: bool = False
    new_branch: bool = False
    deleted: bool = False
    changed: Optional[list] = None
    repo_files: Optional[list] = None
    mr: Optional[dict] = None
    variables: dict = field(default_factory=dict)
    schedule_variables: dict = field(default_factory=dict)
    project_variables: dict = field(default_factory=dict)
    protected_variables: dict = field(default_factory=dict)
    inputs: dict = field(default_factory=dict)
    server_host: str = "gitlab.com"
    kubernetes_active: bool = False
    user_login: str = "simuser"
    user_name: str = "Simulated User"
    user_email: str = "user@example.com"
    iid: int = 1
    parent: Optional["Event"] = None
    depth: int = 0
    forwarded_variables: dict = field(default_factory=dict)
    compare_to: dict = field(default_factory=dict)

    @property
    def merge_request(self):
        return self.source == "merge_request_event"

    @property
    def branch(self):
        return not self.tag and not self.merge_request

    @property
    def full_ref(self):
        if self.merge_request:
            return "refs/merge-requests/%s/head" % (self.mr or {}).get("iid", 1)
        return ("refs/tags/%s" if self.tag else "refs/heads/%s") % self.ref

    @property
    def effective_before_sha(self):
        if self.before_sha:
            return self.before_sha
        return ZERO_SHA

    @property
    def merged_result(self):
        return self.merge_request and (self.mr or {}).get("event_type") == "merged_result"

    def modified_paths(self):
        """Ci::Pipeline#modified_paths. None => 'cannot evaluate' => changes: clauses are TRUE."""
        if self.merge_request:
            return (self.mr or {}).get("changed", self.changed)
        if self.source == "push" and self.branch and not self.new_branch and not self.deleted:
            return self.changed
        if self.source == "external_pull_request_event":
            return self.changed
        return None

    @property
    def changes_applicable(self):
        """True when GitLab itself would compute a diff for this event (so a missing --changed is a user gap)."""
        return (self.merge_request or self.source == "external_pull_request_event"
                or (self.source == "push" and self.branch and not self.new_branch and not self.deleted))

    def describe(self):
        k = "merge_request(%s)" % (self.mr or {}).get("event_type", "detached") if self.merge_request else \
            ("tag" if self.tag else "branch")
        return "source=%s  ref=%s  kind=%s  protected=%s" % (self.source, self.full_ref, k, str(self.protected).lower())
