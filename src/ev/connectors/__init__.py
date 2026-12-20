"""Data source connectors for Deep Research."""

from ev.connectors._stubs import (
    Attachment,
    BaseConnector,
    Document,
    SyncStatus,
)
from ev.connectors.store import KnowledgeStore

__all__ = ["Attachment", "BaseConnector", "Document", "KnowledgeStore", "SyncStatus"]

# Auto-register built-in connectors
import ev.connectors.obsidian  # noqa: F401

try:
    import ev.connectors.gmail  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.gmail_imap  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.gdrive  # noqa: F401
except ImportError:
    pass  # httpx may not be installed

try:
    import ev.connectors.notion  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.granola  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.gcontacts  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.imessage  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.apple_notes  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.apple_music  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.apple_contacts  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.apple_calendar  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.slack_connector  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.outlook  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.imap  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.gcalendar  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.dropbox  # noqa: F401
except ImportError:
    pass  # httpx may not be installed

try:
    import ev.connectors.whatsapp  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.oura  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.apple_health  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.strava  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.spotify  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.google_tasks  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.weather  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.github_notifications  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.hackernews  # noqa: F401
except ImportError:
    pass

try:
    import ev.connectors.news_rss  # noqa: F401
except ImportError:
    pass
