import json
import os
import re

from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, logout
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.hashers import check_password
from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from .ai_summarizer import (
    ATTACHMENT_CACHE_PREFIX,
    MAX_SESSION_MESSAGES,
    build_logs_tree_graph,
    extract_review_cards,
    get_mention_candidates,
    parse_mentions_from_prompt,
    save_topic_from_ai,
    stream_prompt_summary,
)
from .dashboard import collect_dashboard_payload, plot_topic_entry
from .forms import EntryForm, TopicForm
from .models import (
    AdminAccessLog,
    AIChatMessage,
    AIChatThread,
    AISummaryRun,
    Entry,
    ReleaseNote,
    SiteBanner,
    StudySpace,
    Topic,
)
from .space import (
    create_space_topic_and_entry,
    evaluate_overwatch_signal,
    parse_start_space_command,
    pause_pomodoro,
    rename_space,
    set_pomodoro,
)
import re
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST
import base64
import uuid

ALLOWED_IMAGE_TYPES = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
}
MAX_IMAGE_BYTES = 4 * 1024 * 1024

def _safe_filename(label: str, ext: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", (label or "export").strip()).strip("-") or "export"
    return f"{slug[:60]}.{ext}"

@login_required
def export_topic_llt(request, topic_id):
    topic_obj = get_object_or_404(Topic, id=topic_id, owner=request.user)
    entries = [
        {
            "text": e.text,
            "date_added": e.date_added.isoformat(),
            "is_public": e.is_public,
        }
        for e in topic_obj.entry_set.order_by("date_added", "id")
    ]
    payload = {
        "format": "learning_logs.topic",
        "version": 1,
        "topic": {"text": topic_obj.text, "is_public": False},
        "entries": entries,
    }
    resp = HttpResponse(
        json.dumps(payload, indent=2, ensure_ascii=False),
        content_type="application/json; charset=utf-8",
    )
    resp["Content-Disposition"] = f'attachment; filename="{_safe_filename(topic_obj.text, "llt")}"'
    return resp

@login_required
def export_entry_lle(request, entry_id):
    entry_obj = get_object_or_404(Entry.objects.select_related("topic"), id=entry_id, topic__owner=request.user)
    payload = {
        "format": "learning_logs.entry",
        "version": 1,
        "entry": {
            "text": entry_obj.text,
            "date_added": entry_obj.date_added.isoformat(),
            "is_public": False,
        },
    }
    resp = HttpResponse(
        json.dumps(payload, indent=2, ensure_ascii=False),
        content_type="application/json; charset=utf-8",
    )
    resp["Content-Disposition"] = f'attachment; filename="{_safe_filename(f"entry-{entry_obj.id}", "lle")}"'
    return resp

@login_required
@require_POST
def import_log_file(request):
    upload = request.FILES.get("file")
    if not upload or upload.size > 2 * 1024 * 1024:
        messages.error(request, "Choose a valid .llt or .lle file (max 2 MB).")
        return redirect("learning_logs:topics")

    filename = (upload.name or "").lower()
    try:
        data = json.loads(upload.read().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        messages.error(request, "Invalid file encoding or JSON structure.")
        return redirect("learning_logs:topics")

    fmt = data.get("format")
    target_topic_id = request.POST.get("target_topic_id")

    with transaction.atomic():
        if fmt == "learning_logs.topic" or filename.endswith(".llt"):
            topic_title = str((data.get("topic") or {}).get("text") or "").strip()[:200]
            if not topic_title:
                messages.error(request, "Missing topic title in .llt file.")
                return redirect("learning_logs:topics")
            created_topic = Topic.objects.create(owner=request.user, text=topic_title, is_public=False)
            for item in data.get("entries") or []:
                text = str((item or {}).get("text") or "").strip()
                if text:
                    entry = Entry.objects.create(topic=created_topic, text=text, is_public=False)
                    dt = parse_datetime(str((item or {}).get("date_added") or ""))
                    if dt:
                        Entry.objects.filter(pk=entry.pk).update(date_added=dt)
            messages.success(request, f'Imported topic "{created_topic.text}".')
            return redirect("learning_logs:topic", topic_id=created_topic.id)

        if fmt == "learning_logs.entry" or filename.endswith(".lle"):
            entry_text = str((data.get("entry") or {}).get("text") or "").strip()
            if not entry_text:
                messages.error(request, "Missing entry text in .lle file.")
                return redirect("learning_logs:topics")

            if target_topic_id:
                target_topic = get_object_or_404(Topic, id=target_topic_id, owner=request.user)
            else:
                target_topic = Topic.objects.create(owner=request.user, text="Imported Entries", is_public=False)

            entry = Entry.objects.create(topic=target_topic, text=entry_text, is_public=False)
            dt = parse_datetime(str((data.get("entry") or {}).get("date_added") or ""))
            if dt:
                Entry.objects.filter(pk=entry.pk).update(date_added=dt)
            messages.success(request, f'Imported entry into "{target_topic.text}".')
            return redirect("learning_logs:topic", topic_id=target_topic.id)

    messages.error(request, "Unsupported .llt / .lle format.")
    return redirect("learning_logs:topics")

User = get_user_model()


def verify_passcode(raw_password: str) -> bool:
    stored_hash = os.environ.get("ADMIN_PORTAL_PASSCODE_HASH", "")
    if not stored_hash or not raw_password:
        return False
    return check_password(raw_password, stored_hash)


def _is_staff(user):
    return user.is_authenticated and user.is_staff


def _admin_attempt_cache_key(user):
    return f"admin_fail:{user.pk}"


def _admin_attempts_locked(user):
    return cache.get(_admin_attempt_cache_key(user), 0) >= 5


def _record_failed_admin_attempt(request, username):
    """Track repeated failed admin attempts without logging raw password guesses."""
    cache_key = _admin_attempt_cache_key(request.user)
    failures = cache.get(cache_key, 0) + 1
    cache.set(cache_key, failures, timeout=900)

    matched_user = User.objects.filter(username__iexact=username).first() if username else None
    event = "login_locked_notice" if failures >= 2 else "login_failed"

    AdminAccessLog.objects.create(
        username_attempted=username or "<anonymous>",
        user=matched_user,
        event=event,
        failure_count=failures,
        path=request.path[:255],
    )
    return failures


@login_required
@require_http_methods(["GET", "POST"])
def delete_account(request):
    if request.method == "GET":
        return redirect("learning_logs:settings")

    confirm_text = request.POST.get("confirm_delete", "").strip()
    if confirm_text != "DELETE":
        messages.error(request, "You must type DELETE exactly to confirm account deletion.")
        return redirect("learning_logs:settings")

    user = request.user

    with transaction.atomic():
        user_to_delete = User.objects.select_for_update().get(pk=user.pk)
        logout(request)
        user_to_delete.delete()

    messages.success(request, "Your account and all associated data have been permanently deleted.")
    return redirect("learning_logs:index")


@login_required
def ai_tree_data(request):
    raw_prompt = request.GET.get("prompt", "")
    topic_id = request.GET.get("topic_id") or None
    entry_id = request.GET.get("entry_id") or None
    _, resolved_topic_id, resolved_entry_id = parse_mentions_from_prompt(
        raw_prompt, topic_id=topic_id, entry_id=entry_id
    )
    payload = build_logs_tree_graph(
        request.user,
        topic_id=resolved_topic_id,
        entry_id=resolved_entry_id,
    )
    return JsonResponse(payload)


@login_required
def dashboard_data(request):
    period = request.GET.get("period", "weekly").lower()
    if period not in ("weekly", "monthly"):
        period = "weekly"

    payload = collect_dashboard_payload(request.user, period=period)
    return JsonResponse(payload)


@login_required
def dashboard(request):
    period = request.GET.get("period", "weekly").lower()
    if period not in ("weekly", "monthly"):
        period = "weekly"

    context = {
        "period": period,
        "total_entries": Entry.objects.filter(topic__owner=request.user).count(),
        "total_topics": Topic.objects.filter(owner=request.user).count(),
        "ai_runs_total": AISummaryRun.objects.filter(user=request.user).count(),
    }
    return render(request, "learning_logs/dashboard.html", context)


@login_required
def dashboard_chart(request):
    period = request.GET.get("period", "weekly").lower()
    if period not in ("weekly", "monthly"):
        period = "weekly"

    buf = plot_topic_entry(request.user, period=period)
    return HttpResponse(buf.getvalue(), content_type="image/png")


def index(request):
    """The home page for Learning Log."""
    return render(request, "learning_logs/index.html")


@login_required
def ai_mentions(request):
    q = request.GET.get("q", "")
    items = get_mention_candidates(request.user, query=q)
    return JsonResponse({"items": items})


@login_required
def topics(request):
    """Show all topics belonging to the current user."""
    topics_qs = Topic.objects.filter(owner=request.user).order_by("date_added")
    return render(request, "learning_logs/topics.html", {"topics": topics_qs})


@login_required
def topic(request, topic_id):
    """Show a single topic and all its entries."""
    topic_obj = get_object_or_404(Topic, id=topic_id)
    if topic_obj.owner != request.user:
        raise Http404

    entries_qs = topic_obj.entry_set.order_by("-date_added")
    return render(request, "learning_logs/topic.html", {"topic": topic_obj, "entries": entries_qs})


@login_required
def new_topic(request):
    """Add a new topic."""
    if request.method != "POST":
        form = TopicForm()
    else:
        form = TopicForm(data=request.POST)
        if form.is_valid():
            created_topic = form.save(commit=False)
            created_topic.owner = request.user
            created_topic.save()
            return redirect("learning_logs:topics")

    return render(request, "learning_logs/new_topic.html", {"form": form})


@login_required
def new_entry(request, topic_id):
    """Add a new entry for a particular topic."""
    topic_obj = get_object_or_404(Topic, id=topic_id)
    if topic_obj.owner != request.user:
        raise Http404

    if request.method != "POST":
        form = EntryForm()
    else:
        form = EntryForm(data=request.POST)
        if form.is_valid():
            created_entry = form.save(commit=False)
            created_entry.topic = topic_obj
            created_entry.save()
            return redirect("learning_logs:topic", topic_id=topic_id)

    return render(request, "learning_logs/new_entry.html", {"topic": topic_obj, "form": form})


@login_required
def edit_entry(request, entry_id):
    """Edit an existing entry."""
    entry_obj = get_object_or_404(Entry, id=entry_id)
    topic_obj = entry_obj.topic
    if topic_obj.owner != request.user:
        raise Http404

    if request.method != "POST":
        form = EntryForm(instance=entry_obj)
    else:
        form = EntryForm(instance=entry_obj, data=request.POST)
        if form.is_valid():
            form.save()
            return redirect("learning_logs:topic", topic_id=topic_obj.id)

    return render(
        request,
        "learning_logs/edit_entry.html",
        {"entry": entry_obj, "topic": topic_obj, "form": form},
    )


@login_required
@require_POST
def delete_entry_ajax(request, entry_id):
    """Delete an entry asynchronously for the dust particle animation."""
    entry_obj = get_object_or_404(Entry, id=entry_id)
    if entry_obj.topic.owner != request.user:
        raise Http404

    entry_obj.delete()
    return JsonResponse({"status": "success", "entry_id": entry_id})


@login_required
@require_POST
def delete_topic_ajax(request, topic_id):
    """Delete an entire topic and its entries asynchronously."""
    topic_obj = get_object_or_404(Topic, id=topic_id)
    if topic_obj.owner != request.user:
        raise Http404

    topic_obj.delete()
    return JsonResponse({"status": "success", "topic_id": topic_id})


@login_required
@require_POST
def toggle_topic_public_ajax(request, topic_id):
    """Toggle a topic's public visibility and return its share URL."""
    topic_obj = get_object_or_404(Topic, id=topic_id)
    if topic_obj.owner != request.user:
        raise Http404

    topic_obj.is_public = not topic_obj.is_public
    topic_obj.save(update_fields=["is_public"])

    share_url = (
        request.build_absolute_uri(
            reverse("learning_logs:public_topic", args=[topic_obj.share_token])
        )
        if topic_obj.is_public
        else None
    )
    return JsonResponse(
        {
            "status": "success",
            "topic_id": topic_obj.id,
            "is_public": topic_obj.is_public,
            "share_url": share_url,
        }
    )


@login_required
@require_POST
def toggle_entry_public_ajax(request, entry_id):
    """Toggle an entry's public visibility and return its share URL."""
    entry_obj = get_object_or_404(Entry, id=entry_id)
    if entry_obj.topic.owner != request.user:
        raise Http404

    entry_obj.is_public = not entry_obj.is_public
    entry_obj.save(update_fields=["is_public"])

    share_url = (
        request.build_absolute_uri(
            reverse("learning_logs:public_entry", args=[entry_obj.share_token])
        )
        if entry_obj.is_public
        else None
    )
    return JsonResponse(
        {
            "status": "success",
            "entry_id": entry_obj.id,
            "is_public": entry_obj.is_public,
            "share_url": share_url,
        }
    )


def public_topic(request, share_token):
    """Read-only public view for a shared topic and its public entries."""
    topic_obj = get_object_or_404(Topic, share_token=share_token, is_public=True)
    entries_qs = topic_obj.entry_set.filter(is_public=True).order_by("-date_added")
    return render(
        request,
        "learning_logs/public_topic.html",
        {"topic": topic_obj, "entries": entries_qs},
    )


def public_entry(request, share_token):
    """Read-only public view for a shared entry."""
    entry_obj = get_object_or_404(
        Entry.objects.select_related("topic"),
        share_token=share_token,
        is_public=True,
    )
    return render(
        request,
        "learning_logs/public_entry.html",
        {"entry": entry_obj, "topic": entry_obj.topic},
    )


@login_required
def settings(request):
    return render(request, "learning_logs/settings.html")


@login_required
def ai_summary(request):
    threads = AIChatThread.objects.filter(owner=request.user).order_by("-updated_at")
    active_thread = None
    thread_id = request.GET.get("thread")
    if thread_id:
        active_thread = get_object_or_404(AIChatThread, id=thread_id, owner=request.user)

    messages_qs = (
        active_thread.messages.order_by("created_at", "id")
        if active_thread
        else []
    )
    return render(
        request,
        "learning_logs/ai_summary.html",
        {
            "threads": threads,
            "active_thread": active_thread,
            "initial_messages": [
                {"role": m.role, "content": m.content, "mode": m.mode}
                for m in messages_qs
            ],
        },
    )


@login_required
def ai_summary_stream(request):
    prompt = request.GET.get("prompt", "").strip()
    topic_id = request.GET.get("topic_id") or None
    entry_id = request.GET.get("entry_id") or None
    mode = request.GET.get("mode", "auto")
    thread_id = request.GET.get("thread_id") or None
    attachment_id = request.GET.get("attachment_id") or None

    if thread_id:
        thread = get_object_or_404(AIChatThread, id=thread_id, owner=request.user)
    else:
        thread = AIChatThread.objects.create(
            owner=request.user,
            title=generate_chat_title(prompt),
        )
    if prompt or attachment_id:
        stored_text = prompt or "[Attached image]"
        if attachment_id:
            stored_text = f"{stored_text} [attach:{attachment_id}]".strip()
        AIChatMessage.objects.create(
            thread=thread,
            role="user",
            content=stored_text[:4000],
            mode=mode,
        )

    history = list(
        thread.messages.order_by("-created_at", "-id")[:MAX_SESSION_MESSAGES]
    )
    history.reverse()
    history_payload = [{"role": m.role, "content": m.content} for m in history]

    if prompt:
        AIChatMessage.objects.create(
            thread=thread,
            role="user",
            content=prompt[:4000],
            mode=mode,
        )

    def save_turn(user_text, assistant_text):
        AIChatMessage.objects.create(
            thread=thread,
            role="assistant",
            content=assistant_text,
            mode=mode,
        )
        if thread.title == "New chat":
            thread.title = generate_chat_title(user_text, assistant_text)
        thread.save(update_fields=["title", "updated_at"])

    generator = stream_prompt_summary(
        user=request.user,
        prompt=prompt,
        topic_id=topic_id,
        entry_id=entry_id,
        temperature=0.7,
        chat_history=history_payload,
        on_complete_assistant=save_turn,
        mode=mode,
        attachment_id=attachment_id,
    )

    def wrap_generator():
        yield f"data: {json.dumps({'type': 'meta', 'thread_id': thread.id, 'title': thread.title})}\n\n"
        yield from generator

    response = StreamingHttpResponse(wrap_generator(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


@login_required
@require_POST
def ai_save_topic(request):
    """Create a new Topic (and optional initial Entry) from a finished AI turn."""
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)

    title = data.get("title", "")
    initial_entry_text = data.get("initial_entry_text", "")

    try:
        created_topic = save_topic_from_ai(
            user=request.user,
            title=title,
            initial_entry_text=initial_entry_text,
        )
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)

    return JsonResponse({"id": created_topic.id, "topic_text": created_topic.text}, status=201)


@login_required
def search(request):
    """Search topics and entries belonging to the current user."""
    query = request.GET.get("q", "").strip()
    mode = request.GET.get("mode", "all").strip().lower()
    if mode not in {"all", "topics", "entries"}:
        mode = "all"

    topics_qs = Topic.objects.none()
    entries_qs = Entry.objects.none()

    if query:
        if mode in {"all", "topics"}:
            topics_qs = Topic.objects.filter(owner=request.user, text__icontains=query).order_by("-date_added")
        if mode in {"all", "entries"}:
            entries_qs = (
                Entry.objects.select_related("topic")
                .filter(topic__owner=request.user)
                .filter(Q(text__icontains=query) | Q(topic__text__icontains=query))
                .order_by("-date_added")
            )

    return render(
        request,
        "learning_logs/search.html",
        {"query": query, "mode": mode, "topics": topics_qs, "entries": entries_qs},
    )


@login_required
def spaces_list(request):
    spaces = StudySpace.objects.filter(owner=request.user)
    active_space = spaces.first()
    return render(request, "learning_logs/spaces.html", {"spaces": spaces, "active_space": active_space})


@login_required
@require_POST
def space_start(request):
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = request.POST

    raw_title = (data.get("title") or "").strip()
    matched, parsed_title = parse_start_space_command(raw_title)
    title = parsed_title if matched else (raw_title or "Untitled Study Space")

    space = StudySpace.objects.create(
        owner=request.user,
        title=title[:120],
        pomodoro_minutes=int(data.get("pomodoro_minutes") or 25),
        overwatch_enabled=bool(data.get("overwatch_enabled", False)),
    )
    return JsonResponse(
        {
            "id": space.id,
            "title": space.title,
            "url": f"/spaces/{space.id}/",
            "overwatch_enabled": space.overwatch_enabled,
        },
        status=201,
    )


@login_required
def space_detail(request, space_id):
    space = get_object_or_404(StudySpace, id=space_id, owner=request.user)
    topics_qs = Topic.objects.filter(owner=request.user, space=space).prefetch_related("entry_set")
    return render(request, "learning_logs/space_detail.html", {"space": space, "topics": topics_qs})


@login_required
@require_POST
def space_update(request, space_id):
    space = get_object_or_404(StudySpace, id=space_id, owner=request.user)
    data = json.loads(request.body.decode("utf-8") or "{}")

    if "title" in data:
        rename_space(space, data["title"])
    if "overwatch_enabled" in data:
        space.overwatch_enabled = bool(data["overwatch_enabled"])
        space.save(update_fields=["overwatch_enabled", "updated_at"])
    if "overwatch_blocked_domains" in data:
        space.overwatch_blocked_domains = str(data["overwatch_blocked_domains"])[:1000]
        space.save(update_fields=["overwatch_blocked_domains", "updated_at"])

    action = data.get("pomodoro_action")
    if action == "start":
        set_pomodoro(space, data.get("pomodoro_minutes") or space.pomodoro_minutes)
    elif action == "pause":
        pause_pomodoro(space)

    return JsonResponse(
        {
            "id": space.id,
            "title": space.title,
            "pomodoro_minutes": space.pomodoro_minutes,
            "pomodoro_ends_at": space.pomodoro_ends_at.isoformat() if space.pomodoro_ends_at else None,
            "overwatch_enabled": space.overwatch_enabled,
        }
    )


@login_required
@require_POST
def space_create_topic(request, space_id):
    space = get_object_or_404(StudySpace, id=space_id, owner=request.user)
    data = json.loads(request.body.decode("utf-8") or "{}")
    try:
        created_topic, entry_obj = create_space_topic_and_entry(
            user=request.user,
            space=space,
            topic_title=data.get("title", ""),
            entry_text=data.get("entry_text", ""),
        )
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse(
        {"topic_id": created_topic.id, "topic_text": created_topic.text, "entry_id": entry_obj.id if entry_obj else None},
        status=201,
    )


@login_required
@require_POST
def space_overwatch_check(request, space_id):
    space = get_object_or_404(StudySpace, id=space_id, owner=request.user)
    data = json.loads(request.body.decode("utf-8") or "{}")
    verdict = evaluate_overwatch_signal(space=space, url=data.get("url", ""), title=data.get("title", ""))
    return JsonResponse(verdict)


@login_required
@require_POST
def space_delete(request, space_id):
    space = get_object_or_404(StudySpace, id=space_id, owner=request.user)
    space.delete()
    return JsonResponse({"status": "deleted", "id": space_id})


def generate_chat_title(prompt: str, reply: str = "") -> str:
    """Generates a short sidebar title from the first prompt/reply with a safe fallback."""
    cleaned = " ".join((prompt or "").split()).strip()
    if not cleaned:
        cleaned = " ".join((reply or "").split()).strip()
    if not cleaned:
        return "New chat"
    cleaned = re.sub(r"@(topic|entry):\d+\b", "", cleaned).strip()
    words = cleaned.split()
    title = " ".join(words[:6])
    return (title[:47] + "...") if len(title) > 50 else (title or "New chat")


@login_required
@require_POST
def ai_chat_thread_delete(request, thread_id):
    thread = get_object_or_404(AIChatThread, id=thread_id, owner=request.user)
    thread.delete()
    return JsonResponse({"status": "deleted", "id": thread_id})


def whats_new(request):
    latest_note = ReleaseNote.objects.order_by("-updated_at").first()
    highlights = []
    if latest_note and latest_note.highlights:
        highlights = [line.strip() for line in latest_note.highlights.splitlines() if line.strip()]
    return render(
        request,
        "learning_logs/whats_new.html",
        {"release_note": latest_note, "highlights": highlights},
    )


PORTAL_UNLOCK_KEY = "admin_portal_unlocked_user_id"


@login_required
@user_passes_test(_is_staff)
@require_http_methods(["GET", "POST"])
def admin_portal(request):
    unlocked = request.session.get(PORTAL_UNLOCK_KEY) == request.user.pk
    latest_note = ReleaseNote.objects.order_by("-updated_at").first()
    banner = SiteBanner.objects.order_by("-updated_at").first()
    actor = request.user
    actor_name = request.user.username

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "lock_portal":
            request.session.pop(PORTAL_UNLOCK_KEY, None)
            request.session.cycle_key()
            messages.success(request, "Admin portal locked.")
            return redirect("learning_logs:admin_portal")

        if action == "unlock_portal":
            if _admin_attempts_locked(request.user):
                messages.error(request, "Too many failed attempts. Try again in 15 minutes.")
                return redirect("learning_logs:admin_portal")

            username = (request.POST.get("username") or "").strip() or actor_name
            password = request.POST.get("password") or ""
            if verify_passcode(password):
                request.session.cycle_key()
                request.session[PORTAL_UNLOCK_KEY] = request.user.pk
                cache.delete(_admin_attempt_cache_key(request.user))
                AdminAccessLog.objects.create(
                    username_attempted=username,
                    user=actor,
                    event="portal_view",
                    failure_count=0,
                    path=request.path[:255],
                )
                messages.success(request, "Admin portal unlocked for this session.")
            else:
                count = _record_failed_admin_attempt(request, username)
                messages.error(request, f"Invalid passcode ({count} attempt(s) logged).")
            return redirect("learning_logs:admin_portal")

        if not unlocked:
            messages.error(request, "Unlock the admin portal first.")
            return redirect("learning_logs:admin_portal")

        if action == "save_release_note":
            version = (request.POST.get("version") or "v1.0").strip()[:32]
            title = (request.POST.get("title") or "").strip()[:160]
            summary = (request.POST.get("summary") or "").strip()
            highlights = (request.POST.get("highlights") or "").strip()

            if not title or not summary:
                messages.error(request, "Title and summary are required for What's New.")
            else:
                if latest_note:
                    latest_note.version = version
                    latest_note.title = title
                    latest_note.summary = summary
                    latest_note.highlights = highlights
                    latest_note.updated_by = actor
                    latest_note.save()
                else:
                    ReleaseNote.objects.create(
                        version=version,
                        title=title,
                        summary=summary,
                        highlights=highlights,
                        updated_by=actor,
                    )
                messages.success(request, "What's New updated.")
            return redirect("learning_logs:admin_portal")

        if action == "save_banner":
            message_text = (request.POST.get("message") or "").strip()[:240]
            level = request.POST.get("level", "info")
            if level not in {"info", "warning", "success"}:
                level = "info"
            is_active = request.POST.get("is_active") == "on"

            if not message_text and is_active:
                messages.error(request, "Add a banner message before turning it on.")
            else:
                if banner:
                    banner.message = message_text
                    banner.level = level
                    banner.is_active = is_active
                    banner.updated_by = actor
                    banner.save()
                else:
                    SiteBanner.objects.create(
                        message=message_text,
                        level=level,
                        is_active=is_active,
                        updated_by=actor,
                    )
                messages.success(request, "Site banner settings saved.")
            return redirect("learning_logs:admin_portal")

        if action == "verify_challenge":
            if _admin_attempts_locked(request.user):
                messages.error(request, "Too many failed attempts. Try again in 15 minutes.")
                return redirect("learning_logs:admin_portal")

            username = (request.POST.get("username") or "").strip()
            password = request.POST.get("password") or ""
            user_check = authenticate(request, username=username, password=password)
            if user_check is None or not user_check.is_staff:
                count = _record_failed_admin_attempt(request, username)
                messages.error(
                    request,
                    f"Verification failed ({count} attempt(s) in current window). Logged without storing password.",
                )
            else:
                cache.delete(_admin_attempt_cache_key(request.user))
                messages.success(request, f"Verified staff credentials for {user_check.username}.")
            return redirect("learning_logs:admin_portal")

    if unlocked:
        AdminAccessLog.objects.create(
            username_attempted=actor_name,
            user=actor,
            event="portal_view",
            failure_count=0,
            path=request.path[:255],
        )

    users_qs = (
        User.objects.annotate(
            topic_count=Count("topic", distinct=True),
            entry_count=Count("topic__entry", distinct=True),
        )
        .order_by("-is_staff", "-last_login", "username")
        if unlocked
        else []
    )
    admin_logs = AdminAccessLog.objects.all()[:100] if unlocked else []

    return render(
        request,
        "learning_logs/admin_portal.html",
        {
            "portal_unlocked": unlocked,
            "release_note": latest_note,
            "banner": banner,
            "users_list": users_qs,
            "admin_logs": admin_logs,
        },
    )


@login_required
@user_passes_test(_is_staff)
@require_POST
def toggle_banner(request):
    if request.session.get(PORTAL_UNLOCK_KEY) != request.user.pk:
        messages.error(request, "Unlock the admin portal first.")
        return redirect("learning_logs:admin_portal")

    banner = SiteBanner.objects.order_by("-updated_at").first()
    if not banner:
        messages.error(request, "Create a banner message first.")
        return redirect("learning_logs:admin_portal")

    banner.is_active = not banner.is_active
    banner.updated_by = request.user
    banner.save(update_fields=["is_active", "updated_by", "updated_at"])
    messages.success(request, "Banner is now LIVE." if banner.is_active else "Banner turned OFF.")
    return redirect("learning_logs:admin_portal")

@login_required
@require_POST
def ai_upload_image(request):
    upload = request.FILES.get("image")
    if not upload:
        return JsonResponse({"error": "No image file provided."}, status=400)
    if upload.size > MAX_IMAGE_BYTES:
        return JsonResponse({"error": "Image must be 4 MB or smaller."}, status=400)

    content_type = (upload.content_type or "").lower()
    if content_type not in ALLOWED_IMAGE_TYPES:
        return JsonResponse(
            {"error": "Unsupported image type (use PNG, JPG, WEBP, or GIF)."},
            status=400,
        )

    raw_bytes = upload.read()
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    data_url = f"data:{content_type};base64,{b64}"
    attachment_id = uuid.uuid4().hex

    cache.set(
        f"{ATTACHMENT_CACHE_PREFIX}{request.user.id}_{attachment_id}",
        {"data_url": data_url, "name": (upload.name or "image")[:120]},
        timeout=900,
    )
    return JsonResponse({"attachment_id": attachment_id, "preview_url": data_url}, status=201)