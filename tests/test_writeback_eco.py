"""Tests for offline reproducibility (without downloaded third-party files) and ECO idempotent write-back."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from eprj3_enclosure.config import EnclosureConfig
from eprj3_enclosure.generator import generate_enclosure_artifacts
from eprj3_enclosure.parser import parse_project
from eprj3_enclosure import writeback

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def test_offline_reproducibility_without_external_downloads(tmp_path: Path):
    """All 3 acceptance cases + rounded-rect fixture must run purely from repo-bundled files."""
    # Case 1 (offline via derived geometry snapshot)
    g1 = json.loads((FIXTURES / "derived" / "ch32h417_board_geometry.json").read_text(encoding="utf-8"))
    r1 = generate_enclosure_artifacts(g1, outdir=tmp_path / "case1", render_preview=False, render_html_preview=True)
    assert r1["digital_verification_pass"] is True
    assert (tmp_path / "case1" / "preview_3d.html").exists()

    # Case 2 (offline via derived geometry snapshot)
    g2 = json.loads((FIXTURES / "derived" / "eprj3_example_board_geometry.json").read_text(encoding="utf-8"))
    r2 = generate_enclosure_artifacts(g2, outdir=tmp_path / "case2", render_preview=False, render_html_preview=True)
    assert r2["digital_verification_pass"] is True

    # Case 3 (MIT non-rectangular L-shape fixture)
    g3 = parse_project(FIXTURES / "non_rect_lshape")
    assert g3["board"]["supported"] is False

    # Rounded-rect full .eprj3 -> STL/STEP offline
    g4 = parse_project(FIXTURES / "rounded_rect_m3")
    r4 = generate_enclosure_artifacts(g4, outdir=tmp_path / "case_rounded", render_preview=False, render_html_preview=True)
    assert r4["digital_verification_pass"] is True


def test_writeback_eco_idempotent_replaces_stale_regions(tmp_path: Path, monkeypatch):
    """Simulate a 2-round ECO config change and verify stale Keepout IDs are replaced, never duplicated."""
    geom = parse_project(FIXTURES / "rounded_rect_m3")
    copy_dir = tmp_path / "eco_copy"

    # Simulated PCB region store persisted across mock headless sessions
    store: dict[str, dict[str, Any]] = {}
    id_counter = {"n": 0}

    def fake_run_cli(cli_bin: str, cli_args: list[str], stdin_text: str | None = None, timeout_s: int = 90) -> dict[str, Any]:
        cmd = cli_args[0]
        if cmd == "open":
            return {"ok": True, "value": {"sessionId": "mock-sess"}}
        if cmd == "session":
            return {"ok": True, "value": {"status": "closed"}}
        if cmd == "invoke":
            args_idx = cli_args.index("--args") + 1
            payload = json.loads(cli_args[args_idx])
            if "specs" in payload:
                stale_ids = payload.get("staleIds", [])
                deleted = 0
                for sid in stale_ids:
                    if sid in store:
                        del store[sid]
                        deleted += 1
                before_cnt = len(store)
                created = []
                for s in payload["specs"]:
                    id_counter["n"] += 1
                    rid = f"reg_{id_counter['n']:04d}"
                    rec = {"id": rid, "label": s["label"], "layer": s["layer"], "ruleType": s["ruleType"], "source": s["rect_mil"]}
                    store[rid] = rec
                    created.append({"id": rid, "label": s["label"], "layer": s["layer"], "ruleType": s["ruleType"]})
                return {
                    "ok": True,
                    "value": {
                        "pcbName": "PCB1",
                        "deletedStaleCount": deleted,
                        "beforeRegionCount": before_cnt,
                        "createdCount": len(created),
                        "created": created,
                        "saved": True,
                    },
                }
            if "expectedItems" in payload:
                expected = payload["expectedItems"]
                stale_ids = set(payload.get("staleIds", []))
                mismatches = []
                for exp in expected:
                    got = store.get(exp["id"])
                    if not got or got["layer"] != exp["layer"] or sorted(got["ruleType"]) != sorted(exp["ruleType"]):
                        mismatches.append({"id": exp["id"], "reason": "mismatch"})
                stale_remaining = sorted(stale_ids.intersection(store.keys()))
                return {
                    "ok": True,
                    "value": {
                        "pcbName": "PCB1",
                        "totalRegionsAfterReopen": len(store),
                        "expectedCount": len(expected),
                        "matchedCount": len(expected) - len(mismatches),
                        "mismatches": mismatches,
                        "staleRemaining": stale_remaining,
                    },
                }
        raise AssertionError(f"Unexpected CLI args: {cli_args}")

    monkeypatch.setattr(writeback, "_run_cli", fake_run_cli)

    # Round 1: initial config (wall inset = 1.2mm, boss margin = 0.5mm)
    r1 = writeback.writeback_keepouts_to_copy(
        geom=geom,
        project_dir=FIXTURES / "rounded_rect_m3",
        copy_dir=copy_dir,
        cfg=EnclosureConfig(wall_keepout_inset_mm=1.2, boss_keepout_margin_mm=0.5),
        verify_reopen=True,
    )
    assert r1["roundtrip_pass"] is True
    assert r1["write_phase"]["deletedStaleCount"] == 0
    assert r1["write_phase"]["createdCount"] == 8
    assert r1["reopen_verify_phase"]["totalRegionsAfterReopen"] == 8
    r1_ids = {c["id"] for c in r1["write_phase"]["created"]}

    # Round 2 (ECO): change Keepout geometry (wall inset = 2.0mm, boss margin = 1.0mm) on the SAME copy_dir
    r2 = writeback.writeback_keepouts_to_copy(
        geom=geom,
        project_dir=FIXTURES / "rounded_rect_m3",
        copy_dir=copy_dir,
        cfg=EnclosureConfig(wall_keepout_inset_mm=2.0, boss_keepout_margin_mm=1.0),
        verify_reopen=True,
    )
    assert r2["roundtrip_pass"] is True
    assert r2["write_phase"]["deletedStaleCount"] == 8
    assert r2["write_phase"]["beforeRegionCount"] == 0
    assert r2["write_phase"]["createdCount"] == 8
    assert r2["reopen_verify_phase"]["totalRegionsAfterReopen"] == 8  # replaced, NOT stacked to 16
    assert r2["reopen_verify_phase"]["staleRemaining"] == []
    r2_ids = {c["id"] for c in r2["write_phase"]["created"]}
    assert r1_ids.isdisjoint(r2_ids)
