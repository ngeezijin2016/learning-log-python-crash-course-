from django.shortcuts import render, redirect, get_object_or_404 #type:ignore
from django.contrib.auth.decorators import login_required #type:ignore
from django.http import Http404, HttpResponse, JsonResponse, StreamingHttpResponse #type:ignore
from django.views.decorators.http import require_POST #type:ignore
from django.db.models import Q #type:ignore
import json

from .models import StudySpace
from .space import (
    create_space_topic_and_entry,
    evaluate_overwatch_signal,
    parse_start_space_command,
    pause_pomodoro,
    rename_space,
    set_pomodoro,
)

from .ai_summarizer import (
    MAX_SESSION_MESSAGES,
    get_mention_candidates,
    save_topic_from_ai,
    stream_prompt_summary,
)
from .dashboard import collect_dashboard_payload, plot_topic_entry
from .models import AISummaryRun, Topic, Entry
from .forms import TopicForm, EntryForm

from .ai_summarizer import (
    MAX_SESSION_MESSAGES,
    build_logs_tree_graph,
    get_mention_candidates,
    parse_mentions_from_prompt,
    save_topic_from_ai,
    stream_prompt_summary,
)

from django.contrib import messages #type:ignore
from django.contrib.auth import get_user_model, logout #type:ignore
from django.contrib.auth.decorators import login_required #type:ignore
from django.db import transaction #type:ignore
from django.shortcuts import redirect,  #type:ignore
from django.views.decorators.http import require_http_methods #type:ignore

User = get_user_model()


@login_required
@require_http_methods(["GET", "POST"])
def delete_account(request):
    if request.method == "GET":
        # Optional fallback if someone hits the URL directly
        return redirect("learning_logs:settings")

    confirm_text = request.POST.get("confirm_delete", "").strip()
    if confirm_text != "DELETE":
        messages.error(request, "You must type DELETE exactly to confirm account deletion.")
        return redirect("learning_logs:settings")

    user = request.user

    with transaction.atomic():
        # If you have non-cascade models (e.g., audit logs, files in object storage),
        # clean them up here before deleting the user.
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
    return render(request, 'learning_logs/index.html')


@login_required
def ai_mentions(request):
    q = request.GET.get("q", "")
    items = get_mention_candidates(request.user, query=q)
    return JsonResponse({"items": items})


@login_required
def topics(request):
    """Show all topics belonging to the current user."""
    topics = Topic.objects.filter(owner=request.user).order_by('date_added')
    context = {'topics': topics}
    return render(request, 'learning_logs/topics.html', context)


@login_required
def topic(request, topic_id):
    """Show a single topic and all its entries."""
    topic = get_object_or_404(Topic, id=topic_id)
    if topic.owner != request.user:
        raise Http404

    entries = topic.entry_set.order_by('-date_added') #type:ignore
    context = {'topic': topic, 'entries': entries}
    return render(request, 'learning_logs/topic.html', context)


@login_required
def new_topic(request):
    """Add a new topic."""
    if request.method != 'POST':
        form = TopicForm()
    else:
        form = TopicForm(data=request.POST)
        if form.is_valid():
            new_topic = form.save(commit=False)
            new_topic.owner = request.user
            new_topic.save()
            return redirect('learning_logs:topics')

    context = {'form': form}
    return render(request, 'learning_logs/new_topic.html', context)


@login_required
def new_entry(request, topic_id):
    """Add a new entry for a particular topic."""
    topic = get_object_or_404(Topic, id=topic_id)
    if topic.owner != request.user:
        raise Http404

    if request.method != 'POST':
        form = EntryForm()
    else:
        form = EntryForm(data=request.POST)
        if form.is_valid():
            new_entry = form.save(commit=False)
            new_entry.topic = topic
            new_entry.save()
            return redirect('learning_logs:topic', topic_id=topic_id)

    context = {'topic': topic, 'form': form}
    return render(request, 'learning_logs/new_entry.html', context)


@login_required
def edit_entry(request, entry_id):
    """Edit an existing entry."""
    entry = get_object_or_404(Entry, id=entry_id)
    topic = entry.topic
    if topic.owner != request.user:
        raise Http404

    if request.method != 'POST':
        form = EntryForm(instance=entry)
    else:
        form = EntryForm(instance=entry, data=request.POST)
        if form.is_valid():
            form.save()
            return redirect('learning_logs:topic', topic_id=topic.id) #type:ignore

    context = {'entry': entry, 'topic': topic, 'form': form}
    return render(request, 'learning_logs/edit_entry.html', context)


