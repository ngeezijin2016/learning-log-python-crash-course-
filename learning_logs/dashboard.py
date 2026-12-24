from collections import defaultdict
import io
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from django.db.models import Sum
from django.utils import timezone

from .models import AISummaryRun, Entry, Topic


def _bucket_key(dt, period: str) -> str:
    local_dt = timezone.localtime(dt) if timezone.is_aware(dt) else dt
    period = (period or "weekly").strip().lower()
    if period == "monthly":
        return local_dt.strftime("%Y-%m")
    if period == "weekly":
        iso_year, iso_week, _ = local_dt.isocalendar()
        return f"{iso_year}-W{iso_week:02d}"
    raise ValueError("period must be 'weekly' or 'monthly'")


def _collect_ai_usage(user, period: str = "weekly") -> tuple[dict[str, int], int, int]:
    runs_qs = AISummaryRun.objects.filter(user=user).order_by("created_at")
    usage_by_bucket = defaultdict(int)
    total_runs = 0
    for run in runs_qs:
        key = _bucket_key(run.created_at, period)
        usage_by_bucket[key] += 1
        total_runs += 1
    total_tokens = int(runs_qs.aggregate(total=Sum("tokens_used")).get("total") or 0)
    return dict(usage_by_bucket), total_runs, total_tokens


def _collect_buckets(user, period: str = "weekly"):
    entries_qs = (
        Entry.objects.filter(topic__owner=user)
        .select_related("topic")
        .order_by("date_added")
    )
    topics_qs = Topic.objects.filter(owner=user)

    entry_counts = defaultdict(int)
    topic_sets = defaultdict(set)

    for entry in entries_qs:
        key = _bucket_key(entry.date_added, period)
        entry_counts[key] += 1
        topic_sets[key].add(entry.topic_id)

    for topic in topics_qs:
        key = _bucket_key(topic.date_added, period)
        entry_counts.setdefault(key, 0)
        topic_sets[key].add(topic.id)

    ai_map, total_ai_runs, total_ai_tokens = _collect_ai_usage(user, period=period)
    for bucket_key in ai_map:
        entry_counts.setdefault(bucket_key, 0)
        topic_sets.setdefault(bucket_key, set())

    buckets = sorted(entry_counts.keys())
    counts = [entry_counts[b] for b in buckets]
    unique_topics = [len(topic_sets[b]) for b in buckets]
    ai_runs = [int(ai_map.get(b, 0)) for b in buckets]
    return buckets, counts, unique_topics, ai_runs, total_ai_runs, total_ai_tokens


def collect_dashboard_payload(user, period: str = "weekly") -> dict:
    period_clean = (period or "weekly").strip().lower()
    if period_clean not in ("weekly", "monthly"):
        period_clean = "weekly"
    buckets, counts, unique_topics, ai_runs, total_ai_runs, total_ai_tokens = _collect_buckets(
        user, period=period_clean
    )
    return {
        "period": period_clean,
        "labels": buckets,
        "entries": counts,
        "distinct_topics": unique_topics,
        "ai_runs": ai_runs,
        "ai_runs_total": total_ai_runs,
        "ai_tokens_total": total_ai_tokens,
    }


def plot_topic_entry(
    user,
    period: str = "weekly",
    ai_usage_by_bucket: dict[str, int] | None = None,
    ai_tokens_total: int | None = None,
) -> io.BytesIO:
    """Renders a PNG buffer with entries/topics (top) and AI summarizer usage (bottom)."""
    buckets, counts, unique_topics, ai_runs, _, collected_tokens = _collect_buckets(user, period=period)
    if ai_usage_by_bucket is not None:
        ai_runs = [int(ai_usage_by_bucket.get(b, 0)) for b in buckets]
    tokens_total = collected_tokens if ai_tokens_total is None else ai_tokens_total

    fig, (ax_main, ax_ai) = plt.subplots(
        2,
        1,
        figsize=(9.5, 5.6),
        sharex=True,
        gridspec_kw={"height_ratios": [3.2, 1.2], "hspace": 0.32},
    )

    if not buckets:
        ax_main.text(0.5, 0.5, "No learning log entries yet", ha="center", va="center")
        ax_main.set_axis_off()
        ax_ai.set_axis_off()
    else:
        x = list(range(len(buckets)))
        ax_main.bar(x, counts, width=0.55, label="Entries", alpha=0.85)
        ax_main.plot(x, unique_topics, marker="o", linewidth=2, label="Distinct topics")
        ax_main.set_title(f"Learning Log Activity ({period.capitalize()})")
        ax_main.set_ylabel("Count")
        ax_main.yaxis.set_major_locator(mticker.MaxNLocator(integer=True))
        ax_main.grid(axis="y", linestyle="--", alpha=0.35)
        ax_main.legend(loc="upper left")

        ax_ai.bar(x, ai_runs, width=0.45, label="AI summarizer runs")
        ax_ai.set_ylabel("AI runs")
        ax_ai.yaxis.set_major_locator(mticker.MaxNLocator(integer=True))
        ax_ai.set_xticks(x)
        ax_ai.set_xticklabels(buckets, rotation=30, ha="right")
        ax_ai.grid(axis="y", linestyle="--", alpha=0.35)

        total_runs = sum(ai_runs)
        footer = f"AI Summarizer: {total_runs} tracked run(s) | {tokens_total} tokens"
        fig.text(0.01, 0.01, footer, fontsize=9)
        fig.subplots_adjust(bottom=0.18)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", dpi=150)
    plt.close(fig)
    buf.seek(0)
    return buf