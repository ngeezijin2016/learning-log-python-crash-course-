from django.conf import settings
from django.db import models
from django.contrib.auth.models import User
import uuid

class Topic(models.Model):
    """A topic that the user is learning about"""
    text = models.CharField(max_length=200)
    date_added = models.DateTimeField(auto_now_add=True)
    owner = models.ForeignKey(User, on_delete=models.CASCADE)
    space = models.ForeignKey(
        "StudySpace",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="topics",
    )
    is_public = models.BooleanField(default=False, db_index=True)
    share_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    def __str__(self):
        return self.text


class Entry(models.Model):
    # Something specific learned about a topic
    topic = models.ForeignKey(Topic, on_delete=models.CASCADE)
    text = models.TextField()
    date_added = models.DateTimeField(auto_now_add=True)
    is_public = models.BooleanField(default=False, db_index=True)
    share_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    class Meta:
        verbose_name_plural = 'entries'

    def __str__(self):
        return f"{self.text[:50]}... (Open to view full entry)"


class AISummaryRun(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)
    tokens_used = models.PositiveIntegerField(default=0)
    model_name = models.CharField(max_length=120, blank=True, default="")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        ts = self.created_at.strftime("%Y-%m-%d %H:%M") if self.created_at else "unsaved"
        return f"AISummaryRun(user={self.user_id}, tokens={self.tokens_used}, at={ts})"
                                                                                  
class StudySpace(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="study_spaces",
    )
    title = models.CharField(max_length=120, default="Untitled Study Space")
    pomodoro_minutes = models.PositiveSmallIntegerField(default=25)
    pomodoro_ends_at = models.DateTimeField(null=True, blank=True)
    overwatch_enabled = models.BooleanField(default=False)
    overwatch_blocked_domains = models.TextField(
        blank=True,
        default="tiktok.com, netflix.com, twitch.tv",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.title} ({self.owner})"

class AIChatThread(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ai_chat_threads",
    )
    title = models.CharField(max_length=120, default="New chat")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.title} ({self.owner})"


class AIChatMessage(models.Model):
    ROLE_CHOICES = (
        ("user", "User"),
        ("assistant", "Assistant"),
    )

    thread = models.ForeignKey(
        AIChatThread,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    role = models.CharField(max_length=16, choices=ROLE_CHOICES)
    content = models.TextField()
    mode = models.CharField(max_length=16, default="auto")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.role}: {self.content[:40]}"
    
class ReleaseNote(models.Model):
    version = models.CharField(max_length=32, default="v1.0")
    title = models.CharField(max_length=160)
    summary = models.TextField()
    highlights = models.TextField(
        blank=True,
        help_text="One highlight per line for the What's New page.",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.version} — {self.title}"


class SiteBanner(models.Model):
    LEVEL_CHOICES = (
        ("info", "Info"),
        ("warning", "Warning"),
        ("success", "Success"),
    )
    message = models.CharField(max_length=240)
    level = models.CharField(max_length=16, choices=LEVEL_CHOICES, default="info")
    is_active = models.BooleanField(default=False)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        state = "LIVE" if self.is_active else "OFF"
        return f"[{state}] {self.message[:40]}"

class AdminAccessLog(models.Model):
    EVENT_CHOICES = (
        ("portal_view", "Portal View"),
        ("login_failed", "Login Failed"),
        ("login_locked_notice", "Repeated Failures"),
    )

    username_attempted = models.CharField(max_length=150)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    event = models.CharField(max_length=32, choices=EVENT_CHOICES)
    failure_count = models.PositiveIntegerField(default=0)
    path = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.username_attempted} [{self.event}] @ {self.created_at}"