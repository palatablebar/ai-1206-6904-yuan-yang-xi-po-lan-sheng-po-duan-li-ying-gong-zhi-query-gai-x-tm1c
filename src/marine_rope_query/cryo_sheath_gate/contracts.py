"""Data contracts for cryogenic sheath embrittlement gating and UTC class certificates."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Tuple

from marine_rope_query.fiber_alias_tree.contracts import RewriteBranch


@dataclass(frozen=True)
class SheathSpec:
    """Thermal and abrasion rating metadata for a mooring rope protective sheath."""

    sheath_code: str
    name: str
    min_operating_temp_c: float
    abrasion_grade: int
    polar_rated: bool


@dataclass(frozen=True)
class ClassCertificate:
    """Classification society certificate bounded by half-open UTC [valid_from, valid_until)."""

    cert_id: str
    society: str
    sheath_code: str
    valid_from_utc: str
    valid_until_utc: str
    min_temp_c: float


@dataclass(frozen=True)
class TimeWindowResolution:
    """Resolved query instant, or the full UTC envelope when the legacy timestamp lacks a zone.

    A timestamp carrying ``Z`` or an explicit offset resolves to one exact UTC instant
    (``tz_uncertain=False`` and the envelope collapses to that single instant).

    A legacy timestamp without timezone information is never silently assumed to be UTC.
    Instead every plausible UTC interpretation is materialized as the closed envelope
    ``[plausible_utc_from, plausible_utc_until]`` derived from the configured candidate
    offsets; admission must hold across the whole envelope before automatic release.
    """

    raw_query_ts: str
    anchor_utc: str
    tz_uncertain: bool
    plausible_utc_from: str
    plausible_utc_until: str
    assumed_offsets: Tuple[str, ...]


@dataclass(frozen=True)
class AcceptedCertificate:
    """The single class certificate actually relied upon to admit a sheath branch."""

    cert_id: str
    society: str
    sheath_code: str
    valid_from_utc: str
    valid_until_utc: str
    min_temp_c: float
    accepted_at_utc: str


@dataclass(frozen=True)
class SheathBlockItem:
    """Detailed block entry explaining why a sheath substitution was rejected."""

    target_term: str
    sheath_code: str
    reason_code: str
    detail: str
    query_utc: str


@dataclass(frozen=True)
class CryoGateDecision:
    """Gate output separating certified safe branches from cryogenic/expired blocks."""

    sea_area: str
    ambient_temp_c: float
    query_utc: str
    polar_regime: bool
    config_hash: str
    approved_branches: Tuple[RewriteBranch, ...]
    blocked_items: Tuple[SheathBlockItem, ...]
    overlap_conflicts: Tuple[str, ...] = field(default_factory=tuple)
    cache_hit: bool = False
    required_society: str | None = None
    time_window: TimeWindowResolution | None = None
    accepted_certificates: Tuple[AcceptedCertificate, ...] = field(default_factory=tuple)
