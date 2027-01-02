import json
import os
import re
import time
import requests
from django.core.cache import cache
from .models import AISummaryRun, Entry, Topic

API_URL = "https://openrouter.ai/api/v1/chat/completions"
COOLDOWN_SECONDS = 10
TOTAL_VISUAL_LAYERS = 32
MAX_SESSION_MESSAGES = 12
VALID_MODES = ("auto", "normal", "study")
ATTACHMENT_CACHE_PREFIX = "ai_img_attach_"

BASE_SYSTEM_PROMPT = """You are a Learning Log Assistant AI (v1.0 BETA) running on Learning Logs.
Use the user's learning logs context and earlier messages in this session to answer their prompt directly, accurately, and naturally.
- If the user asks a specific question or gives a custom instruction, answer that prompt directly using relevant evidence from their logs and conversation history rather than forcing a generic log summary.
- Only use the structured summary format (1. Key topics covered, 2. Main takeaways and progress, 3. Suggested next study steps) when the user asks to summarize or overview their logs.
- Keep responses clear, concise, direct, and with no sugarcoating."""

STUDY_MODE_SYSTEM_PROMPT = """The user is now in Study mode, give the user
Guidance, not direct answers, and encourage or force the user to think
logically and independently without sugarcoating the user's mistakes
and encourage the user to identify mistakes independently."""

REVIEW_CARDS_INSTRUCTION = """When creating flashcards, quiz drills, or review cards, include a fenced block at the end:
```review-cards
[{"q": "Question or mistake prompt", "a": "Concise answer or hint"}]
```"""

_STUDY_CUE_RE = re.compile(
    r"\b("
    r"quiz|test me|flashcard|practice|drill|challenge|"
    r"hint|nudge|guide me|walk me through|"
    r"why did|why is|what am i missing|spot the mistake|debug|stuck|help me figure out"
    r")\b",
    re.IGNORECASE,
)

_CARD_CUE_RE = re.compile(r"\b(flashcard|quiz|review cards?|drill|practice)\b", re.IGNORECASE)


def normalize_mode(mode: str | None) -> str:
    cleaned = (mode or "auto").strip().lower()
    return cleaned if cleaned in VALID_MODES else "auto"


def resolve_study_mode(mode: str | None, prompt: str = "") -> tuple[bool, str]:
    normalized = normalize_mode(mode)
    if normalized == "study":
        return True, "study"
    if normalized == "normal":
        return False, "normal"

    text = (prompt or "").strip()
    if text and _STUDY_CUE_RE.search(text):
        return True, "study"
    return False, "normal"


def build_system_prompt(*, study_mode: bool = False, include_cards: bool = False) -> str:
    parts = [BASE_SYSTEM_PROMPT]
    if study_mode:
        parts.append(STUDY_MODE_SYSTEM_PROMPT)
    if include_cards:
        parts.append(REVIEW_CARDS_INSTRUCTION)
    return "\n\n".join(parts)


def extract_review_cards(text: str) -> list[dict]:
    """Extracts structured review cards from a ```review-cards JSON block."""
    match = re.search(r"```review-cards\s*(\[[\s\S]*?\])\s*```", text or "", re.IGNORECASE)
    if not match:
        return []
    try:
        raw = json.loads(match.group(1))
    except json.JSONDecodeError:
        return []

    cards = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        q = str(item.get("q") or item.get("front") or "").strip()
        a = str(item.get("a") or item.get("back") or "").strip()
        if q and a:
            cards.append({"q": q[:300], "a": a[:600]})
    return cards


def get_cached_attachment(user, attachment_id: str | None) -> dict | None:
    if not attachment_id or not getattr(user, "is_authenticated", False):
        return None
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", str(attachment_id))
    if not cleaned:
        return None
    record = cache.get(f"{ATTACHMENT_CACHE_PREFIX}{user.id}_{cleaned}")
    if isinstance(record, dict) and record.get("data_url"):
        return record
    return None


