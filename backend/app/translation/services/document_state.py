"""Canonical wire states. Page stages may repeat; this is not a linear FSM."""
from enum import Enum


class DocumentStatus(str, Enum):
    UPLOADED = 'uploaded'
    QUEUED = 'queued'
    PARSING = 'parsing'
    ANNOTATING = 'annotating'
    TRANSLATING = 'translating'
    QA = 'qa'
    COMPOSING = 'composing'
    COMPLETED = 'completed'
    FAILED = 'failed'


RUNNING = frozenset(s.value for s in DocumentStatus
                    if s not in {DocumentStatus.UPLOADED, DocumentStatus.COMPLETED, DocumentStatus.FAILED})


def set_status(meta, status):
    # Keep plain strings on the wire and in legacy JSON snapshots.
    meta.status = DocumentStatus(status).value
