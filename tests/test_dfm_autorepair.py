"""Tests for FDM DFM auto-repair strategies (bridge downgrade, plug relief, wall thickening)."""

from __future__ import annotations

import copy
from pathlib import Path

from eprj3_enclosure.config import EnclosureConfig
from eprj3_enclosure.generator import generate_enclosure_artifacts
from eprj3_enclosure.parser import parse_project

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def test_dfm_auto_downgrade_wide_enclosed_bridge_to_open_notch(tmp_path: Path):
    """A wide (>10mm) elevated or bottom-side enclosed port window auto-downgrades to split-line U-notch."""
    geom = parse_project(FIXTURES / "rounded_rect_m3")
    # Inject a wide (14 mm) bottom-side edge connector whose raw Z range [-4.0, 0.3] does NOT cross z_split=1.6
    geom["components"].append({
        "id": "cmp_wide_bot_port",
        "designator": "J_WIDE",
        "device_name": "WIDE-EDGE-CONN",
        "footprint_name": "CONN-EDGE-14MM",
        "category": "connector",
        "header_orientation": None,
        "side": "bottom",
        "x_mm": 30.0,
        "y_mm": 39.0,
        "rotation_deg": 0.0,
        "world_bbox_mm": {"min_x": 23.0, "max_x": 37.0, "min_y": 36.5, "max_y": 40.5, "w_x": 14.0, "w_y": 4.0},
        "facing_edge": "top",
        "facing_detail": "bottom_wide_edge_connector",
        "height": {"height_mm": 3.5, "source": "explicit_test", "estimated_needs_confirmation": False},
    })

    # With auto-downgrade disabled -> stays enclosed_window with medium/high bridge warning
    rep_raw = generate_enclosure_artifacts(
        copy.deepcopy(geom),
        outdir=tmp_path / "no_repair",
        cfg=EnclosureConfig(dfm_auto_downgrade_bridges=False, dfm_port_plug_relief_mm=0.0),
        render_preview=False,
        render_html_preview=False,
    )
    by_des_raw = {c["designator"]: c for c in rep_raw["printability_check"]["bridging_overhang_check"]["cutout_checks"]}
    assert by_des_raw["J_WIDE"]["geometry_type"] == "enclosed_window"
    assert by_des_raw["J_WIDE"]["risk_level"] in ("medium", "high")

    # With auto-downgrade enabled (default) -> becomes open_notch_at_split with zero bridge overhang!
    rep_fixed = generate_enclosure_artifacts(
        copy.deepcopy(geom),
        outdir=tmp_path / "repaired",
        cfg=EnclosureConfig(dfm_auto_downgrade_bridges=True, dfm_bridge_warn_mm=10.0),
        render_preview=False,
        render_html_preview=False,
    )
    assert rep_fixed["digital_verification_pass"] is True
    assert rep_fixed["interferences"]["lower_vs_pcb_mm3"] == 0.0
    assert rep_fixed["interferences"]["upper_vs_pcb_mm3"] == 0.0
    assert rep_fixed["interferences"]["lower_vs_upper_mm3"] == 0.0
    assert rep_fixed["interferences"]["components"] == []

    by_des_fixed = {c["designator"]: c for c in rep_fixed["printability_check"]["bridging_overhang_check"]["cutout_checks"]}
    assert by_des_fixed["J_WIDE"]["geometry_type"] == "open_notch_at_split"
    assert by_des_fixed["J_WIDE"]["needs_support_in_recommended_orientation"] is False

    strategies = [r["strategy"] for r in rep_fixed["dfm_auto_repairs"]]
    assert "downgrade_bridge_to_open_notch" in strategies
    assert "port_plug_clearance_relief" in strategies

    md = (tmp_path / "repaired" / "assembly_report.md").read_text(encoding="utf-8")
    assert "downgrade_bridge_to_open_notch" in md
    assert "port_plug_clearance_relief" in md


def test_dfm_auto_thicken_walls_fixes_thin_wall_config(tmp_path: Path):
    geom = parse_project(FIXTURES / "rounded_rect_m3")
    cfg = EnclosureConfig(
        wall_thickness_mm=0.8,
        top_bottom_thickness_mm=0.9,
        corner_fillet_mm=0.8,
        dfm_auto_thicken_walls=True,
        dfm_min_wall_mm=1.2,
    )
    report = generate_enclosure_artifacts(
        geom,
        outdir=tmp_path / "thickened",
        cfg=cfg,
        render_preview=False,
        render_html_preview=False,
    )
    assert report["digital_verification_pass"] is True
    assert report["expected_dims"]["effective_wall_thickness_mm"] == 1.2
    assert report["expected_dims"]["effective_top_bottom_thickness_mm"] == 1.2

    wt = report["printability_check"]["min_wall_thickness_check"]
    assert wt["pass"] is True
    assert wt["measured_min_wall_mm"] >= 1.2
    assert wt["warnings"] == []

    wall_repairs = [r for r in report["dfm_auto_repairs"] if r["strategy"] == "auto_thicken_wall"]
    assert len(wall_repairs) == 2
