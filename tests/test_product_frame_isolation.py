"""collect_attempts must not keep a process-global scan cache."""
from datetime import date

import dashboard.product_paths as paths
from dashboard.product_paths import collect_attempts
from dashboard.product_scope import Frame, FrameRow, ReadScope, StoreHealth


def _scope() -> ReadScope:
    return ReadScope(
        role="city",
        cities=("spb",),
        season=None,
        event_code="nlc",
        period_start=date(2026, 3, 1),
        period_end=date(2026, 3, 10),
        as_of=date(2026, 3, 10),
    )


def _frame(person: int, flow: str) -> Frame:
    row = FrameRow(
        seq=person,
        person=person,
        visit=1,
        channel="telegram",
        entry_type="button",
        screen=None,
        goal="registration",
        outcome="started",
        on=date(2026, 3, 2),
        ui_version="v1",
        chat=False,
        opened=True,
        useful=True,
        outside=None,
        step="start",
        button="start",
        occurred_at="2026-03-02T10:00:00+03:00",
        flow_id=flow,
        method_version="1",
    )
    health = StoreHealth(
        kind="ok", gaps=(), loss_rows=0, purged_before=None, schema_version=1,
    )
    return Frame((row,), health, date(2026, 3, 1), date(2026, 3, 10))


def test_second_frame_cannot_reuse_attempts_when_ids_collide(monkeypatch):
    monkeypatch.setattr(paths, "id", lambda _obj: 1, raising=False)
    scope = _scope()
    first = collect_attempts(_frame(11, "flow-a"), scope, "registration")
    second = collect_attempts(_frame(22, "flow-b"), scope, "registration")
    assert [item.person for item in first.tries] == [11]
    assert [item.person for item in second.tries] == [22]
    assert first.tries[0].rows[0].flow_id == "flow-a"
    assert second.tries[0].rows[0].flow_id == "flow-b"
    assert not hasattr(paths, "_ATTEMPT_CACHE")
    assert all(row.person == 22 for item in second.tries for row in item.rows)
    assert second.residue == ()
