from openjarvis.jarvis_x.permissions import ActionRisk, review_action


def test_routine_action_needs_no_approval():
    review = review_action()
    assert review.risk is ActionRisk.ROUTINE
    assert review.requires_approval is False


def test_file_change_warns_without_blocking():
    review = review_action(changes_files=True)
    assert review.warning
    assert review.requires_approval is False


def test_deletion_requires_approval():
    review = review_action(deletes_data=True)
    assert review.risk is ActionRisk.DESTRUCTIVE
    assert review.requires_approval is True


def test_external_message_requires_approval():
    assert review_action(sends_external_message=True).requires_approval is True
