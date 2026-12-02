class PermissionDenied(Exception):
    """The caller is neither assignee nor reporter of the issue."""


class IssueTools:
    """Issue operations on behalf of one caller. `sub` comes from the verified JWT; roles and dept never widen it."""

    def __init__(self, store, sub):
        self.store = store
        self.sub = sub

    def can_update(self, issue):
        """True when sub is the issue's assignee or reporter."""
        raise NotImplementedError

    def search_my_issues(self, query=""):
        """Issues where sub is assignee or reporter, whose title contains `query` (all of them for "")."""
        raise NotImplementedError

    def create_issue(self, fields, idem_key):
        """Create from `fields` ({title, assignee, status}); reporter is always sub, a `reporter` key in fields is ignored."""
        raise NotImplementedError

    def update_issue(self, issue_id, changes, expected_version, idem_key):
        """Write `changes` when sub may update the issue. Raises PermissionDenied, IssueNotFound or VersionConflict."""
        raise NotImplementedError
