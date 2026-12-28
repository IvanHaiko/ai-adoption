"""Journal of days on which a popularity metric itself broke.

    python -m silver && python -m analytics.breaks

A popularity metric is trusted as long as repositories move independently. This
mart lists the days on which a whole group moved together, so that a trend can be
checked against the days on which the yardstick changed. It reports that a metric
broke, never why: causes come only from the reviewed notes in
`data/metric_break_notes.json`.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from collector.paths import repo_root

LOGIC_VERSION = "1"

# A new repository swings by itself in its first month, so it says nothing about the metric.
MIN_REPO_AGE_DAYS = 30
# A repository moved if its 30-day count changed by 10% in one day, and by at least 20.
MIN_RELATIVE_MOVE = 0.10
MIN_ABSOLUTE_MOVE = 20
# A group broke if the share of moved repositories is this far above its usual level.
MIN_EXCESS_SHARE = 0.10
MIN_GROUP_REPOS = 30
BASELINE_DAYS = 14
MIN_BASELINE_DAYS = 7
# When one author owns at least this share of the moved repositories, the day says
# something about that author's downloads rather than about the metric.
SINGLE_AUTHOR_SHARE = 0.50
# A single value (entry bar, catalogue size) broke if it changed this much in one day.
MIN_LEVEL_CHANGE = {"top5000_entry_bar": 0.10, "provider_catalogue_repos": 0.50}
# A burst leaves the rolling 30-day count about 30 days later and shows up as a fall.
ROLLING_WINDOW_DAYS = 30
ECHO_TOLERANCE_DAYS = 1

SIZE_CLASSES = ((1_000, "<1k"), (10_000, "1k-10k"), (100_000, "10k-100k"))

COLUMNS = pa.schema([
    ("break_date", pa.string()),
    ("metric", pa.string()),
    ("group", pa.string()),
    ("direction", pa.string()),
    ("detection", pa.string()),
    ("scope", pa.string()),
    ("repos", pa.int64()),
    ("moved_repos", pa.int64()),
    ("moved_share", pa.float64()),
    ("baseline_share", pa.float64()),
    ("top_author", pa.string()),
    ("top_author_share", pa.float64()),
    ("value_before", pa.float64()),
    ("value_after", pa.float64()),
    ("echo_of_date", pa.string()),
    ("cause_status", pa.string()),
    ("cause", pa.string()),
    ("evidence_url", pa.string()),
])


def _next_day(day: str, days: int = 1) -> str:
    return (dt.date.fromisoformat(day) + dt.timedelta(days=days)).isoformat()


def _group(repo_id: str, downloads: int) -> str:
    file_format = "gguf" if "gguf" in repo_id.lower() else "other"
    size = next((label for limit, label in SIZE_CLASSES if downloads < limit), "100k+")
    return f"{file_format} {size}"


def _row(**values) -> dict:
    return {name: values.get(name) for name in COLUMNS.names}


def download_breaks(observations: list[dict]) -> list[dict]:
    """Days on which an unusual share of one format and size class moved together.

    Each repository is compared with itself on the previous calendar day, and each
    group with its own recent days, so neither a change in the collected sample nor
    a group that is always noisy counts as a break.
    """
    by_day: dict[str, dict[str, dict]] = defaultdict(dict)
    for row in observations:
        by_day[row["snapshot_date"]][row["hf_repo_id"]] = row

    history: dict[tuple[str, str], list[float]] = defaultdict(list)
    breaks = []
    for day in sorted(by_day):
        previous = by_day.get(_next_day(day, -1))
        if previous is None:
            continue
        newest_allowed = _next_day(day, -MIN_REPO_AGE_DAYS)
        repos: Counter[str] = Counter()
        moved: dict[tuple[str, str], list[str]] = defaultdict(list)
        for repo_id, row in by_day[day].items():
            created_at = row["created_at"]
            if repo_id not in previous or not created_at or created_at[:10] > newest_allowed:
                continue
            before = previous[repo_id]["downloads_30d"]
            after = row["downloads_30d"]
            if before is None or after is None:
                continue
            group = _group(repo_id, before)
            repos[group] += 1
            if abs(after - before) >= max(MIN_ABSOLUTE_MOVE, MIN_RELATIVE_MOVE * before):
                moved[group, "up" if after > before else "down"].append(repo_id)

        for group, size in sorted(repos.items()):
            if size < MIN_GROUP_REPOS:
                continue
            for direction in ("up", "down"):
                movers = moved[group, direction]
                share = len(movers) / size
                recent = history[group, direction][-BASELINE_DAYS:]
                history[group, direction].append(share)
                if len(recent) < MIN_BASELINE_DAYS:
                    continue
                baseline = statistics.median(recent)
                if share - baseline < MIN_EXCESS_SHARE:
                    continue
                authors = Counter(repo_id.split("/")[0] for repo_id in movers)
                top_author, top_author_repos = min(
                    authors.items(), key=lambda item: (-item[1], item[0])
                )
                top_author_share = top_author_repos / len(movers)
                breaks.append(_row(
                    break_date=day, metric="downloads_30d", group=group, direction=direction,
                    detection="detected",
                    scope=("single_author" if top_author_share >= SINGLE_AUTHOR_SHARE
                           else "group_wide"),
                    repos=size, moved_repos=len(movers),
                    moved_share=share, baseline_share=baseline,
                    top_author=top_author, top_author_share=top_author_share,
                ))
    return breaks


def level_breaks(metric: str, values: dict[str, float]) -> list[dict]:
    """Days on which a single daily value changed too much since the day before.

    An empty source is reported once, on its first empty day. The day it returns is
    compared with the last value before the outage, so a source that comes back
    smaller is a fall and not a recovery from zero.
    """
    breaks = []
    last_value = None
    is_empty = False
    for day, value in sorted(values.items()):
        if last_value is None:
            last_value = value or None
            continue
        if value == 0 and is_empty:
            continue
        if abs(value - last_value) / last_value >= MIN_LEVEL_CHANGE[metric]:
            breaks.append(_row(
                break_date=day, metric=metric, group="all",
                direction="up" if value > last_value else "down", detection="detected",
                scope="group_wide", value_before=last_value, value_after=value,
            ))
        is_empty = value == 0
        if value:
            last_value = value
    return breaks


def mark_echoes(breaks: list[dict]) -> None:
    """Point a fall at the rise whose downloads left the rolling window that day."""
    rises = {(b["group"], b["break_date"]) for b in breaks
             if b["metric"] == "downloads_30d" and b["direction"] == "up"}
    for row in breaks:
        if row["metric"] != "downloads_30d" or row["direction"] != "down":
            continue
        for shift in range(-ECHO_TOLERANCE_DAYS, ECHO_TOLERANCE_DAYS + 1):
            source_day = _next_day(row["break_date"], shift - ROLLING_WINDOW_DAYS)
            if (row["group"], source_day) in rises:
                row["echo_of_date"] = source_day
                break


def apply_notes(breaks: list[dict], notes: list[dict]) -> list[dict]:
    """Attach reviewed causes. A note that matches no detected day gets its own row.

    A gradual change, such as a library release, never trips the detector. It still
    belongs in the journal, marked `documented` so it is not mistaken for a measured break.
    """
    rows = [{**row, "cause_status": "unexplained"} for row in breaks]
    for note in notes:
        matched = [
            row for row in rows
            if row["metric"] == note["metric"]
            and note["date_from"] <= row["break_date"] <= note["date_to"]
            and row["group"].startswith(note.get("group", ""))
        ]
        if not matched:
            matched = [_row(break_date=note["date_from"], metric=note["metric"],
                            group=note.get("group", "all"), direction=note["direction"],
                            detection="documented", scope="group_wide")]
            rows.extend(matched)
        for row in matched:
            row["cause_status"] = note["cause_status"]
            row["cause"] = note["cause"]
            row["evidence_url"] = note.get("evidence_url")
    return sorted(rows, key=lambda r: (r["break_date"], r["metric"], r["group"], r["direction"]))


def build(root: Path) -> list[dict]:
    silver = root / "data/silver"
    breaks = download_breaks(pq.read_table(
        silver / "hf_repositories.parquet",
        columns=["snapshot_date", "hf_repo_id", "created_at", "downloads_30d"],
    ).to_pylist())

    entry_bar: dict[str, int] = {}
    for row in pq.read_table(
        silver / "hf_observations.parquet", columns=["snapshot_date", "downloads_30d"],
        filters=[("source_leg", "==", "hf_top_models")],
    ).to_pylist():
        day, downloads = row["snapshot_date"], row["downloads_30d"]
        entry_bar[day] = min(downloads, entry_bar.get(day, downloads))
    breaks += level_breaks("top5000_entry_bar", entry_bar)

    # A listed repository without a declared provider is not servable, so it is not counted.
    catalogue: Counter[str] = Counter()
    for row in pq.read_table(
        silver / "hf_provider_model_observations.parquet",
        columns=["snapshot_date", "provider_count"],
    ).to_pylist():
        catalogue[row["snapshot_date"]] += row["provider_count"] > 0
    breaks += level_breaks("provider_catalogue_repos", catalogue)

    mark_echoes(breaks)
    notes = json.loads((root / "data/metric_break_notes.json").read_text(encoding="utf-8"))
    rows = apply_notes(breaks, notes)

    output = root / "data/analytics"
    output.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(rows, schema=COLUMNS)
    pq.write_table(
        table.replace_schema_metadata({"logic_version": LOGIC_VERSION}),
        output / "metric_breaks.parquet", compression="zstd",
    )
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="analytics.breaks", description=__doc__.splitlines()[0]
    )
    parser.add_argument("--root", type=Path, default=repo_root())
    args = parser.parse_args()
    for row in build(args.root):
        size = (f"{row['moved_share']:.0%} of {row['repos']} moved, usually "
                f"{row['baseline_share']:.0%}; {row['top_author']} {row['top_author_share']:.0%}"
                if row["moved_share"] is not None else
                f"{row['value_before']:,.0f} -> {row['value_after']:,.0f}"
                if row["value_after"] is not None else "no measured value")
        echo = f"; echo of {row['echo_of_date']}" if row["echo_of_date"] else ""
        print(f"{row['break_date']}  {row['metric']:<24} {row['group']:<14} {row['direction']:<4} "
              f"{row['scope']:<13} {row['cause_status']:<11} {size}{echo}")


if __name__ == "__main__":
    main()
