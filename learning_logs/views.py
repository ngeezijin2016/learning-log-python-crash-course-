from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.views.decorators.http import require_POST
from .ai_summarizer import get_mention_candidates

from .models import Topic, Entry
from .forms import TopicForm, EntryForm

import json
import os
import urllib.error
import urllib.request
from django.http import StreamingHttpResponse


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

    # Make sure the topic belongs to the current user
    if topic.owner != request.user:
        raise Http404

    entries = topic.entry_set.order_by('-date_added')
    context = {'topic': topic, 'entries': entries}
    return render(request, 'learning_logs/topic.html', context)


@login_required
def new_topic(request):
    """Add a new topic."""
    if request.method != 'POST':
        # No data submitted; create a blank form.
        form = TopicForm()
    else:
        # POST data submitted; process data.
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

    # Strict ownership check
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
    """Stream step updates, live thinking/reasoning, and summary tokens via SSE."""
    def event_stream():
        def sse(payload):
            return f"data: {json.dumps(payload)}\n\n"

        yield sse({"type": "step", "step": 1, "text": "Reading your topics and entries..."})

        topics = Topic.objects.filter(owner=request.user).order_by('date_added')
        if not topics.exists():
            yield sse({"type": "error", "text": "No topics found yet. Add a few topics and entries first!"})
            return

        log_lines = []
        entry_count = 0
        for topic in topics:
            entries = topic.entry_set.order_by('date_added')
            if entries.exists():
                log_lines.append(f"Topic: {topic.text}")
                for entry in entries:
                    entry_count += 1
                    date_str = entry.date_added.strftime('%Y-%m-%d')
                    log_lines.append(f"  - [{date_str}] {entry.text}")

        if entry_count == 0:
            yield sse({"type": "error", "text": "You have topics, but no entries yet. Write an entry first!"})
            return

        api_key = os.environ.get('OPENROUTER_API_KEY')
        if not api_key:
            yield sse({"type": "error", "text": "Server configuration error: OPENROUTER_API_KEY is missing."})
            return

        yield sse({
            "type": "step",
            "step": 2,
            "text": f"Found {entry_count} entries across {topics.count()} topics. Thinking & analyzing..."
        })

        prompt = (
            "Summarize the user's learning logs constructively using these exact bold section headers:\n"
            "**Key Topics Covered**\n"
            "**Main Takeaways & Progress**\n"
            "**Suggested Next Study Steps**\n\n"
            "Keep the tone supportive, objective, and focused on learning progress.\n\n"
            + "\n".join(log_lines)
        )

        req_body = json.dumps({
            "model": "openrouter/free",
            "stream": True,
            "messages": [
                {
                    "role": "system",
                    "content": "You are a helpful, encouraging study coach summarizing a student's learning log.",
                },
                {"role": "user", "content": prompt},
            ],
        }).encode("utf-8")

        req = urllib.request.Request(
            "https://openrouter.ai/api/v1/chat/completions",
            data=req_body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": request.build_absolute_uri('/'),
                "X-Title": "Learning Log AI Summarizer",
            },
            method="POST",
        )

        started_writing = False
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if not line.startswith("data: "):
                        continue
                    data_str = line[6:]
                    if data_str == "[DONE]":
                        break

                    chunk = json.loads(data_str)
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}

                    reasoning = delta.get("reasoning") or delta.get("reasoning_content")
                    if reasoning:
                        yield sse({"type": "thinking", "text": reasoning})

                    content = delta.get("content")
                    if content:
                        if not started_writing:
                            started_writing = True
                            yield sse({"type": "step", "step": 3, "text": "Writing your summary..."})
                        yield sse({"type": "token", "text": content})

            yield sse({"type": "done"})

        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            yield sse({"type": "error", "text": f"AI service error ({e.code}): {err_body[:200]}"})
        except Exception as e:
            yield sse({"type": "error", "text": f"Connection error: {str(e)}"})

    response = StreamingHttpResponse(event_stream(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response