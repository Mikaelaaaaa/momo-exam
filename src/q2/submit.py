def apply_submission(proposal, submission, tools, users, thread_id):
    """Recheck every submitted line and write the enabled ones that pass. Returns a SubmitResult with status "submitted".

    `proposal` is the stored Proposal, `submission` the untrusted Submission. A line whose index is not on the card,
    whose issue_id differs from the card's, whose status or assignee is invalid, or that the caller may no longer
    update is "blocked" with a reason. A version change is "blocked" with reason 工單已被修改. A store error is
    "failed" with error_type. Each write uses the idempotency key f"{thread_id}:{index}", so a retry after a crash
    does not write a line twice. The written values are exactly the submitted ones. Never calls the model.
    """
    raise NotImplementedError