def _cooldown_key(user) -> str:
    return f"ai_summary_cooldown_{user.id}"


def remaining_cooldown(user) -> int:
    until = cache.get(_cooldown_key(user))
    if not until:
        return 0
    return max(0, int(until - time.monotonic()))


def get_mention_candidates(user, query: str = "") -> list[dict]:
    q = (query or "").strip().lower()
    items = []

    topics = list(
        Topic.objects.filter(owner=user)
        .prefetch_related("entry_set")
        .order_by("-date_added")[:25]
    )
    for topic in topics:
        topic_label = f"Topic: {topic.text}"
        if not q or q in topic_label.lower() or q in str(topic.id):
            items.append({
                "kind": "topic",
                "id": topic.id,
                "label": topic_label,
                "subtitle": f"Topic {topic.id}",
                "insert": f"@topic:{topic.id} ",
            })

        entries = sorted(topic.entry_set.all(), key=lambda e: e.date_added, reverse=True)[:15]
        for entry in entries:
            snippet = " ".join(entry.text.split())
            short_text = snippet if len(snippet) <= 52 else snippet[:49] + "..."
            entry_label = f"Entry {entry.id}: {short_text}"
            if (
                not q
                or q in entry_label.lower()
                or q in topic.text.lower()
                or q in f"entry {entry.id}"
            ):
                items.append({
                    "kind": "entry",
                    "id": entry.id,
                    "topic_id": topic.id,
                    "label": entry_label,
                    "subtitle": f"{topic.text} • {entry.date_added.strftime('%Y-%m-%d')}",
                    "insert": f"@entry:{entry.id} ",
                })

    return items[:20]


def parse_mentions_from_prompt(prompt: str, topic_id=None, entry_id=None):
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


def fetch_user_logs_with_access(user, topic_id=None, entry_id=None) -> tuple[str, list[dict]]:
    accessed: list[dict] = []

    if entry_id:
        entry = (
            Entry.objects.filter(id=entry_id, topic__owner=user)
            .select_related("topic")
            .first()
        )
        if not entry:
            return "", accessed
        date_str = entry.date_added.strftime("%Y-%m-%d")
        snippet = " ".join(entry.text.split())
        accessed.append({
            "kind": "topic",
            "topic_id": entry.topic.id,
            "topic_title": entry.topic.text,
        })
        accessed.append({
            "kind": "entry",
            "topic_id": entry.topic.id,
            "topic_title": entry.topic.text,
            "entry_id": entry.id,
            "date": date_str,
            "snippet": snippet[:80] + ("..." if len(snippet) > 80 else ""),
        })
        text = f"=== Topic: {entry.topic.text} ===\n[Entry {entry.id} | {date_str}] {entry.text}"
        return text, accessed

    topics_qs = Topic.objects.filter(owner=user).prefetch_related("entry_set")
    if topic_id:
        topics_qs = topics_qs.filter(id=topic_id)

    topics = list(topics_qs)
    if not topics:
        return "", accessed

    lines = []
    for topic in topics:
        lines.append(f"=== Topic: {topic.text} ===")
        accessed.append({
            "kind": "topic",
            "topic_id": topic.id,
            "topic_title": topic.text,
        })
        entries = sorted(topic.entry_set.all(), key=lambda e: e.date_added, reverse=True)[:20]
        if not entries:
            lines.append("(No entries yet)")
        for entry in entries:
            date_str = entry.date_added.strftime("%Y-%m-%d")
            snippet = " ".join(entry.text.split())
            lines.append(f"[Entry {entry.id} | {date_str}] {entry.text}")
            accessed.append({
                "kind": "entry",
                "topic_id": topic.id,
                "topic_title": topic.text,
                "entry_id": entry.id,
                "date": date_str,
                "snippet": snippet[:80] + ("..." if len(snippet) > 80 else ""),
            })

    return "\n".join(lines), accessed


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


