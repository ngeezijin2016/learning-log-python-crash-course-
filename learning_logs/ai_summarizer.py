import json
import os
import re
import time
import sys
import requests #type:ignore
from django.core.cache import cache
from .models import Topic, Entry

API_URL = "https://openrouter.ai/api/v1/chat/completions"
COOLDOWN_SECONDS = 10
TOTAL_VISUAL_LAYERS = 32
MAX_SESSION_MESSAGES = 12

BASE_SYSTEM_PROMPT = """You are a Learning Log Assistant AI (v1.0 BETA) running on Learning Logs.
Use the user's learning logs context and earlier messages in this session to answer their prompt directly, accurately, and naturally.
- If the user asks a specific question or gives a custom instruction, answer that prompt directly using relevant evidence from their logs and conversation history rather than forcing a generic log summary.
- Only use the structured summary format (1. Key topics covered, 2. Main takeaways and progress, 3. Suggested next study steps) when the user asks to summarize or overview their logs.
- Keep responses clear, concise, direct, and with no sugarcoating."""


def _cooldown_key(user) -> str:
    return f"ai_summary_cooldown_{user.id}"


def remaining_cooldown(user) -> int:
    until = cache.get(_cooldown_key(user))
    if not until:
        return 0
    return max(0, int(until - time.monotonic()))


def get_mention_candidates(user, query: str = "") -> list[dict]:
    """Returns matching topics and entries for the '@' popup."""
    q = (query or "").strip().lower()
    items = []

    topics = Topic.objects.filter(owner=user).order_by("-date_added")[:25]
    for topic in topics:
        topic_label = f"Topic: {topic.text}"
        if not q or q in topic_label.lower() or q in str(topic.id): #type:ignore
            items.append({
                "kind": "topic",
                "id": topic.id, #type:ignore
                "label": topic_label,
                "subtitle": f"Topic #{topic.id}", #type:ignore
                "insert": f"@topic:{topic.id} ", #type:ignore
            })

        entries = Entry.objects.filter(topic=topic).order_by("-date_added")[:15]
        for entry in entries:
            snippet = " ".join(entry.text.split())
            short_text = snippet if len(snippet) <= 52 else snippet[:49] + "..."
            entry_label = f"Entry #{entry.id}: {short_text}" #type:ignore
            if (
                not q
                or q in entry_label.lower()
                or q in topic.text.lower()
                or q in f"entry #{entry.id}" #type:ignore
            ):
                items.append({
                    "kind": "entry",
                    "id": entry.id, #type:ignore
                    "topic_id": topic.id, #type:ignore
                    "label": entry_label,
                    "subtitle": f"{topic.text} • {entry.date_added.strftime('%Y-%m-%d')}", #type:ignore
                    "insert": f"@entry:{entry.id} ",#type:ignore
                })

    return items[:20]


def parse_mentions_from_prompt(prompt: str, topic_id=None, entry_id=None):
    """Extracts @topic:<id> or @entry:<id> tokens if present in the prompt."""
    clean_prompt = prompt or ""
    if not entry_id:
        m_entry = re.search(r"@entry:(\d+)\b", clean_prompt, re.IGNORECASE)
        if m_entry:
            entry_id = int(m_entry.group(1))
    if not topic_id:
        m_topic = re.search(r"@topic:(\d+)\b", clean_prompt, re.IGNORECASE)
        if m_topic:
            topic_id = int(m_topic.group(1))
    return clean_prompt.strip(), topic_id, entry_id


def fetch_user_logs_text(user, topic_id=None, entry_id=None) -> str:
    """Pulls the logged-in user's topics and/or specific entry from Django's database."""
    if entry_id:
        entry = Entry.objects.filter(id=entry_id, topic__owner=user).select_related("topic").first()
        if not entry:
            return ""
        date_str = entry.date_added.strftime("%Y-%m-%d")
        return f"=== Topic: {entry.topic.text} ===\n[Entry #{entry.id} | {date_str}] {entry.text}" #type:ignore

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
            lines.append(f"[Entry #{entry.id} | {date_str}] {entry.text}") #type:ignore

    return "\n".join(lines)


