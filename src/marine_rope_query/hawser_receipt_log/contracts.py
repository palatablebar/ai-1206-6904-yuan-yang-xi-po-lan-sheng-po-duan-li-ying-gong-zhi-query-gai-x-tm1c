"""Data contracts for mooring rewrite and cryogenic block audit receipts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class BlockedSubstitutionRecord:
    """Unified substitution block item from alias safety or cryogenic sheath gates."""

    source_stage: str
    target_term: str
    sheath_or_fiber: str
    reason_code: str
    detail: str


@dataclass(frozen=True)
class AcceptedCertificateRecord:
    """Certificate actually relied upon to admit a sheath, frozen into the receipt."""

    cert_id: str
    society: str
    sheath_code: str
    valid_from_utc: str
    valid_until_utc: str
    min_temp_c: float
    accepted_at_utc: str


@dataclass(frozen=True)
class TimeWindowEvidence:
    """Frozen evidence of how the query timestamp was interpreted at decision time."""

    raw_query_ts: str
    anchor_utc: str
    tz_uncertain: bool
    plausible_utc_from: str
    plausible_utc_until: str
    assumed_offsets: Tuple[str, ...]


@dataclass(frozen=True)
class HawserDecisionReceipt:
    """Immutable audit receipt recording rewrite tree and block evidence."""

    receipt_id: str
    query_id: str
    raw_query: str
    lexicon_version: int
    config_hash: str
    status_code: str
    mbl_kn: str | None
    diameter_mm: str | None
    sea_area: str
    ambient_temp_c: float
    query_utc: str
    approved_candidates: Tuple[Dict[str, Any], ...]
    blocked_substitutions: Tuple[BlockedSubstitutionRecord, ...]
    free_energy: float
    digest_sha256: str
    created_at: str
    cache_hit: bool = False
    required_society: str | None = None
    time_window_evidence: TimeWindowEvidence | None = None
    accepted_certificates: Tuple[AcceptedCertificateRecord, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ExportResult:
    """Result of atomic JSON receipt export."""

    exported: bool
    output_path: str
    receipt_count: int
    digest_sha256: str | None
    error_code: str | None = None
    error_detail: str | None = None
