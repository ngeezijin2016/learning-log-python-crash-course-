from datetime import timedelta
import re
from django.utils import timezone
from .models import Entry, Topic

# If you already have a StudySpace model in models.py, import it instead of using
# session/cache fallback. This module assumes StudySpace exists in .models:
#   StudySpace(owner, title, pomodoro_minutes, pomodoro_ends_at,
#              overwatch_enabled, overwatch_blocked_domains, is_active)

START_SPACE_RE = re.compile(r"^/start(?:\s+space)?(?:\s+(.*))?$", re.IGNORECASE)

DEFAULT_NON_EDU_KEYWORDS = (
    "beluga",
    "meme",
    "memes",
    "shorts",
    "tiktok",
    "prank",
    "gameplay",
    "let's play",
    "unboxing",
    "gossip",
)

DEFAULT_NON_EDU_HOSTS = (
    "tiktok.com",
    "netflix.com",
    "twitch.tv",
    "9gag.com",
)


def parse_start_space_command(prompt: str) -> tuple[bool, str]:
    """Returns (matched, title). Examples: '/start space', '/start space Django Auth'."""
    cleaned = (prompt or "").strip()
    match = START_SPACE_RE.match(cleaned)
    if not match:
        return False, ""
    title = (match.group(1) or "").strip()[:120]
    return True, title or "Untitled Study Space"


def set_pomodoro(space, minutes: int):
    minutes = max(1, min(180, int(minutes)))
    space.pomodoro_minutes = minutes
    space.pomodoro_ends_at = timezone.now() + timedelta(minutes=minutes)
    space.save(update_fields=["pomodoro_minutes", "pomodoro_ends_at", "updated_at"])
    return space


def pause_pomodoro(space):
    space.pomodoro_ends_at = None
    space.save(update_fields=["pomodoro_ends_at", "updated_at"])
    return space


def rename_space(space, title: str):
    cleaned = (title or "").strip()[:120]
    if not cleaned:
        raise ValueError("Space title cannot be empty.")
    space.title = cleaned
    space.save(update_fields=["title", "updated_at"])
    return space


def create_space_topic_and_entry(user, space, topic_title: str, entry_text: str = ""):
    title_clean = (topic_title or "").strip()[:200]
    if not title_clean:
        raise ValueError("Topic title is required.")

    topic = Topic.objects.create(
        owner=user,
        text=title_clean,
        space=space,
    )
    entry = None
    if (entry_text or "").strip():
        entry = Entry.objects.create(
            topic=topic,
            text=entry_text.strip(),
        )
    return topic, entry


def evaluate_overwatch_signal(space, url: str = "", title: str = "") -> dict:
    """Lightweight heuristic check for off-task/non-educational browsing."""
    if not getattr(space, "overwatch_enabled", False):
        return {"flagged": False, "reason": "overwatch_disabled"}

    hay_url = (url or "").lower()
    hay_title = (title or "").lower()

    custom_hosts = [
        h.strip().lower()
        for h in (getattr(space, "overwatch_blocked_domains", "") or "").split(",")
        if h.strip()
    ]
    hosts = tuple(set(DEFAULT_NON_EDU_HOSTS + tuple(custom_hosts)))

    for host in hosts:
        if host in hay_url:
            return {"flagged": True, "reason": f"Matched distractor domain: {host}"}

    for kw in DEFAULT_NON_EDU_KEYWORDS:
        if kw in hay_title:
            return {"flagged": True, "reason": f"Matched non-educational topic: {kw}"}

    return {"flagged": False, "reason": "clear"}