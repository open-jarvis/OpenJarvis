from openjarvis.jarvis_x.task_queue import OfflineTaskQueue


def test_queue_persists_pending_tasks(tmp_path):
    path = tmp_path / "jarvis-x.sqlite3"
    queue = OfflineTaskQueue(path)
    task = queue.enqueue("web_research", {"topic": "solar energy"})
    pending = queue.list_pending()
    assert len(pending) == 1
    assert pending[0].task_id == task.task_id
    assert pending[0].payload["topic"] == "solar energy"


def test_mark_completed_removes_task_from_pending(tmp_path):
    queue = OfflineTaskQueue(tmp_path / "queue.sqlite3")
    task = queue.enqueue("sync_note", {"note_id": "abc"})
    assert queue.mark_completed(task.task_id) is True
    assert queue.list_pending() == []
    assert queue.mark_completed(task.task_id) is False


def test_rejects_invalid_task_type(tmp_path):
    queue = OfflineTaskQueue(tmp_path / "queue.sqlite3")
    try:
        queue.enqueue("", {})
    except ValueError:
        pass
    else:
        raise AssertionError("empty task type should be rejected")