def _record_ai_run(user, model_name: str, usage: dict | None, prompt_text: str, output_text: str) -> None:
    if not getattr(user, "is_authenticated", False):
        return
    tokens_used = 0
    if isinstance(usage, dict):
        tokens_used = int(usage.get("total_tokens") or 0)
    if tokens_used <= 0:
        tokens_used = max(1, (len(prompt_text) + len(output_text)) // 4)
    AISummaryRun.objects.create(
        user=user,
        tokens_used=tokens_used,
        model_name=(model_name or "")[:120],
    )


def stream_prompt_summary(
    user,
    prompt: str = "",
    topic_id=None,
    entry_id=None,
    temperature=0.7,
    model: str = "openrouter/free",
    chat_history=None,
    on_complete_assistant=None,
    mode: str = "auto",
    study_mode: bool | None = None,
    attachment_id: str | None = None,
):
    temp = _clamp_temperature(temperature)
    clean_prompt, resolved_topic_id, resolved_entry_id = parse_mentions_from_prompt(
        prompt, topic_id=topic_id, entry_id=entry_id
    )
    history = _sanitize_history(chat_history)
    attachment = get_cached_attachment(user, attachment_id)

    requested_mode = normalize_mode(mode)
    if study_mode is not None and requested_mode == "auto":
        use_study_mode = bool(study_mode)
        resolved_mode = "study" if use_study_mode else "normal"
    else:
        use_study_mode, resolved_mode = resolve_study_mode(requested_mode, clean_prompt)

    if re.fullmatch(r"/tree(?:\s+.*)?", clean_prompt, re.IGNORECASE):
        tree_text = build_logs_tree(user, topic_id=resolved_topic_id, entry_id=resolved_entry_id)
        yield _sse({"type": "step", "step": 1, "text": "Rendering local /tree view (no AI)..."})
        yield _sse({"type": "token", "text": f"```text\n{tree_text}\n```"})
        yield _sse({"type": "done"})
        return

    if re.fullmatch(r"/sudo airstrike(?:\s+.*)?", clean_prompt, re.IGNORECASE):
        target = clean_prompt[len("/sudo airstrike"):].strip() or "hecker"
        reply = (
            f"Sudo airstrike: Airstrike to {target} complete. You're welcome.\n"
            f"Payload: Used 1x nuclear bomb, 3x ballistic missiles, and 7x bread 🍞"
        )
        yield _sse({"type": "token", "text": reply})
        if callable(on_complete_assistant):
            on_complete_assistant(clean_prompt, reply)
        yield _sse({"type": "done"})
        return

    wait = remaining_cooldown(user)
    if wait > 0:
        yield _sse({"type": "error", "text": f"Cooldown active—please wait {wait}s before sending another prompt."})
        return

    yield _sse({"type": "step", "step": 1, "text": "Reading your selected topic/entry, session memory, and prompt..."})

    logs_text, access_events = fetch_user_logs_with_access(
        user, topic_id=resolved_topic_id, entry_id=resolved_entry_id
    )
    if not logs_text and not attachment:
        yield _sse({"type": "error", "text": "No matching learning log entries found for that selection."})
        return

    for ev in access_events[:12]:
        yield _sse({"type": "access", **ev})

    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        yield _sse({"type": "error", "text": "Server configuration error: OPENROUTER_API_KEY is missing."})
        return

    user_instruction = clean_prompt or ("Inspect this attached image and explain key concepts." if attachment else "Summarize these learning logs.")
    text_block = f"Current prompt: {user_instruction}"
    if logs_text:
        text_block += f"\n\nLearning logs context:\n{logs_text}"

    if attachment:
        user_content = [
            {"type": "text", "text": text_block},
            {"type": "image_url", "image_url": {"url": attachment["data_url"]}},
        ]
    else:
        user_content = text_block

    include_cards = bool(use_study_mode or _CARD_CUE_RE.search(user_instruction))
    system_prompt = build_system_prompt(study_mode=use_study_mode, include_cards=include_cards)
    messages = [{"role": "system", "content": system_prompt}]
    messages.extend(history)
    messages.append({"role": "user", "content": user_content})

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "[https://learning-log-python-crash-course.onrender.com](https://learning-log-python-crash-course.onrender.com)",
        "X-Title": "Learning Log Summarizer",
    }
    payload = {
        "model": model,
        "temperature": temp,
        "stream": True,
        "messages": messages,
    }

    cache.set(_cooldown_key(user), time.monotonic() + COOLDOWN_SECONDS, timeout=COOLDOWN_SECONDS + 2)
    yield _sse({"type": "step", "step": 2, "text": "Forwarding prompt & session context across reasoning pass..."})

    chunk_count = 0
    accumulated_content = ""
    usage_data = None

    try:
        with requests.post(API_URL, headers=headers, json=payload, stream=True, timeout=45) as response:
            if response.status_code == 429:
                yield _sse({"type": "error", "text": "Hit the free OpenRouter rate limit—wait a minute and try again!"})
                return
            response.raise_for_status()
            response.encoding = "utf-8"

            for raw_line in response.iter_lines(decode_unicode=True):
                if not raw_line or not raw_line.startswith("data: "):
                    continue
                data_str = raw_line[6:].strip()
                if data_str == "[DONE]":
                    break

                try:
                    event_obj = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                if isinstance(event_obj.get("usage"), dict):
                    usage_data = event_obj["usage"]

                choices = event_obj.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}

                reasoning_piece = delta.get("reasoning") or delta.get("reasoning_content") or ""
                content_piece = delta.get("content") or ""

                if reasoning_piece:
                    yield _sse({"type": "thinking", "text": reasoning_piece})

                if content_piece:
                    if not accumulated_content:
                        yield _sse({"type": "step", "step": 3, "text": "Predicting next tokens and writing response..."})
                    chunk_count += 1
                    accumulated_content += content_piece
                    yield _sse({"type": "token", "text": content_piece})

        cards = extract_review_cards(accumulated_content)
        if cards:
            yield _sse({"type": "cards", "cards": cards})

        if accumulated_content:
            _record_ai_run(
                user=user,
                model_name=model,
                usage=usage_data,
                prompt_text=text_block,
                output_text=accumulated_content,
            )
            if callable(on_complete_assistant):
                on_complete_assistant(user_instruction, accumulated_content)

        yield _sse({"type": "done"})

    except TimeoutError:
        yield _sse({"type": "error", "text": "Error: response timed out."})
    except requests.RequestException as e:
        yield _sse({"type": "error", "text": f"Could not reach the AI service right now: {e}"})


