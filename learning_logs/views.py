from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.views.decorators.http import require_POST
from django.db.models import Q
import json

from .ai_summarizer import (
    MAX_SESSION_MESSAGES,
    get_mention_candidates,
    save_topic_from_ai,
    stream_prompt_summary,
)
from .dashboard import plot_topic_entry
from .models import Topic, Entry
from .forms import TopicForm, EntryForm
from .dashboard import _collect_buckets  # or expose a helper returning (buckets, counts, unique_topics)

@login_required
def dashboard_data(request):
    period = request.GET.get("period", "weekly").lower()
    if period not in ("weekly", "monthly"):
        period = "weekly"

    buckets, counts, unique_topics = _collect_buckets(request.user, period=period)
    ai_runs = [0 for _ in buckets]  # wire to AISummaryRun later

    return JsonResponse({
        "period": period,
        "labels": buckets,
        "entries": counts,
        "distinct_topics": unique_topics,
        "ai_runs": ai_runs,
    })


@login_required
def dashboard(request):
    period = request.GET.get("period", "weekly").lower()
    if period not in ("weekly", "monthly"):
        period = "weekly"

    context = {
        "period": period,
        "total_entries": Entry.objects.filter(topic__owner=request.user).count(),
        "total_topics": Topic.objects.filter(owner=request.user).count(),
        "ai_runs_total": 0,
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

    entries = topic.entry_set.order_by('-date_added')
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
            return redirect('learning_logs:topic', topic_id=topic.id)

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
    """Render the AI summary page immediately; JS connects to the live SSE stream."""
    return render(request, 'learning_logs/ai_summary.html')


@login_required
def ai_summary_stream(request):
    """Stream telemetry, thinking, and tokens with session conversation memory."""
    prompt = request.GET.get("prompt", "")
    topic_id = request.GET.get("topic_id") or None
    entry_id = request.GET.get("entry_id") or None
    temperature = request.GET.get("temperature", "0.7")

    history = request.session.get("ai_chat_history") or []

    def save_turn(user_text, assistant_text):
        updated = list(history)
        updated.append({"role": "user", "content": user_text})
        updated.append({"role": "assistant", "content": assistant_text})
        request.session["ai_chat_history"] = updated[-MAX_SESSION_MESSAGES:]
        request.session.modified = True

    generator = stream_prompt_summary(
        user=request.user,
        prompt=prompt,
        topic_id=topic_id,
        entry_id=entry_id,
        temperature=temperature,
        chat_history=history,
        on_complete_assistant=save_turn,
    )
    response = StreamingHttpResponse(generator, content_type="text/event-stream")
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