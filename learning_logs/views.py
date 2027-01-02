import base64
import uuid
from django.contrib.auth.decorators import login_required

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

ALLOWED_IMAGE_TYPES = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
}
MAX_IMAGE_BYTES = 4 * 1024 * 1024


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
        return JsonResponse({"error": "Unsupported image type (use PNG, JPG, WEBP, or GIF)."}, status=400)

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

    history = list(thread.messages.order_by("-created_at", "-id")[:MAX_SESSION_MESSAGES])
    history.reverse()
    history_payload = [{"role": m.role, "content": m.content} for m in history]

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