def save_topic_from_ai(user, title: str, initial_entry_text: str = "") -> Topic:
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


def build_logs_tree(user, topic_id=None, entry_id=None) -> str:
    if entry_id:
        entry = Entry.objects.filter(id=entry_id, topic__owner=user).select_related("topic").first()
        if not entry:
            return "LearningLogs\n└── (No matching entry found)"
        snippet = " ".join(entry.text.split())
        date_str = entry.date_added.strftime("%Y-%m-%d")
        return (
            f"LearningLogs ({user.username})\n"
            f"└── {entry.topic.text} [{entry.id}]\n"
            f"    └── [Entry {entry.id} | {date_str}] {snippet}"
        )

    topics_qs = Topic.objects.filter(owner=user).prefetch_related("entry_set").order_by("date_added")
    if topic_id:
        topics_qs = topics_qs.filter(id=topic_id)

    topics = list(topics_qs)
    if not topics:
        return f"LearningLogs ({user.username})\n└── (No topics yet)"

    lines = [f"LearningLogs ({user.username})"]
    for t_idx, topic in enumerate(topics):
        is_last_topic = t_idx == len(topics) - 1
        t_prefix = "└── " if is_last_topic else "├── "
        child_pad = "    " if is_last_topic else "│   "
        lines.append(f"{t_prefix}{topic.text} [Topic {topic.id}]")

        entries = sorted(topic.entry_set.all(), key=lambda e: e.date_added, reverse=True)
        if not entries:
            lines.append(f"{child_pad}└── (No entries)")
            continue

        for e_idx, entry in enumerate(entries):
            is_last_entry = e_idx == len(entries) - 1
            e_prefix = "└── " if is_last_entry else "├── "
            snippet = " ".join(entry.text.split())
            if len(snippet) > 90:
                snippet = snippet[:87] + "..."
            date_str = entry.date_added.strftime("%Y-%m-%d")
            lines.append(f"{child_pad}{e_prefix}[{entry.id} | {date_str}] {snippet}")

    return "\n".join(lines)


