import os
import time
import requests
from django.core.cache import cache
from .models import Topic, Entry

API_URL = "https://openrouter.ai/api/v1/chat/completions"
COOLDOWN_SECONDS = 10

BASE_SYSTEM_PROMPT = """You are a Learning Log Summarizer AI (v1.0 BETA) running on Learning Logs.
Analyze the user's topics and entries and return a clear, encouraging summary with:
1. Key topics covered
2. Main takeaways and progress
3. Suggested next study steps
Keep it concise and easy to read."""


def _cooldown_key(user) -> str:
    return f"ai_summary_cooldown_{user.id}"


def remaining_cooldown(user) -> int:
    until = cache.get(_cooldown_key(user))
    if not until:
        return 0
    return max(0, int(until - time.monotonic()))


def fetch_user_logs_text(user, topic_id=None) -> str:
    """Pulls the logged-in user's topics and entries from Django's database."""
    topics = Topic.objects.filter(owner=user)
    if topic_id:
        topics = topics.filter(id=topic_id)

    if not topics.exists():
        return ""

    lines = []
    for topic in topics:
        lines.append(f"=== Topic: {topic.text} ===")
        entries = Entry.objects.filter(topic=topic).order_by("-date_added")[:20]
        if not entries:
            lines.append("(No entries yet)")
        for entry in entries:
            date_str = entry.date_added.strftime("%Y-%m-%d")
            lines.append(f"[{date_str}] {entry.text}")

    return "\n".join(lines)


def summarize_user_logs(user, topic_id=None, model="openrouter/free") -> str:
    """Fetches logs for `user` and summarizes them via OpenRouter."""
    wait = remaining_cooldown(user)
    if wait > 0:
        return f"Cooldown active—please wait {wait}s before summarizing again."

    logs_text = fetch_user_logs_text(user, topic_id=topic_id)
    if not logs_text:
        return "You don't have any learning log entries to summarize yet!"

    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        return "Server configuration error: OPENROUTER_API_KEY is missing."

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://learning-log-python-crash-course.onrender.com",
        "X-Title": "Learning Log Summarizer",
    }

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": BASE_SYSTEM_PROMPT},
            {"role": "user", "content": f"Summarize these learning logs:\n\n{logs_text}"},
        ],
    }

    # Start cooldown before calling the API so rapid double-clicks are caught right away
    cache.set(
        _cooldown_key(user),
        time.monotonic() + COOLDOWN_SECONDS,
        timeout=COOLDOWN_SECONDS + 2,
    )

    try:
        response = requests.post(API_URL, headers=headers, json=payload, timeout=30)
        if response.status_code == 429:
            return "Hit the free OpenRouter rate limit—wait a minute and try again!"
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"]
    except TimeoutError:
        return "Error: response timed out."
    except requests.RequestException as e:
        return f"Could not reach the AI service right now: {e}"