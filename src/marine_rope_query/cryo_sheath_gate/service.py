"""Polar brittle-fracture gate and strict half-open [start, end) UTC certificate validator.

Legacy inquiries frequently carry a wall-clock timestamp without any timezone marker.
Such a timestamp must never be silently assumed to be UTC: a wrong guess can reuse an
already-expired certificate. The service therefore materializes every plausible UTC
interpretation of a naive timestamp as a closed envelope (one instant per configured
candidate offset) and only releases a sheath automatically when its certificate is
admissible across the *whole* envelope. If the envelope straddles a renewal/expiry
boundary the decision is held for manual confirmation instead of being guessed — and
the order is never rejected wholesale, so still-usable sheaths are not lost.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Set, Tuple

from marine_rope_query.cryo_sheath_gate.contracts import (
    AcceptedCertificate,
    ClassCertificate,
    CryoGateDecision,
    SheathBlockItem,
    SheathSpec,
    TimeWindowResolution,
)
from marine_rope_query.fiber_alias_tree.contracts import RewriteBranch, RewriteTreeResult


class CryoSheathGateService:
    """Enforce polar sheath glass-transition rules and UTC certificate validity windows."""

    POLAR_SEA_AREAS: Set[str] = {
        "ARCTIC",
        "NORTHERN_SEA_ROUTE",
        "ANTARCTIC",
        "BALTIC_ICE",
        "BERING_WINTER",
        "KARA_SEA",
    }

    # Plausible legacy offsets for timestamps missing explicit timezone information.
    # Covered range: UTC-12 (Baker Island) .. UTC+14 (Kiritimati), whole hours.
    DEFAULT_PLAUSIBLE_OFFSETS_HOURS: Tuple[int, ...] = tuple(range(-12, 15))

    def __init__(
        self,
        sheaths: Dict[str, SheathSpec],
        certificates: Iterable[ClassCertificate],
        config_hash: str,
        polar_threshold_c: float = -20.0,
        plausible_offset_hours: Iterable[int] | None = None,
    ) -> None:
        self._sheaths: Dict[str, SheathSpec] = dict(sheaths)
        self._certificates: Tuple[ClassCertificate, ...] = tuple(certificates)
        self._config_hash = config_hash
        self._polar_threshold_c = polar_threshold_c
        offsets = (
            tuple(plausible_offset_hours)
            if plausible_offset_hours is not None
            else self.DEFAULT_PLAUSIBLE_OFFSETS_HOURS
        )
        self._plausible_offsets: Tuple[timezone, ...] = tuple(
            timezone(timedelta(hours=h)) for h in sorted(dict.fromkeys(offsets))
        )
        self._plausible_offset_labels: Tuple[str, ...] = tuple(
            self._format_offset(timezone(timedelta(hours=h)))
            for h in sorted(dict.fromkeys(offsets))
        )
        self._decision_cache: Dict[tuple, CryoGateDecision] = {}

    @staticmethod
    def _format_offset(tz: timezone) -> str:
        total = int(tz.utcoffset(None).total_seconds())  # type: ignore[union-attr]
        sign = "+" if total >= 0 else "-"
        total = abs(total)
        return f"UTC{sign}{total // 3600:02d}:{(total % 3600) // 60:02d}"

    @property
    def config_hash(self) -> str:
        return self._config_hash

    def reload_policy(
        self,
        sheaths: Dict[str, SheathSpec],
        certificates: Iterable[ClassCertificate],
        new_config_hash: str,
    ) -> int:
        """Update sheath/certificate catalog upon edition publish and purge stale cache."""
        self._sheaths = dict(sheaths)
        self._certificates = tuple(certificates)
        return self.invalidate_cache(new_config_hash)

    def invalidate_cache(self, new_config_hash: str) -> int:
        """Evict cached cryogenic gate decisions tied to previous config hashes."""
        evicted = len(self._decision_cache)
        self._decision_cache.clear()
        self._config_hash = new_config_hash
        return evicted

    @staticmethod
    def _format_utc(dt: datetime) -> str:
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    @staticmethod
    def parse_utc_timestamp(ts_str: str) -> datetime:
        """Parse an explicit ISO-8601 timestamp (Z or offset) into UTC datetime."""
        normalized = ts_str.strip()
        if normalized.endswith("Z") or normalized.endswith("z"):
            normalized = normalized[:-1] + "+00:00"
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            raise ValueError(
                "parse_utc_timestamp requires explicit timezone; use resolve_time_window for naive input"
            )
        return dt.astimezone(timezone.utc)

    def resolve_time_window(self, ts_str: str) -> TimeWindowResolution:
        """Resolve a query timestamp into one instant or a full naive-interpretation envelope.

        Explicit ``Z`` / offset input yields an exact instant (envelope collapses).
        Naive input yields the closed envelope spanning every plausible offset; the
        anchor remains the naive wall clock rendered as-is for traceability.
        """
        raw = ts_str.strip()
        normalized = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        parsed = datetime.fromisoformat(normalized)

        if parsed.tzinfo is not None:
            instant = parsed.astimezone(timezone.utc)
            stamped = self._format_utc(instant)
            return TimeWindowResolution(
                raw_query_ts=raw,
                anchor_utc=stamped,
                tz_uncertain=False,
                plausible_utc_from=stamped,
                plausible_utc_until=stamped,
                assumed_offsets=("EXPLICIT",),
            )

        candidates = tuple(parsed.replace(tzinfo=tz).astimezone(timezone.utc) for tz in self._plausible_offsets)
        env_from = min(candidates)
        env_until = max(candidates)
        anchor = parsed.strftime("%Y-%m-%dT%H:%M:%S")
        return TimeWindowResolution(
            raw_query_ts=raw,
            anchor_utc=anchor,
            tz_uncertain=True,
            plausible_utc_from=self._format_utc(env_from),
            plausible_utc_until=self._format_utc(env_until),
            assumed_offsets=self._plausible_offset_labels,
        )

    def detect_certificate_overlaps(self) -> Tuple[str, ...]:
        """Detect overlapping half-open [start, end) intervals for identical (sheath, society)."""
        grouped: Dict[Tuple[str, str], List[Tuple[datetime, datetime, str]]] = {}
        for cert in self._certificates:
            start = self.parse_utc_timestamp(cert.valid_from_utc)
            end = self.parse_utc_timestamp(cert.valid_until_utc)
            grouped.setdefault((cert.sheath_code, cert.society), []).append((start, end, cert.cert_id))

        conflicts: List[str] = []
        for (sheath_code, society), windows in sorted(grouped.items()):
            windows.sort(key=lambda item: (item[0], item[1]))
            for idx in range(len(windows) - 1):
                s1, e1, id1 = windows[idx]
                s2, e2, id2 = windows[idx + 1]
                # Half-open intervals [s1, e1) and [s2, e2) overlap iff max(s1, s2) < min(e1, e2).
                if max(s1, s2) < min(e1, e2):
                    conflicts.append(f"{sheath_code}:{society}:{id1}<->{id2}")
        return tuple(conflicts)

    def _cert_window(self, cert: ClassCertificate) -> Tuple[datetime, datetime]:
        return (
            self.parse_utc_timestamp(cert.valid_from_utc),
            self.parse_utc_timestamp(cert.valid_until_utc),
        )

    def _candidate_certs_for(
        self,
        sheath_code: str,
        required_society: Optional[str],
    ) -> Tuple[List[ClassCertificate], bool]:
        """Certificates eligible for this sheath under the ship-specified society.

        When a society is mandated, certificates of any other society are invisible to
        admission and can never substitute for the required one. The second return value
        reports whether the catalog holds *any* certificate for the sheath at all, so a
        missing required-society cert is distinguished from a wholly uncertified sheath.
        """
        matching: List[ClassCertificate] = []
        saw_any_cert = False
        for cert in self._certificates:
            if cert.sheath_code != sheath_code:
                continue
            saw_any_cert = True
            if required_society is not None and cert.society != required_society:
                continue
            matching.append(cert)
        return matching, saw_any_cert

    def _admit_certificate(
        self,
        cert: ClassCertificate,
        window: TimeWindowResolution,
        ambient_temp_c: float,
    ) -> Tuple[bool, bool]:
        """Half-open [start, end) check across the whole plausible envelope.

        Returns ``(admitted, boundary_crossed)``. ``boundary_crossed`` means the
        envelope straddles the cert's start/end boundary (valid under some plausible
        UTC interpretations, invalid under others) and therefore cannot be auto-released.
        """
        start, end = self._cert_window(cert)
        env_from = self.parse_utc_timestamp(window.plausible_utc_from)
        env_until = self.parse_utc_timestamp(window.plausible_utc_until)

        valid_at_from = start <= env_from < end
        valid_at_until = start <= env_until < end
        if valid_at_from and valid_at_until:
            if ambient_temp_c < cert.min_temp_c:
                return False, False
            return True, False

        # Divergent validity across the plausible envelope: a renewal/expiry point lies
        # inside the uncertainty band, so guessing either side would be unsafe.
        if valid_at_from != valid_at_until:
            return False, True

        # Invalid at both envelope edges. Check whether some interior interpretation is
        # still valid (short envelope fully inside the window boundary neighborhood).
        any_interior_valid = (env_from < end) and (env_until >= start)
        if any_interior_valid and not (ambient_temp_c < cert.min_temp_c):
            return False, True
        return False, False

    def evaluate(
        self,
        rewrite_tree: RewriteTreeResult,
        sea_area: str,
        ambient_temp_c: float,
        query_utc: str,
        required_society: str | None = None,
    ) -> CryoGateDecision:
        """Filter rewrite branches through cryogenic safety and UTC certificate gates."""
        window = self.resolve_time_window(query_utc)
        society = required_society.strip().upper() if required_society and required_society.strip() else None
        area_upper = sea_area.strip().upper() or "NORTH_ATLANTIC"
        cache_key = (
            f"{rewrite_tree.root_term}:{','.join(b.target_term for b in rewrite_tree.branches)}",
            area_upper,
            float(ambient_temp_c),
            window.raw_query_ts,
            society,
            self._config_hash,
        )
        cached = self._decision_cache.get(cache_key)
        if cached is not None and cached.config_hash == self._config_hash:
            return CryoGateDecision(
                sea_area=cached.sea_area,
                ambient_temp_c=cached.ambient_temp_c,
                query_utc=cached.query_utc,
                polar_regime=cached.polar_regime,
                config_hash=cached.config_hash,
                approved_branches=cached.approved_branches,
                blocked_items=cached.blocked_items,
                overlap_conflicts=cached.overlap_conflicts,
                cache_hit=True,
                required_society=cached.required_society,
                time_window=cached.time_window,
                accepted_certificates=cached.accepted_certificates,
            )

        polar_regime = (ambient_temp_c <= self._polar_threshold_c) or (area_upper in self.POLAR_SEA_AREAS)
        overlaps = self.detect_certificate_overlaps()
        overlap_sheaths = {entry.split(":", 1)[0] for entry in overlaps}

        approved: List[RewriteBranch] = []
        blocked: List[SheathBlockItem] = []
        accepted_certs: List[AcceptedCertificate] = []

        for branch in rewrite_tree.branches:
            sheath = self._sheaths.get(branch.sheath_code)
            if sheath is None:
                blocked.append(
                    SheathBlockItem(
                        target_term=branch.target_term,
                        sheath_code=branch.sheath_code,
                        reason_code="UNKNOWN_SHEATH_SPEC",
                        detail=f"Sheath {branch.sheath_code} missing from active catalog",
                        query_utc=window.anchor_utc,
                    )
                )
                continue

            if branch.sheath_code in overlap_sheaths:
                blocked.append(
                    SheathBlockItem(
                        target_term=branch.target_term,
                        sheath_code=branch.sheath_code,
                        reason_code="CERT_WINDOW_OVERLAP",
                        detail=f"Overlapping class certificate intervals detected for {branch.sheath_code}",
                        query_utc=window.anchor_utc,
                    )
                )
                continue

            if ambient_temp_c < sheath.min_operating_temp_c:
                blocked.append(
                    SheathBlockItem(
                        target_term=branch.target_term,
                        sheath_code=branch.sheath_code,
                        reason_code="CRYO_GLASS_TRANSITION",
                        detail=f"Ambient {ambient_temp_c:.1f}C below sheath floor {sheath.min_operating_temp_c:.1f}C",
                        query_utc=window.anchor_utc,
                    )
                )
                continue

            if polar_regime and not sheath.polar_rated:
                blocked.append(
                    SheathBlockItem(
                        target_term=branch.target_term,
                        sheath_code=branch.sheath_code,
                        reason_code="SHEATH_NOT_POLAR_RATED",
                        detail=f"Sheath {branch.sheath_code} prohibited in polar regime ({area_upper})",
                        query_utc=window.anchor_utc,
                    )
                )
                continue

            candidate_certs, saw_any_cert = self._candidate_certs_for(branch.sheath_code, society)

            if not candidate_certs:
                if society is not None:
                    detail = (
                        f"No active {society} certificate for {branch.sheath_code}; other-society certificates "
                        "are not accepted substitutes"
                    )
                    reason = "REQUIRED_SOCIETY_CERT_MISSING"
                else:
                    detail = f"No class certificate registered for sheath {branch.sheath_code}"
                    reason = "CERT_MISSING"
                blocked.append(
                    SheathBlockItem(
                        target_term=branch.target_term,
                        sheath_code=branch.sheath_code,
                        reason_code=reason,
                        detail=detail,
                        query_utc=window.anchor_utc,
                    )
                )
                continue

            admitted: List[Tuple[ClassCertificate, bool]] = []
            boundary_crossed = False
            for cert in candidate_certs:
                ok, crossed = self._admit_certificate(cert, window, ambient_temp_c)
                if ok:
                    admitted.append((cert, crossed))
                boundary_crossed = boundary_crossed or crossed

            if not admitted:
                if boundary_crossed and window.tz_uncertain:
                    blocked.append(
                        SheathBlockItem(
                            target_term=branch.target_term,
                            sheath_code=branch.sheath_code,
                            reason_code="CERT_TZ_AMBIGUOUS_HOLD",
                            detail=(
                                "Naive timestamp interpretations cross a certificate renewal/expiry point "
                                f"within envelope {window.plausible_utc_from}..{window.plausible_utc_until}; "
                                "held for manual timezone confirmation, not auto-rejected"
                            ),
                            query_utc=window.anchor_utc,
                        )
                    )
                elif boundary_crossed:
                    blocked.append(
                        SheathBlockItem(
                            target_term=branch.target_term,
                            sheath_code=branch.sheath_code,
                            reason_code="CERT_EXPIRED_AT_BOUNDARY",
                            detail=f"No active certificate across evaluation window under [start, end)",
                            query_utc=window.anchor_utc,
                        )
                    )
                elif all(ambient_temp_c < c.min_temp_c for c in candidate_certs):
                    blocked.append(
                        SheathBlockItem(
                            target_term=branch.target_term,
                            sheath_code=branch.sheath_code,
                            reason_code="CRYO_CERT_TEMP_EXCEEDED",
                            detail=f"Ambient {ambient_temp_c:.1f}C below certified limit",
                            query_utc=window.anchor_utc,
                        )
                    )
                else:
                    blocked.append(
                        SheathBlockItem(
                            target_term=branch.target_term,
                            sheath_code=branch.sheath_code,
                            reason_code="CERT_EXPIRED_AT_BOUNDARY",
                            detail=f"No active certificate at {window.anchor_utc} under [start, end) window",
                            query_utc=window.anchor_utc,
                        )
                    )
                continue

            # Deterministic single certificate of record: earliest valid_from, then cert_id.
            chosen = sorted(admitted, key=lambda pair: (self._cert_window(pair[0])[0], pair[0].cert_id))[0][0]
            approved.append(branch)
            accepted_certs.append(
                AcceptedCertificate(
                    cert_id=chosen.cert_id,
                    society=chosen.society,
                    sheath_code=chosen.sheath_code,
                    valid_from_utc=chosen.valid_from_utc,
                    valid_until_utc=chosen.valid_until_utc,
                    min_temp_c=chosen.min_temp_c,
                    accepted_at_utc=window.anchor_utc,
                )
            )

        decision = CryoGateDecision(
            sea_area=area_upper,
            ambient_temp_c=float(ambient_temp_c),
            query_utc=window.anchor_utc,
            polar_regime=polar_regime,
            config_hash=self._config_hash,
            approved_branches=tuple(approved),
            blocked_items=tuple(blocked),
            overlap_conflicts=overlaps,
            cache_hit=False,
            required_society=society,
            time_window=window,
            accepted_certificates=tuple(accepted_certs),
        )
        self._decision_cache[cache_key] = decision
        return decision
