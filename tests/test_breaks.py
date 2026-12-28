"""The break journal must flag a moving yardstick, not ordinary repository noise."""
from __future__ import annotations

import datetime as dt

from analytics.breaks import apply_notes, download_breaks, level_breaks, mark_echoes

START = dt.date(2026, 1, 1)


def _series(jump_day, jumpers, created_at="2025-01-01", authors=40, days=12):
    """40 small GGUF repositories, flat at 100 downloads until some of them jump."""
    rows = []
    for offset in range(days):
        for i in range(40):
            jumped = i < jumpers and offset >= jump_day
            rows.append({
                "snapshot_date": (START + dt.timedelta(days=offset)).isoformat(),
                "hf_repo_id": f"author{i % authors}/model{i}-GGUF",
                "created_at": created_at,
                "downloads_30d": 300 if jumped else 100,
            })
    return rows


def test_a_synchronised_jump_is_one_break_on_its_own_day():
    breaks = download_breaks(_series(jump_day=10, jumpers=20))

    assert [(b["break_date"], b["group"], b["direction"]) for b in breaks] == [
        ("2026-01-11", "gguf <1k", "up")]
    assert (breaks[0]["moved_share"], breaks[0]["baseline_share"]) == (0.5, 0.0)
    assert breaks[0]["scope"] == "group_wide"


def test_young_repositories_and_single_authors_are_not_read_as_a_metric_break():
    assert download_breaks(_series(10, 20, created_at="2025-12-31")) == []
    assert download_breaks(_series(10, 20, authors=1))[0]["scope"] == "single_author"


def test_an_outage_is_one_break_and_the_return_is_compared_with_the_level_before_it():
    values = {"2026-01-01": 6390, "2026-01-02": 0, "2026-01-03": 0, "2026-01-04": 44,
              "2026-01-05": 45}
    breaks = level_breaks("provider_catalogue_repos", values)

    assert [(b["break_date"], b["direction"], b["value_before"], b["value_after"])
            for b in breaks] == [("2026-01-02", "down", 6390, 0), ("2026-01-04", "down", 6390, 44)]


def test_a_fall_thirty_days_after_a_rise_is_marked_as_its_echo():
    rise, = download_breaks(_series(10, 20))
    fall = {**rise, "break_date": "2026-02-10", "direction": "down"}
    unrelated = {**rise, "break_date": "2026-02-20", "direction": "down"}
    mark_echoes([rise, fall, unrelated])

    assert (rise["echo_of_date"], fall["echo_of_date"], unrelated["echo_of_date"]) == (
        None, "2026-01-11", None)


def test_a_note_without_a_measured_break_stays_visibly_documented():
    note = {"metric": "downloads_30d", "group": "other", "direction": "down",
            "date_from": "2026-01-05", "date_to": "2026-01-05",
            "cause_status": "reported", "cause": "library release"}
    rows = apply_notes(download_breaks(_series(10, 20)), [note])

    assert [(r["break_date"], r["detection"], r["cause_status"]) for r in rows] == [
        ("2026-01-05", "documented", "reported"), ("2026-01-11", "detected", "unexplained")]