def _clamp_temperature(temp) -> float:
    try:
        val = float(temp)
    except (TypeError, ValueError):
        return 0.7
    return max(0.0, min(2.0, val))


def _latest_word_candidate(text: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_'\-]+", text or "")
    return tokens[-1] if tokens else "—"


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _sanitize_history(history) -> list[dict]:
    if not isinstance(history, list):
        return []
    cleaned = []
    for msg in history[-MAX_SESSION_MESSAGES:]:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            cleaned.append({"role": role, "content": content[:4000]})
    return cleaned


def stream_prompt_summary(
    user,
    prompt: str = "",
    topic_id=None,
    entry_id=None,
    temperature=0.7,
    model: str = "openrouter/free",
    chat_history=None,
    on_complete_assistant=None,
):
    """Generator yielding SSE events with session memory and live telemetry."""
    temp = _clamp_temperature(temperature)
    clean_prompt, resolved_topic_id, resolved_entry_id = parse_mentions_from_prompt(
        prompt, topic_id=topic_id, entry_id=entry_id
    )
    history = _sanitize_history(chat_history)

    wait = remaining_cooldown(user)
    if wait > 0:
        yield _sse({
            "type": "telemetry",
            "layer": 0,
            "total_layers": TOTAL_VISUAL_LAYERS,
            "temperature": temp,
            "predicting_word": "—",
            "status": f"Cooldown ({wait}s)",
        })
        yield _sse({"type": "error", "text": f"Cooldown active—please wait {wait}s before sending another prompt."})
        return

    yield _sse({
        "type": "step",
        "step": 1,
        "text": "Reading your selected topic/entry, session memory, and prompt...",
    })
    yield _sse({
        "type": "telemetry",
        "layer": 4,
        "total_layers": TOTAL_VISUAL_LAYERS,
        "temperature": temp,
        "predicting_word": "context",
        "status": "Fetching logs",
    })

    logs_text = fetch_user_logs_text(
        user, topic_id=resolved_topic_id, entry_id=resolved_entry_id
    )
    if not logs_text:
        yield _sse({
            "type": "telemetry",
            "layer": 0,
            "total_layers": TOTAL_VISUAL_LAYERS,
            "temperature": temp,
            "predicting_word": "—",
            "status": "No logs found",
        })
        yield _sse({"type": "error", "text": "No matching learning log entries found for that selection."})
        return

    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        yield _sse({"type": "error", "text": "Server configuration error: OPENROUTER_API_KEY is missing."})
        return

    user_instruction = clean_prompt or "Summarize these learning logs."
    current_turn_message = (
        f"Current prompt: {user_instruction}\n\n"
        f"Learning logs context:\n{logs_text}"
    )

    messages = [{"role": "system", "content": BASE_SYSTEM_PROMPT}]
    messages.extend(history)
    messages.append({"role": "user", "content": current_turn_message})

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://learning-log-python-crash-course.onrender.com",
        "X-Title": "Learning Log Summarizer",
    }

    payload = {
        "model": model,
        "temperature": temp,
        "stream": True,
        "messages": messages,
    }

    cache.set(
        _cooldown_key(user),
        time.monotonic() + COOLDOWN_SECONDS,
        timeout=COOLDOWN_SECONDS + 2,
    )

    yield _sse({
        "type": "step",
        "step": 2,
        "text": "Forwarding prompt & session context across reasoning pass...",
    })
    yield _sse({
        "type": "telemetry",
        "layer": 12,
        "total_layers": TOTAL_VISUAL_LAYERS,
        "temperature": temp,
        "predicting_word": "analyzing",
        "status": "Forward pass",
    })

    chunk_count = 0
    accumulated_content = ""

    try:
        with requests.post(
            API_URL, headers=headers, json=payload, stream=True, timeout=45
        ) as response:
            if response.status_code == 429:
                yield _sse({"type": "error", "text": "Hit the free OpenRouter rate limit—wait a minute and try again!"})
                return
            response.raise_for_status()
            response.encoding = "utf-8"

            for raw_line in response.iter_lines(decode_unicode=True):
                if not raw_line:
                    continue
                if not raw_line.startswith("data: "):
                    continue
                data_str = raw_line[6:].strip()
                if data_str == "[DONE]":
                    break

                try:
                    event_obj = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                choices = event_obj.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}

                reasoning_piece = delta.get("reasoning") or delta.get("reasoning_content") or ""
                content_piece = delta.get("content") or ""

                if reasoning_piece:
                    chunk_count += 1
                    layer_num = min(24, 12 + (chunk_count % 13))
                    yield _sse({
                        "type": "telemetry",
                        "layer": layer_num,
                        "total_layers": TOTAL_VISUAL_LAYERS,
                        "temperature": temp,
                        "predicting_word": _latest_word_candidate(reasoning_piece),
                        "status": "Reasoning",
                    })
                    yield _sse({"type": "thinking", "text": reasoning_piece})

                if content_piece:
                    if not accumulated_content:
                        yield _sse({
                            "type": "step",
                            "step": 3,
                            "text": "Predicting next tokens and writing response...",
                        })
                    chunk_count += 1
                    accumulated_content += content_piece
                    layer_num = 25 + ((chunk_count - 1) % 8)
                    yield _sse({
                        "type": "telemetry",
                        "layer": layer_num,
                        "total_layers": TOTAL_VISUAL_LAYERS,
                        "temperature": temp,
                        "predicting_word": _latest_word_candidate(content_piece),
                        "status": "Predicting token",
                    })
                    yield _sse({"type": "token", "text": content_piece})

        if accumulated_content and callable(on_complete_assistant):
            on_complete_assistant(user_instruction, accumulated_content)

        yield _sse({
            "type": "telemetry",
            "layer": TOTAL_VISUAL_LAYERS,
            "total_layers": TOTAL_VISUAL_LAYERS,
            "temperature": temp,
            "predicting_word": "—",
            "status": "Complete",
        })
        yield _sse({"type": "done"})

    except TimeoutError:
        yield _sse({"type": "error", "text": "Error: response timed out."})
    except requests.RequestException as e:
        yield _sse({"type": "error", "text": f"Could not reach the AI service right now: {e}"})