def build_logs_tree_graph(user, topic_id=None, entry_id=None) -> dict:
    ascii_tree = build_logs_tree(user, topic_id=topic_id, entry_id=entry_id)
    nodes = [{"id": "root", "label": f"LearningLogs ({user.username})", "kind": "root", "url": "/topics/"}]
    edges = []
    seen_spaces = set()

    if entry_id:
        entry = Entry.objects.filter(id=entry_id, topic__owner=user).select_related("topic", "topic__space").first()
        if entry:
            t_id = f"topic-{entry.topic.id}"
            nodes.append({
                "id": t_id,
                "label": entry.topic.text,
                "kind": "topic",
                "url": f"/topics/{entry.topic.id}/",
                "entries_count": entry.topic.entry_set.count(),
            })
            edges.append({"source": "root", "target": t_id, "kind": "hierarchy"})
            snippet = " ".join(entry.text.split())
            nodes.append({
                "id": f"entry-{entry.id}",
                "label": snippet[:64] or f"Entry {entry.id}",
                "full_text": snippet,
                "kind": "entry",
                "url": f"/topics/{entry.topic.id}/",
                "date": entry.date_added.strftime("%Y-%m-%d"),
            })
            edges.append({"source": t_id, "target": f"entry-{entry.id}", "kind": "hierarchy"})
        return {"ascii": ascii_tree, "nodes": nodes, "edges": edges}

    topics_qs = Topic.objects.filter(owner=user).prefetch_related("entry_set").order_by("date_added")
    if topic_id:
        topics_qs = topics_qs.filter(id=topic_id)

    for topic in topics_qs:
        t_id = f"topic-{topic.id}"
        entries = list(topic.entry_set.all())
        nodes.append({
            "id": t_id,
            "label": topic.text,
            "kind": "topic",
            "url": f"/topics/{topic.id}/",
            "entries_count": len(entries),
        })
        edges.append({"source": "root", "target": t_id, "kind": "hierarchy"})

        space = getattr(topic, "space", None)
        if space is not None:
            s_id = f"space-{space.id}"
            if s_id not in seen_spaces:
                seen_spaces.add(s_id)
                nodes.append({"id": s_id, "label": space.title, "kind": "space", "url": f"/spaces/{space.id}/"})
            edges.append({"source": s_id, "target": t_id, "kind": "space"})

        for entry in entries[:12]:
            snippet = " ".join(entry.text.split())
            e_id = f"entry-{entry.id}"
            nodes.append({
                "id": e_id,
                "label": snippet[:54] or f"Entry {entry.id}",
                "full_text": snippet,
                "kind": "entry",
                "url": f"/topics/{topic.id}/",
                "date": entry.date_added.strftime("%Y-%m-%d"),
            })
            edges.append({"source": t_id, "target": e_id, "kind": "hierarchy"})

    return {"ascii": ascii_tree, "nodes": nodes, "edges": edges}