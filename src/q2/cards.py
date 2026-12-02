"""Versioned card templates. The model only supplies domain data; the card's structure comes from here."""


class TemplateNotFound(Exception):
    pass


class MeetingProposalV1:
    name = "meeting-proposal"
    version = 1

    def to_card(self, thread_id, proposal):
        """Editable card: one entry per CardItem (editable title, assignee, status limited to the four Status values,
        an enabled toggle, the source sentence as plain text), the blocked list, and two actions: submit, cancel."""
        raise NotImplementedError

    def to_readonly(self, thread_id, proposal, result):
        """The same card with no actions, showing each line's outcome; result.status "cancelled" shows 已取消."""
        raise NotImplementedError

    def process_action(self, payload):
        """Turn the browser's action payload into ("submit", Submission) or ("cancel", None); reject anything else."""
        raise NotImplementedError


class IssueUpdateV1(MeetingProposalV1):
    """Flow B: one issue, showing its values before and after."""

    name = "issue-update"
    version = 1


TEMPLATES = {(t.name, t.version): t for t in (MeetingProposalV1(), IssueUpdateV1())}


def get_template(name, version):
    """Raise TemplateNotFound naming both name and version; never fall back to another version."""
    raise NotImplementedError


def render(thread_id, card_state):
    """card_state is TaskManager.card(): meeting-proposal v1 for kind "meeting", issue-update v1 for "request";
    to_card while status is "open", to_readonly afterwards."""
    raise NotImplementedError
