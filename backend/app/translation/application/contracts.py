"""Run identities and owned page results exchanged by application components."""
from dataclasses import dataclass
from app.translation.schemas import LayoutBlock, TranslatedBlock


@dataclass(frozen=True)
class RunToken:
    doc_id: str
    run_id: str


@dataclass(frozen=True)
class PreparedPage:
    blocks: list[LayoutBlock]
    translations: list[TranslatedBlock]
    counters: dict
    annotations: dict
    timings: dict
    total: int
    failed: int
