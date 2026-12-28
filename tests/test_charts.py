"""The README charts must count the cohort they say they count."""
from __future__ import annotations

from scripts.make_charts import entry_curve, weekly_rates


def _repo(first_seen, days_to_top, eligible_60=True, primary=True):
    return {
        "primary_cohort": primary,
        "eligible_60d": eligible_60,
        "first_seen_date": first_seen,
        "days_to_top5000": days_to_top,
    }


def test_the_curve_uses_one_fixed_cohort():
    """A repo without 60 days of follow-up must not enter the denominator at any day,
    or later and smaller cohorts bend the curve."""
    rows = [
        _repo("2026-09-01", 2),
        _repo("2026-09-02", 20),
        _repo("2026-09-03", None),
        _repo("2026-09-04", None),
        _repo("2026-11-01", 1, eligible_60=False),  # too young: excluded everywhere
        _repo("2026-09-05", 0, primary=False),  # not in the primary cohort
    ]
    curve = entry_curve(rows, 60)

    assert curve["cohort_size"] == 4
    assert (curve["first_seen_from"], curve["first_seen_until"]) == ("2026-09-01", "2026-09-04")
    assert curve["share_by_day"][1] == 0
    assert curve["share_by_day"][2] == 0.25
    assert curve["share_by_day"][60] == 0.5
    assert curve["share_by_day"] == sorted(curve["share_by_day"]), "cumulative, never falls"


def _weekly_repo(repo_id, week, entered, eligible=True):
    return {"hf_repo_id": repo_id, "primary_cohort": True, "first_seen_week": week,
            "eligible_14d": eligible, "top_entry_by_14d": entered}


def test_weekly_rates_split_gguf_and_drop_a_week_still_inside_its_follow_up():
    rows = [
        _weekly_repo("a/model-GGUF", "2026-W36", True),
        _weekly_repo("b/model-gguf", "2026-W36", False),
        _weekly_repo("c/model", "2026-W36", False),
        _weekly_repo("d/model", "2026-W35", True),
        # GGUF side complete, the rest not: the whole week must go.
        _weekly_repo("e/model-GGUF", "2026-W44", True),
        _weekly_repo("f/model", "2026-W44", None, eligible=False),
    ]
    weeks = weekly_rates(rows, 14)

    assert [w["week"] for w in weeks] == ["2026-W35", "2026-W36"]
    assert weeks[1]["gguf"] == {"eligible": 2, "entered": 1, "rate": 0.5}
    assert weeks[1]["other"] == {"eligible": 1, "entered": 0, "rate": 0.0}
    assert weeks[1]["all"]["eligible"] == 3
