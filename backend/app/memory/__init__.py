"""Conversation and task memory (Phase 3 — Knowledge and Memory).

- :class:`ConversationStore`: conversations per tenant; a run in a
  conversation receives its recent messages as context and a completed run
  adds its objective and result.
- :class:`SQLiteRunStore`: task memory, the record of every run and its
  tasks (outputs, citations, usage), kept across restarts.

Both are stored in SQLite (``SQLITE_PATH``) and scoped by tenant. Episodic
memory for long-term contextual recall is not implemented.
"""

from .conversations import Conversation, ConversationMessage, ConversationStore, MemorySettings
from .tasks import SQLiteRunStore

__all__ = [
    "Conversation",
    "ConversationMessage",
    "ConversationStore",
    "MemorySettings",
    "SQLiteRunStore",
]
