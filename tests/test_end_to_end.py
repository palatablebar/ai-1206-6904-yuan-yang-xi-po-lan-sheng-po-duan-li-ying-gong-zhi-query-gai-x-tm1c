"""End-to-end tests covering full pipeline, CLI, HTTP dispatch, and edition propagation."""

import json
import tempfile
import unittest
from pathlib import Path

from marine_rope_query.cli import main as cli_main
from marine_rope_query.engine import MarineRopeQueryEngine, default_project_root
from marine_rope_query.web_handler import dispatch


class TestEndToEnd(unittest.TestCase):
    def test_clean_mooring_samples_pipeline(self) -> None:
        root = default_project_root()
        samples = json.loads((root / "sample_data" / "clean_mooring_queries.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            engine = MarineRopeQueryEngine(db_path=Path(tmp) / "e2e.sqlite3")
            for item in samples:
                res = engine.process_query(
                    raw_query=item["query"],
                    query_id=item["query_id"],
                    sea_area=item["sea_area"],
                    ambient_temp_c=item["ambient_temp_c"],
                    query_utc=item["query_utc"],
                )
                self.assertTrue(res["accepted"], f"Expected clean query {item['query_id']} accepted")
                self.assertEqual(res["status_code"], "REWRITE_OK")
                self.assertIsNotNone(res["receipt_id"])
                rec = engine.receipt_log.get_receipt(res["receipt_id"])
                self.assertIsNotNone(rec)
                self.assertTrue(engine.receipt_log.verify_receipt_digest(rec))

    def test_degraded_dirty_samples_isolation_and_ood(self) -> None:
        root = default_project_root()
        dirty = json.loads((root / "sample_data" / "degraded_dirty_queries.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            engine = MarineRopeQueryEngine(db_path=Path(tmp) / "dirty.sqlite3")
            by_id = {}
            for item in dirty:
                res = engine.process_query(
                    raw_query=item["query"],
                    query_id=item["query_id"],
                    sea_area=item["sea_area"],
                    ambient_temp_c=item["ambient_temp_c"],
                    query_utc=item["query_utc"],
                )
                by_id[item["query_id"]] = res

            # DEG-001: zero-width chars + emoji + fullwidth digits still resolves HMPE safely!
            self.assertTrue(by_id["DEG-001"]["accepted"])
            self.assertGreaterEqual(by_id["DEG-001"]["stripped_control_count"], 3)
            # DEG-002: Nylon PA6 surge tail at -30C blocks SH_PA_STD cryogenic embrittlement
            blk_codes_002 = {b["reason_code"] for b in by_id["DEG-002"]["cryo_gate"]["blocked_items"]}
            self.assertIn("CRYO_GLASS_TRANSITION", blk_codes_002)
            # DEG-003: Boundary timestamp 2026-12-31T00:00:00Z blocks CCS cert [start, end)
            blk_codes_003 = {b["reason_code"] for b in by_id["DEG-003"]["cryo_gate"]["blocked_items"]}
            self.assertIn("CERT_EXPIRED_AT_BOUNDARY", blk_codes_003)
            # DEG-004 & DEG-005: OOD rejected
            self.assertEqual(by_id["DEG-004"]["status_code"], "OOD_REJECTED")
            self.assertEqual(by_id["DEG-005"]["status_code"], "OOD_REJECTED")

    def test_cross_module_edition_publish_invalidation_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "hub_e2e.sqlite3"
            engine = MarineRopeQueryEngine(db_path=db_path)
            r1 = engine.process_query("120tf 12-strand 64mm 迪尼玛", sea_area="ARCTIC", ambient_temp_c=-30.0, query_utc="2026-06-01T00:00:00Z")
            v1_hash = r1["config_hash"]

            active_rules = engine.hub.get_active_edition().rules_payload
            patched_edges = list(active_rules["alias_edges"]) + [
                {
                    "src": "HMPE",
                    "dst": "HMPE_POLAR_ULTRA",
                    "weight": 0.99,
                    "fiber": "HMPE",
                    "mbl_factor": 1.12,
                    "elongation_pct": 4.0,
                    "sheath_code": "SH_UHMWPE_CRYO",
                }
            ]
            pub = engine.publish_lexicon("r2-polar-ultra", {"alias_edges": patched_edges}, expected_version=1, note="add ultra")
            self.assertTrue(pub.accepted)
            self.assertNotEqual(pub.active_config_hash, v1_hash)
            self.assertEqual(engine.fiber_tree.config_hash, pub.active_config_hash)
            self.assertEqual(engine.cryo_gate.config_hash, pub.active_config_hash)
            self.assertEqual(engine.receipt_log.config_hash, pub.active_config_hash)

            r2 = engine.process_query("120tf 12-strand 64mm 迪尼玛", sea_area="ARCTIC", ambient_temp_c=-30.0, query_utc="2026-06-01T00:00:00Z")
            self.assertFalse(r2["rewrite_tree"]["cache_hit"])
            self.assertIn("HMPE_POLAR_ULTRA", {c["target_term"] for c in r2["candidates"]})

            # Restart engine on same SQLite WAL DB and verify version 2 persists, then roll back to version 1.
            restarted = MarineRopeQueryEngine(db_path=db_path)
            self.assertEqual(restarted.get_lexicon_state().active_version, 2)
            rb = restarted.rollback_lexicon(target_version=1, expected_version=2, note="e2e rollback")
            self.assertTrue(rb.accepted)
            self.assertEqual(rb.active_version, 3)
            r3 = restarted.process_query("120tf 12-strand 64mm 迪尼玛", sea_area="ARCTIC", ambient_temp_c=-30.0, query_utc="2026-06-01T00:00:00Z")
            self.assertNotIn("HMPE_POLAR_ULTRA", {c["target_term"] for c in r3["candidates"]})

    def test_http_dispatch_routes_and_conflict_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine = MarineRopeQueryEngine(db_path=Path(tmp) / "http.sqlite3")
            code, health = dispatch("GET", "/healthz", None, engine)
            self.assertEqual(code, 200)
            self.assertEqual(health["status"], "ok")

            code_r, routes = dispatch("GET", "/routes", None, engine)
            self.assertEqual(code_r, 200)
            self.assertGreaterEqual(len(routes["routes"]), 8)

            code_q, q_res = dispatch(
                "POST",
                "/api/query/rewrite",
                {"query": "120tf 64mm Dyneema", "sea_area": "ARCTIC", "ambient_temp_c": -30.0, "query_utc": "2026-06-01T00:00:00Z"},
                engine,
            )
            self.assertEqual(code_q, 200)
            self.assertTrue(q_res["accepted"])

            # Stale publish returns HTTP 409 CONFLICT
            code_c, conflict = dispatch(
                "POST",
                "/api/lexicon/publish",
                {"edition_label": "stale", "expected_version": 99, "rules_payload": {}},
                engine,
            )
            self.assertEqual(code_c, 409)
            self.assertEqual(conflict["error_code"], "STALE_VERSION_CONFLICT")

            export_file = Path(tmp) / "http_export.json"
            code_e, exp = dispatch("POST", "/api/receipts/export", {"output_path": str(export_file)}, engine)
            self.assertEqual(code_e, 200)
            self.assertTrue(exp["exported"])

    def test_cli_demo_degraded_and_probe_subcommands(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "cli.sqlite3")
            for args, expected_key in (
                (["--db-path", db, "demo"], "processed_count"),
                (["--db-path", db, "degraded"], "stale_publish_attempt"),
                (["--db-path", db, "probe", "--top-k", "5"], "macro_recall_at_k"),
            ):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = cli_main(args)
                self.assertEqual(rc, 0)
                parsed = json.loads(buf.getvalue())
                self.assertIn(expected_key, parsed)

    def test_offline_probe_benchmark_through_engine(self) -> None:
        from marine_rope_query.rope_recall_probe import ProbeQueryCase

        root = default_project_root()
        raw_cases = json.loads((root / "sample_data" / "probe_benchmark_cases.json").read_text(encoding="utf-8"))
        cases = [
            ProbeQueryCase(
                query_id=c["query_id"],
                raw_query=c["raw_query"],
                sea_area=c["sea_area"],
                ambient_temp_c=c["ambient_temp_c"],
                query_utc=c["query_utc"],
                expected_relevants=tuple(c["expected_relevants"]),
                expected_blocked_targets=tuple(c["expected_blocked_targets"]),
                expected_ood=c["expected_ood"],
            )
            for c in raw_cases
        ]
        with tempfile.TemporaryDirectory() as tmp:
            engine = MarineRopeQueryEngine(db_path=Path(tmp) / "probe.sqlite3")
            rep = engine.evaluate_probe(cases, top_k=5)
            self.assertEqual(rep.total_queries, 4)
            self.assertGreaterEqual(rep.macro_recall_at_k, 0.8)
            self.assertEqual(rep.ood_rejection_accuracy, 1.0)

    def test_required_society_filters_candidates_and_receipt_lists_accepted_cert(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine = MarineRopeQueryEngine(db_path=Path(tmp) / "society.sqlite3")
            # UHMWPE sheath carries only a DNV certificate in the seed policy.
            ok = engine.process_query(
                "120tf 64mm Dyneema",
                sea_area="ARCTIC",
                ambient_temp_c=-30.0,
                query_utc="2026-06-01T12:00:00Z",
                required_society="DNV",
            )
            self.assertTrue(ok["accepted"])
            self.assertEqual(ok["cryo_gate"]["required_society"], "DNV")
            self.assertTrue(ok["cryo_gate"]["accepted_certificates"])
            self.assertEqual(ok["cryo_gate"]["accepted_certificates"][0]["society"], "DNV")

            # Requiring a society whose certificate does not cover this sheath blocks it;
            # the DNV certificate must never substitute for CCS/ABS.
            blocked = engine.process_query(
                "120tf 64mm Dyneema",
                sea_area="ARCTIC",
                ambient_temp_c=-30.0,
                query_utc="2026-06-01T12:00:00Z",
                required_society="CCS",
            )
            codes = {b["reason_code"] for b in blocked["cryo_gate"]["blocked_items"]}
            self.assertIn("REQUIRED_SOCIETY_CERT_MISSING", codes)
            self.assertEqual(blocked["status_code"], "ALL_CANDIDATES_BLOCKED")
            self.assertEqual(blocked["cryo_gate"]["accepted_certificates"], [])

    def test_naive_timestamp_crossing_cert_boundary_is_held_without_whole_order_reject(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine = MarineRopeQueryEngine(db_path=Path(tmp) / "tz.sqlite3")
            # Naive wall clock (no Z/offset): envelope straddles the CCS PU cert expiry
            # 2026-12-31T00:00:00Z, so the PU branch is held rather than guessed.
            res = engine.process_query(
                "920kN 64mm Dacron mooring",
                sea_area="BALTIC_ICE",
                ambient_temp_c=-25.0,
                query_utc="2026-12-31T00:00:00",
            )
            window = res["cryo_gate"]["time_window"]
            self.assertTrue(window["tz_uncertain"])
            codes = {b["reason_code"] for b in res["cryo_gate"]["blocked_items"]}
            self.assertIn("CERT_TZ_AMBIGUOUS_HOLD", codes)

    def test_rule_update_invalidates_old_conclusions_but_preserves_historic_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine = MarineRopeQueryEngine(db_path=Path(tmp) / "rules.sqlite3")
            first = engine.process_query(
                "120tf 64mm Dyneema",
                sea_area="ARCTIC",
                ambient_temp_c=-30.0,
                query_utc="2026-06-01T12:00:00Z",
            )
            self.assertTrue(first["accepted"])
            old_receipt_id = first["receipt_id"]
            old_config = first["config_hash"]
            old_receipt = engine.receipt_log.get_receipt(old_receipt_id)
            old_cert_id = old_receipt.accepted_certificates[0].cert_id

            # Publish an edition that removes the DNV polar certificate (rule update).
            active_rules = engine.hub.get_active_edition().rules_payload
            pruned_certs = [
                c for c in active_rules["class_certificates"] if c["cert_id"] != old_cert_id
            ]
            pub = engine.publish_lexicon(
                "r2-drop-dnv-cert",
                {"class_certificates": pruned_certs},
                expected_version=1,
                note="invalidate old cert",
            )
            self.assertTrue(pub.accepted)

            # A new inquiry must re-evaluate under the new rules and must not reuse the old verdict.
            second = engine.process_query(
                "120tf 64mm Dyneema",
                sea_area="ARCTIC",
                ambient_temp_c=-30.0,
                query_utc="2026-06-01T12:00:00Z",
            )
            self.assertNotEqual(second["config_hash"], old_config)
            self.assertEqual(second["status_code"], "ALL_CANDIDATES_BLOCKED")

            # The historic receipt remains intact with its original issuing basis.
            historic = engine.receipt_log.get_receipt(old_receipt_id)
            self.assertIsNotNone(historic)
            self.assertEqual(historic.config_hash, old_config)
            self.assertEqual(historic.accepted_certificates[0].cert_id, old_cert_id)
            self.assertTrue(engine.receipt_log.verify_receipt_digest(historic))


if __name__ == "__main__":
    unittest.main()