@login_required
@require_POST
def delete_entry_ajax(request, entry_id):
    """Delete an entry asynchronously for the dust particle animation."""
    entry = get_object_or_404(Entry, id=entry_id)
    if entry.topic.owner != request.user:
        raise Http404

    entry.delete()
    return JsonResponse({'status': 'success', 'entry_id': entry_id})


@login_required
@require_POST
def delete_topic_ajax(request, topic_id):
    """Delete an entire topic and its entries asynchronously."""
    topic = get_object_or_404(Topic, id=topic_id)
    if topic.owner != request.user:
        raise Http404

    topic.delete()
    return JsonResponse({'status': 'success', 'topic_id': topic_id})


@login_required
def settings(request):
    return render(request, 'learning_logs/settings.html')


@login_required
def ai_summary(request):
    threads = AIChatThread.objects.filter(owner=request.user).order_by("-updated_at") #type:ignore
    active_thread = None
    thread_id = request.GET.get("thread")
    if thread_id:
        active_thread = get_object_or_404(AIChatThread, id=thread_id, owner=request.user) #type:ignore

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

    thread = None
    if thread_id:
        thread = get_object_or_404(AIChatThread, id=thread_id, owner=request.user) #type:ignore
    else:
        thread = AIChatThread.objects.create( #type:ignore
            owner=request.user,
            title=generate_chat_title(prompt),
        )

    history = list(
        thread.messages.order_by("-created_at", "-id")[:MAX_SESSION_MESSAGES]
    )
    history.reverse()
    history_payload = [{"role": m.role, "content": m.content} for m in history]

    if prompt:
        AIChatMessage.objects.create( #type:ignore
            thread=thread,
            role="user",
            content=prompt[:4000],
            mode=mode,
        )

    def save_turn(user_text, assistant_text): 
        AIChatMessage.objects.create( #type:ignore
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
    )

    def wrap_generator():
        yield f"data: {json.dumps({'type': 'meta', 'thread_id': thread.id, 'title': thread.title})}\n\n"
        yield from generator

    response = StreamingHttpResponse(wrap_generator(), content_type="text/event-stream") #type:ignore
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
        topic = save_topic_from_ai(
            user=request.user,
            title=title,
            initial_entry_text=initial_entry_text,
        )
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)

    return JsonResponse({
        "id": topic.id,
        "topic_text": topic.text,
    }, status=201)


@login_required
def search(request):
    """Search topics and entries belonging to the current user."""
    query = request.GET.get('q', '').strip()
    mode = request.GET.get('mode', 'all').strip().lower()
    if mode not in {'all', 'topics', 'entries'}:
        mode = 'all'

    topics_qs = Topic.objects.none()
    entries_qs = Entry.objects.none()

    if query:
        if mode in {'all', 'topics'}:
            topics_qs = (
                Topic.objects.filter(owner=request.user, text__icontains=query)
                .order_by('-date_added')
            )
        if mode in {'all', 'entries'}:
            entries_qs = (
                Entry.objects.select_related('topic')
                .filter(topic__owner=request.user)
                .filter(Q(text__icontains=query) | Q(topic__text__icontains=query))
                .order_by('-date_added')
            )

    context = {
        'query': query,
        'mode': mode,
        'topics': topics_qs,
        'entries': entries_qs,
    }
    return render(request, 'learning_logs/search.html', context)

@login_required
def spaces_list(request):
    spaces = StudySpace.objects.filter(owner=request.user)
    active_space = spaces.first()
    return render(
        request,
        "learning_logs/spaces.html",
        {"spaces": spaces, "active_space": active_space},
    )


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
    topics = Topic.objects.filter(owner=request.user, space=space).prefetch_related("entry_set")
    return render(
        request,
        "learning_logs/space_detail.html",
        {"space": space, "topics": topics},
    )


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
        topic, entry = create_space_topic_and_entry(
            user=request.user,
            space=space,
            topic_title=data.get("title", ""),
            entry_text=data.get("entry_text", ""),
        )
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse(
        {"topic_id": topic.id, "topic_text": topic.text, "entry_id": entry.id if entry else None},
        status=201,
    )


@login_required
@require_POST
def space_overwatch_check(request, space_id):
    space = get_object_or_404(StudySpace, id=space_id, owner=request.user)
    data = json.loads(request.body.decode("utf-8") or "{}")
    verdict = evaluate_overwatch_signal(
        space=space,
        url=data.get("url", ""),
        title=data.get("title", ""),
    )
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