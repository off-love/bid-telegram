from datetime import datetime

from src.storage import pending_queue
from src.utils.time_utils import KST


def test_source_separated_paths_and_duplicate_enqueue(monkeypatch, tmp_path):
    g2b_path = tmp_path / "pending_g2b.json"
    lh_path = tmp_path / "pending_lh.json"
    monkeypatch.setitem(pending_queue.DEFAULT_QUEUE_PATHS, "g2b", g2b_path)
    monkeypatch.setitem(pending_queue.DEFAULT_QUEUE_PATHS, "lh", lh_path)

    dt = datetime(2026, 12, 7, 22, 30, tzinfo=KST)
    assert pending_queue.enqueue("g2b", "bid:B1", "나라장터 공고1", reason="야간", queued_at=dt) is True
    assert pending_queue.enqueue("g2b", "bid:B1", "나라장터 공고1", reason="야간", queued_at=dt) is False
    assert pending_queue.enqueue("lh", "pan:LR1", "LH 공고1", reason="야간", queued_at=dt) is True

    assert g2b_path.exists()
    assert lh_path.exists()
    assert len(pending_queue.pending_items("g2b")) == 1
    assert len(pending_queue.pending_items("lh")) == 1
    assert len(pending_queue.pending_items()) == 2


def test_deliver_pending_empty_does_not_create_file(tmp_path):
    missing_path = tmp_path / "pending_g2b.json"
    sent = []

    count, failed = pending_queue.deliver_pending(
        "g2b",
        lambda msg: sent.append(msg) or (True, False),
        path=missing_path,
        sleep_seconds=0,
    )

    assert count == 0
    assert failed is False
    assert sent == []
    assert not missing_path.exists()


def test_deliver_pending_success_partial_failure_and_header_failure(tmp_path):
    q_path = tmp_path / "pending_lh.json"
    dt = datetime(2026, 12, 7, 23, 0, tzinfo=KST)

    pending_queue.enqueue("lh", "pan:1", "메시지1", reason="업무시간 외", queued_at=dt, path=q_path)
    pending_queue.enqueue("lh", "pan:2", "메시지2", reason="업무시간 외", queued_at=dt, path=q_path)

    # 1. 헤더 전송 실패 시 전체 보존
    count, failed = pending_queue.deliver_pending(
        "lh",
        lambda msg: (False, True),
        path=q_path,
        sleep_seconds=0,
    )
    assert count == 0
    assert failed is True
    assert len(pending_queue.pending_items("lh", path=q_path)) == 2

    # 2. 부분 실패 (메시지1 성공, 메시지2 실패) -> 메시지2만 남음
    sent = []

    def partial_send(msg: str) -> tuple[bool, bool]:
        sent.append(msg)
        if "메시지2" in msg:
            return False, True
        return True, False

    count2, failed2 = pending_queue.deliver_pending(
        "lh",
        partial_send,
        path=q_path,
        sleep_seconds=0,
    )
    assert count2 == 1
    assert failed2 is True
    assert "방해금지 시간 접수 알림" in sent[0]
    assert "2건" in sent[0]
    remaining = pending_queue.pending_items("lh", path=q_path)
    assert len(remaining) == 1
    assert remaining[0]["key"] == "pan:2"

    # 3. 재시도 성공 -> 대기열 비움
    sent2 = []
    count3, failed3 = pending_queue.deliver_pending(
        "lh",
        lambda msg: sent2.append(msg) or (True, False),
        path=q_path,
        sleep_seconds=0,
    )
    assert count3 == 1
    assert failed3 is False
    assert pending_queue.pending_items("lh", path=q_path) == []
