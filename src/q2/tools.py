class PermissionDenied(Exception):
    """The caller is neither assignee nor reporter of the issue."""


class IssueTools:
    """Issue operations on behalf of one caller. `sub` comes from the verified JWT; roles and dept never widen it."""

    def __init__(self, store, sub):
        self.store = store
        self.sub = sub

    def can_update(self, issue):
        """True when the issue is one of store.in_scope(sub)."""
        return any(i["issue_id"] == issue["issue_id"] for i in self.store.in_scope(self.sub))

    def search_my_issues(self, query=""):
        """Issues where sub is assignee or reporter, whose title contains `query` (all of them for "")."""
        return [i for i in self.store.in_scope(self.sub) if query in i["title"]]

    def create_issue(self, fields, idem_key):
        """Create from `fields` ({title, assignee, status}); reporter is always sub, a `reporter` key in fields is ignored."""
        return self.store.create(fields["title"], fields["assignee"], self.sub, fields["status"], idem_key)

    def update_issue(self, issue_id, changes, expected_version, idem_key):
        """Write `changes` when sub may update the issue. Raises PermissionDenied, IssueNotFound or VersionConflict.
        A retry of a stored write returns it before the permission check: the write itself may have moved sub out of
        scope (e.g. reassigned away), and the crash happened after the row landed."""
        done = self.store.replayed_update(issue_id, changes, idem_key)
        if done is not None:
            return done
        self._updatable(issue_id)
        return self.store.update(issue_id, changes, expected_version, idem_key)

    def update_current_issue(self, issue_id, changes, idem_key):
        """Like update_issue, but expects the version the issue has now: for an issue the user picked on the card
        instead of the one the card was made for."""
        done = self.store.replayed_update(issue_id, changes, idem_key)
        if done is not None:
            return done
        issue = self._updatable(issue_id)
        return self.store.update(issue_id, changes, issue["version"], idem_key)

    def _updatable(self, issue_id):
        issue = self.store.get(issue_id)
        if not self.can_update(issue):
            raise PermissionDenied(f"{self.sub} 不是 {issue_id} 的 assignee 或 reporter")
        return issue
