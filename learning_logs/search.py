import os
import sys
from pathlib import Path
import django

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ll_project.settings")
django.setup()

from django.db.models import Q  # noqa: E402
from learning_logs.models import Entry, Topic  # noqa: E402

def search_topics(query: str, owner_id: int | None = None) -> list[Topic]:
    qs = Topic.objects.select_related("owner").filter(text__icontains=query)
    if owner_id is not None:
        qs = qs.filter(owner_id=owner_id)
    return list(qs.order_by("-date_added"))


def search_entries(query: str, owner_id: int | None = None) -> list[Entry]:
    qs = Entry.objects.select_related("topic", "topic__owner").filter(
        Q(text__icontains=query) | Q(topic__text__icontains=query)
    )
    if owner_id is not None:
        qs = qs.filter(topic__owner_id=owner_id)
    return list(qs.order_by("-date_added"))


def run_search(mode: str, query: str, owner_id: int | None = None) -> None:
    modes = {"all", "topics", "entries"}
    if mode not in modes:
        print(f"Unknown mode {mode!r}. Use one of: all, topics, entries")
        sys.exit(1)

    if mode in {"all", "topics"}:
        topics = search_topics(query, owner_id)
        print(f"Topics ({len(topics)}):")
        for topic in topics:
            owner_name = getattr(topic.owner, "username", topic.owner_id)
            timestamp = topic.date_added.strftime("%Y-%m-%d %H:%M")
            print(f"  [{topic.id}] {topic.text} (owner: {owner_name} | {timestamp})")
        print()

    if mode in {"all", "entries"}:
        entries = search_entries(query, owner_id)
        print(f"Entries ({len(entries)}):")
        for entry in entries:
            owner_name = getattr(entry.topic.owner, "username", entry.topic.owner_id)
            timestamp = entry.date_added.strftime("%Y-%m-%d %H:%M")
            snippet = " ".join(entry.text.split())
            print(f"  [{entry.id}] ({entry.topic.text} | owner: {owner_name} | {timestamp}) {snippet}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        print("Usage: python search.py [all|topics|entries] <query> [owner_id]")
        sys.exit(1)

    if args[0] in {"all", "topics", "entries"}:
        if len(args) < 2:
            print("Usage: python search.py [all|topics|entries] <query> [owner_id]")
            sys.exit(1)
        search_mode = args[0]
        search_query = args[1]
        owner_arg = args[2] if len(args) > 2 else None
    else:
        search_mode = "all"
        search_query = args[0]
        owner_arg = args[1] if len(args) > 1 else None

    parsed_owner = int(owner_arg) if owner_arg is not None else None
    run_search(search_mode, search_query, parsed_owner)