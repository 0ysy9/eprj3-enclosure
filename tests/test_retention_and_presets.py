"""Tests for holeless board retention (snap-fit + ledge + hold-down ribs) and M2/M2.5/M3/heat-set presets."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eprj3_enclosure.config import FASTENER_PRESETS, EnclosureConfig
from eprj3_enclosure.generator import generate_enclosure_artifacts
from eprj3_enclosure.parser import parse_project

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def test_holeless_ch32h417_auto_activates_snap_ledge_zero_interference(tmp_path: Path):
    geom = json.loads((FIXTURES / "derived" / "ch32h417_board_geometry.json").read_text(encoding="utf-8"))
    report = generate_enclosure_artifacts(geom, outdir=tmp_path / "ch32_snap", render_preview=False, render_html_preview=False)

    assert report["digital_verification_pass"] is True
    assert report["interferences"]["lower_vs_pcb_mm3"] == 0.0
    assert report["interferences"]["upper_vs_pcb_mm3"] == 0.0
    assert report["interferences"]["lower_vs_upper_mm3"] == 0.0
    assert report["interferences"]["components"] == []

    ret = report["retention"]
    assert ret["mode"] == "snap_ledge"
    # CH32H417 has ports on top (CN1) and bottom (USB1) -> clips placed cleanly on left & right walls!
    clip_walls = {c["wall"] for c in ret["snap_clips"]}
    assert clip_walls == {"left", "right"}
    assert all(c["remaining_wall_at_pocket_mm"] >= 1.2 for c in ret["snap_clips"])
    assert any(l["status"] == "added" for l in ret["pcb_ledges"])
    assert any(r["status"] == "added" for r in ret["hold_down_ribs"])


@pytest.mark.parametrize("preset_name", ["M2", "M2.5", "M3", "M2_heatset", "M2.5_heatset", "M3_heatset"])
def test_fastener_presets_all_pass_watertight_and_zero_interference(tmp_path: Path, preset_name: str):
    cfg = EnclosureConfig(fastener_preset=preset_name)
    for k, v in FASTENER_PRESETS[preset_name].items():
        assert getattr(cfg, k) == v

    geom = parse_project(FIXTURES / "rounded_rect_m3")
    report = generate_enclosure_artifacts(
        geom,
        outdir=tmp_path / preset_name,
        cfg=cfg,
        render_preview=False,
        render_html_preview=False,
    )
    assert report["digital_verification_pass"] is True
    assert report["retention"]["mode"] == "bosses"
    assert report["retention"]["fastener_preset"] == preset_name
    assert len(report["bosses"]) == 4
    assert report["interferences"]["lower_vs_upper_mm3"] == 0.0
    assert report["interferences"]["components"] == []
