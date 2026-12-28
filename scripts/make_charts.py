"""Render the README charts from Gold.

    python -m silver && python -m gold && python -m scripts.make_charts

Reads `data/gold/model_lifecycle.parquet` and the daily top-5000 rows of
`data/silver/hf_observations.parquet`, writes a light and a dark PNG per chart to
`docs/img/`, and `docs/img/charts.json` with every plotted number and the Gold
cutoff it came from - so a figure quoted in the README can be traced to a build
rather than to memory.

GGUF repositories are drawn apart from the rest: they enter the top-5000 about
ten times as often, and Hugging Face download counts moved differently for the
two groups in late 2026.

The arithmetic lives in plain functions with no plotting import, so it is tested
without matplotlib (`tests/test_charts.py`).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent.parent
GOLD = ROOT / "data" / "gold"
SILVER = ROOT / "data" / "silver"
OUT = ROOT / "docs" / "img"

CURVE_HORIZON = 60
WEEK_HORIZON = 14

# Reference palette, categorical slots 1 and 2, stepped per surface.
THEMES = {
    "light": {"surface": "#ffffff", "ink": "#0b0b0b", "muted": "#52514e",
              "grid": "#e4e3df", "gguf": "#2a78d6", "other": "#eb6834"},
    "dark": {"surface": "#0d1117", "ink": "#f0efec", "muted": "#c3c2b7",
             "grid": "#30363d", "gguf": "#3987e5", "other": "#e76624"},
}
GROUP_LABELS = {"gguf": "GGUF repos", "other": "all other repos"}


def is_gguf(repo_id: str) -> bool:
    """GGUF by repository name, the only format marker Gold carries."""
    return "gguf" in repo_id.lower()


def by_group(lifecycle: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {"gguf": [], "other": []}
    for repo in lifecycle:
        groups["gguf" if is_gguf(repo["hf_repo_id"]) else "other"].append(repo)
    return groups


def entry_curve(lifecycle: list[dict], horizon: int) -> dict:
    """Cumulative share of one fixed cohort in the top-5000 by day N, N = 0..horizon.

    One cohort for the whole curve: only primary-cohort repositories already
    observed for `horizon` days. Mixing cohorts per day would let a later,
    smaller denominator bend the curve and read as a change over time.
    """
    cohort = [r for r in lifecycle if r["primary_cohort"] and r[f"eligible_{horizon}d"]]
    days = [r["days_to_top5000"] for r in cohort if r["days_to_top5000"] is not None]
    share = [
        sum(1 for d in days if d <= n) / len(cohort) if cohort else 0.0
        for n in range(horizon + 1)
    ]
    first_seen = sorted(r["first_seen_date"] for r in cohort)
    return {
        "horizon_days": horizon,
        "cohort_size": len(cohort),
        "first_seen_from": first_seen[0] if first_seen else None,
        "first_seen_until": first_seen[-1] if first_seen else None,
        "share_by_day": share,
    }


def weekly_rates(lifecycle: list[dict], horizon: int) -> list[dict]:
    """Top-entry rate per first-seen week, for weeks whose whole cohort is eligible.

    A week still partly inside its follow-up window would show the rate of its
    earliest days only, so it is left out rather than drawn short. Completeness is
    judged on the whole week, so both groups always cover the same weeks.
    """
    weeks: dict[str, list[dict]] = {}
    for repo in lifecycle:
        if repo["primary_cohort"]:
            weeks.setdefault(repo["first_seen_week"], []).append(repo)

    rates = []
    for week, repos in sorted(weeks.items()):
        if not all(repo[f"eligible_{horizon}d"] for repo in repos):
            continue
        row = {"week": week}
        for group, members in {"all": repos, **by_group(repos)}.items():
            entered = sum(1 for repo in members if repo[f"top_entry_by_{horizon}d"])
            row[group] = {
                "eligible": len(members),
                "entered": entered,
                "rate": entered / len(members) if members else 0.0,
            }
        rates.append(row)
    return rates


def pooled_rate(weeks: list[dict], group: str) -> float:
    return sum(w[group]["entered"] for w in weeks) / sum(w[group]["eligible"] for w in weeks)


def top5000_on(top_rows: list[dict], date: str) -> dict:
    """What it took to be in the top-5000 on one day, and how downloads split."""
    rows = [r for r in top_rows if r["snapshot_date"] == date]
    gguf = [r["downloads_30d"] for r in rows if is_gguf(r["hf_repo_id"])]
    total = sum(r["downloads_30d"] for r in rows)
    return {
        "date": date,
        "repos": len(rows),
        "entry_bar_downloads_30d": min(r["downloads_30d"] for r in rows),
        "gguf_repos": len(gguf),
        "gguf_downloads_30d": sum(gguf),
        "other_downloads_30d": total - sum(gguf),
    }


def _style(ax, theme: dict) -> None:
    ax.set_facecolor(theme["surface"])
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(theme["grid"])
    ax.tick_params(colors=theme["muted"], length=0, labelsize=10)
    ax.grid(axis="y", color=theme["grid"], linewidth=0.8)
    ax.set_axisbelow(True)


def _heading(fig, ax, theme: dict, title: str, subtitle: str) -> None:
    fig.suptitle(title, x=0.02, ha="left", color=theme["ink"], fontsize=12, fontweight="bold")
    ax.set_title(subtitle, loc="left", color=theme["muted"], fontsize=9)


def render_curve(curves: dict[str, dict], theme: dict, path: Path) -> None:
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter

    horizon = curves["gguf"]["horizon_days"]
    fig, ax = plt.subplots(figsize=(8, 4.2), dpi=150, facecolor=theme["surface"])
    _style(ax, theme)
    for group, label in GROUP_LABELS.items():
        share = [s * 100 for s in curves[group]["share_by_day"]]
        ax.step(range(len(share)), share, where="post", color=theme[group], linewidth=2)
        for day in (14, horizon):
            ax.plot(day, share[day], "o", markersize=7, color=theme[group],
                    markeredgecolor=theme["surface"], markeredgewidth=2, zorder=3)
        ax.annotate(f"day 14: {share[14]:.1f}%", (14, share[14]), xytext=(-8, 10),
                    textcoords="offset points", ha="right", color=theme["ink"], fontsize=10)
        ax.annotate(f"{label}, day {horizon}: {share[horizon]:.1f}%", (horizon, share[horizon]),
                    xytext=(0, 10), textcoords="offset points", ha="right",
                    color=theme["ink"], fontsize=10)
    ax.set_xlim(0, horizon + 1)
    ax.set_ylim(0, max(curves["gguf"]["share_by_day"]) * 125)
    ax.yaxis.set_major_formatter(PercentFormatter(decimals=0))
    ax.set_xlabel("days since the collector first saw the repository", color=theme["muted"])
    ratio = curves["gguf"]["share_by_day"][-1] / curves["other"]["share_by_day"][-1]
    _heading(
        fig, ax, theme,
        f"New GGUF repos reach the HF top-5000 {ratio:.0f} times as often as the rest",
        f"Share in the top-5000 by day N. One cohort: {curves['gguf']['cohort_size']:,} GGUF and "
        f"{curves['other']['cohort_size']:,} other text-generation repos\n"
        f"first seen {curves['other']['first_seen_from']}..{curves['other']['first_seen_until']} "
        "at 0-4 days old",
    )
    fig.tight_layout()
    fig.savefig(path, facecolor=theme["surface"])
    plt.close(fig)


def render_weeks(weeks: list[dict], theme: dict, path: Path) -> None:
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter

    labels = [w["week"].split("-")[1] for w in weeks]
    gguf_rates = [w["gguf"]["rate"] for w in weeks]
    fig, ax = plt.subplots(figsize=(8, 3.9), dpi=150, facecolor=theme["surface"])
    _style(ax, theme)
    for group, label in GROUP_LABELS.items():
        rates = [w[group]["rate"] * 100 for w in weeks]
        ax.plot(labels, rates, color=theme[group], linewidth=2, marker="o", markersize=7,
                markeredgecolor=theme["surface"], markeredgewidth=2, label=label)
        peak = rates.index(max(rates))
        ax.annotate(f"{rates[peak]:.1f}%", (peak, rates[peak]), xytext=(0, 8),
                    textcoords="offset points", ha="center", color=theme["ink"], fontsize=9)
    ax.legend(loc="upper left", frameon=False, labelcolor=theme["ink"], fontsize=9)
    ax.yaxis.set_major_formatter(PercentFormatter(decimals=0))
    ax.set_ylim(0, max(gguf_rates) * 130)
    ax.set_xlabel("ISO week the repository was first seen (2026)", color=theme["muted"])
    _heading(
        fig, ax, theme,
        f"GGUF entry swings from {min(gguf_rates):.0%} to {max(gguf_rates):.0%} by week; "
        f"the rest never pass {max(w['other']['rate'] for w in weeks):.1%}",
        f"Top-5000 entry within {WEEK_HORIZON} days, weekly cohorts with a complete follow-up; "
        f"{sum(w['all']['eligible'] for w in weeks):,} repos in all",
    )
    fig.tight_layout()
    fig.savefig(path, facecolor=theme["surface"])
    plt.close(fig)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="scripts.make_charts", description=__doc__.splitlines()[0]
    )
    parser.add_argument("--gold", type=Path, default=GOLD)
    parser.add_argument("--silver", type=Path, default=SILVER)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)

    lifecycle = pq.read_table(args.gold / "model_lifecycle.parquet").to_pylist()
    top_rows = pq.read_table(
        args.silver / "hf_observations.parquet",
        columns=["snapshot_date", "hf_repo_id", "downloads_30d"],
        filters=[("source_leg", "==", "hf_top_models")],
    ).to_pylist()
    summary = json.loads((args.gold / "summary.json").read_text(encoding="utf-8"))

    curves = {"all": entry_curve(lifecycle, CURVE_HORIZON)}
    for group, repos in by_group(lifecycle).items():
        curves[group] = entry_curve(repos, CURVE_HORIZON)
    weeks = weekly_rates(lifecycle, WEEK_HORIZON)
    pooled = {group: pooled_rate(weeks, group) for group in ("all", "gguf", "other")}

    cutoff = summary["latest_snapshot_date"]
    month_before = str(dt.date.fromisoformat(cutoff) - dt.timedelta(days=30))
    first_top_day = min(r["snapshot_date"] for r in top_rows)
    top5000 = [top5000_on(top_rows, date) for date in (first_top_day, month_before, cutoff)]

    args.out.mkdir(parents=True, exist_ok=True)
    for mode, theme in THEMES.items():
        suffix = "" if mode == "light" else "-dark"
        render_curve(curves, theme, args.out / f"top5000_entry_curve{suffix}.png")
        render_weeks(weeks, theme, args.out / f"top5000_entry_by_week{suffix}.png")

    record = {
        "gold_latest_snapshot_date": cutoff,
        "gold_first_snapshot_date": summary["first_snapshot_date"],
        "top5000": top5000,
        "curves": {
            group: {**curve, "share_by_day": [round(s, 5) for s in curve["share_by_day"]]}
            for group, curve in curves.items()
        },
        "weekly": weeks,
        "weekly_pooled_rate": pooled,
    }
    (args.out / "charts.json").write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
    print(f"charts from Gold through {cutoff} -> {args.out}")
    for group, curve in curves.items():
        print(f"  {group}: {curve['cohort_size']} repos, day 14 {curve['share_by_day'][14]:.2%}, "
              f"day {CURVE_HORIZON} {curve['share_by_day'][-1]:.2%}; "
              f"weekly {WEEK_HORIZON}d pooled {pooled[group]:.2%} over {len(weeks)} weeks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