def save_topic_from_ai(user, title: str, initial_entry_text: str = "") -> Topic:
    """Creates a new Topic owned by `user` (and an optional initial Entry)."""
    cleaned_title = " ".join((title or "").split()).strip()
    if not cleaned_title:
        raise ValueError("Topic title cannot be empty.")
    if len(cleaned_title) > 200:
        cleaned_title = cleaned_title[:200].rstrip()

    topic = Topic.objects.create(owner=user, text=cleaned_title)

    cleaned_entry = (initial_entry_text or "").strip()
    if cleaned_entry:
        Entry.objects.create(topic=topic, text=cleaned_entry)

    return topic


def save_entry_from_ai(user, topic_id: int, entry_text: str, create_topic_if_missing: str = "") -> Entry:
    """Saves AI output as an Entry under a topic owned by `user`."""
    cleaned_text = (entry_text or "").strip()
    if not cleaned_text:
        raise ValueError("Entry text cannot be empty.")

    topic = Topic.objects.filter(id=topic_id, owner=user).first()
    if not topic:
        fallback_title = " ".join((create_topic_if_missing or "").split()).strip()
        if not fallback_title:
            raise Topic.DoesNotExist("Matching topic not found for this user.")
        topic = Topic.objects.create(owner=user, text=fallback_title[:200].rstrip())

    return Entry.objects.create(topic=topic, text=cleaned_text)

# def emergency_stop():
#     sys.exit()
#     return "Emergency stop active."