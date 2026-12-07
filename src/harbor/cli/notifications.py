from rich.console import Console

from harbor.auth.credentials import atomic_write_json, read_json_object
from harbor.constants import NOTIFICATIONS_PATH

REGISTRY_HINT_KEY = "registry-datasets-hint"
MAX_NOTIFICATIONS_BYTES = 256 * 1024


def has_seen_notification(key: str) -> bool:
    """Check if a notification has been shown before."""
    data = read_json_object(NOTIFICATIONS_PATH, MAX_NOTIFICATIONS_BYTES)
    if data is None:
        return False
    seen = data.get("seen")
    return isinstance(seen, list) and key in seen


def mark_notification_seen(key: str) -> None:
    """Mark a notification as shown."""
    try:
        if NOTIFICATIONS_PATH.is_symlink():
            return
        data = read_json_object(NOTIFICATIONS_PATH, MAX_NOTIFICATIONS_BYTES)
        if data is None:
            data = {}
        seen = data.get("seen")
        if not isinstance(seen, list):
            seen = []
            data["seen"] = seen
        if key in seen:
            return
        seen.append(key)
        atomic_write_json(NOTIFICATIONS_PATH, data)
    except (OSError, ValueError, RecursionError):
        pass


def show_registry_hint_if_first_run(console: Console) -> None:
    """Show a hint about available registry datasets on first run."""
    if has_seen_notification(REGISTRY_HINT_KEY):
        return
    mark_notification_seen(REGISTRY_HINT_KEY)
    console.print(
        "[dim]Tip: There are many benchmarks available in Harbor's registry.[/dim]"
    )
    console.print(
        "[dim]Run `harbor datasets list` to see all available datasets.[/dim]"
    )
    console.print()
