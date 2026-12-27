from django.conf import settings
from django.db import models
from django.contrib.auth.models import User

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

    def __str__(self):
        return self.text


class Entry(models.Model):
    # Something specific learned about a topic
    topic = models.ForeignKey(Topic, on_delete=models.CASCADE)
    text = models.TextField()
    date_added = models.DateTimeField(auto_now_add=True)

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