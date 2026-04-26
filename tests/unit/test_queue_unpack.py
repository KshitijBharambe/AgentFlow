from __future__ import annotations

import json
import uuid

from app.workers.queue import TaskQueue


def test_queue_unpacks_redis_response() -> None:
    tid = uuid.uuid4()
    body = {"task_id": str(tid), "user_id": "u1", "attempts": 2, "payload": {"k": 1}}
    raw = json.dumps(body)
    resp = [("queue:tasks", [("1700000000000-0", {"payload": raw})])]
    out = TaskQueue._unpack(resp)
    assert len(out) == 1
    assert out[0].task_id == tid
    assert out[0].user_id == "u1"
    assert out[0].attempts == 2
    assert out[0].payload == {"k": 1}
