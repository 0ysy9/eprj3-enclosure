"""Unit tests for FDM 3D printability DFM digital check (printability_check)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eprj3_enclosure.config import EnclosureConfig
from eprj3_enclosure.generator import generate_enclosure_artifacts
from eprj3_enclosure.parser import parse_project

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def test_printability_check_normal_walls_and_wide_cutout(tmp_path: Path):
    geom = json.loads((FIXTURES / "derived" / "ch32h417_board_geometry.json").read_text(encoding="utf-8"))
    report = generate_enclosure_artifacts(
        geom,
        outdir=tmp_path / "ch32",
        render_preview=False,
        render_html_preview=False,
    )

    pc = report["printability_check"]
    assert pc["verification_mode"] == "digital_only"
    assert pc["nozzle_diameter_mm"] == 0.4

    # Min wall thickness: outer wall 2.0 mm, snap-clip pocket remaining wall 1.3 mm >= 1.2 mm -> pass
    wt = pc["min_wall_thickness_check"]
    assert wt["recommended_min_wall_mm"] == 1.2
    assert wt["measured_min_wall_mm"] == 1.3
    by_feat = {f["feature"]: f["thickness_mm"] for f in wt["features"]}
    assert by_feat["outer_side_wall"] == 2.0
    assert by_feat["snap_clip_left_pocket_remaining_wall"] == 1.3
    assert wt["pass"] is True
    assert wt["warnings"] == []

    # Bridging/overhang check: CN1 (27.81mm), USB1 (11.58mm), and bottom circular LED1 window
    bo = pc["bridging_overhang_check"]
    by_des = {item["designator"]: item for item in bo["cutout_checks"]}
    assert "CN1" in by_des
    assert by_des["CN1"]["span_mm"] > 20.0
    assert by_des["CN1"]["geometry_type"] == "open_notch_at_split"
    assert "USB1" in by_des
    assert by_des["USB1"]["span_mm"] > 10.0
    assert "LED1" in by_des
    assert by_des["LED1"]["cutout_type"] == "bottom_window_circle"
    assert by_des["LED1"]["span_mm"] == 2.6

    # Volume & mass check: must match exact watertight trimesh volume * 1.24 g/cm3 + 20% infill slicer approx
    vb = pc["volume_and_bbox_check"]
    total_cm3 = report["meshes"]["bottom_shell"]["volume_cm3"] + report["meshes"]["top_shell"]["volume_cm3"]
    assert abs(vb["total_volume_cm3"] - total_cm3) <= 0.01
    assert abs(vb["solid_mass_upper_bound_g"] - total_cm3 * 1.24) <= 0.05
    assert 0.0 < vb["estimated_mass_20pct_infill_g"] <= vb["solid_mass_upper_bound_g"]
    assert vb["bbox_check_pass"] is True
    assert vb["fits_common_256mm_bed"] is True

    # Real trimesh >45 deg overhang comparison: inverted 180 deg dramatically cuts top-shell overhang vs upright
    mo = pc["mesh_overhang_check"]
    assert mo is not None
    assert mo["threshold_deg"] == 45.0
    assert mo["recommended_top_orientation"] == "inverted_180"
    assert mo["top_shell_upright"]["overhang_area_mm2"] > mo["top_shell_inverted_180"]["overhang_area_mm2"]
    assert mo["top_overhang_area_reduction_pct"] > 50.0

    # Markdown report must contain the printability section, real overhang stats, and digital-only phrasing
    md = (tmp_path / "ch32" / "assembly_report.md").read_text(encoding="utf-8")
    assert "FDM 3D 打印可制造性（DFM）数字体检" in md
    assert "真实网格 >45° 悬垂分析" in md
    assert "20% 填充切片近似" in md
    assert "未进行实物 3D 打印" in md


def test_printability_check_thin_wall_triggers_warning(tmp_path: Path):
    geom = parse_project(FIXTURES / "rounded_rect_m3")
    cfg = EnclosureConfig(wall_thickness_mm=0.9, top_bottom_thickness_mm=1.0, corner_fillet_mm=0.8)
    report = generate_enclosure_artifacts(
        geom,
        outdir=tmp_path / "thin",
        cfg=cfg,
        render_preview=False,
        render_html_preview=False,
    )

    wt = report["printability_check"]["min_wall_thickness_check"]
    assert wt["measured_min_wall_mm"] == 0.9
    assert wt["pass"] is False
    assert len(wt["warnings"]) >= 2  # both side wall (0.9mm) and top/bottom plate (1.0mm) < 1.2mm


def test_config_validation_dynamic_density_circle_window_and_skipped_brep(tmp_path: Path):
    # Positive thickness override guard
    with pytest.raises(ValueError, match="board_thickness_override_mm must be > 0"):
        EnclosureConfig(board_thickness_override_mm=0.0)
    with pytest.raises(ValueError, match="board_thickness_override_mm must be > 0"):
        EnclosureConfig(board_thickness_override_mm=-1.6)

    # Custom filament density + top circular LED window + skipped component tracking
    geom = parse_project(FIXTURES / "rounded_rect_m3")
    geom["components"].append({
        "id": "no_bbox_01",
        "designator": "TP99",
        "category": "unknown",
        "side": "top",
        "x_mm": 30.0,
        "y_mm": 20.0,
        "rotation_deg": 0.0,
        "world_bbox_mm": None,
        "facing_edge": None,
        "height": {"height_mm": 1.0, "source": "category_default:unknown", "estimated_needs_confirmation": True},
    })
    cfg = EnclosureConfig(pla_density_g_per_cm3=1.27, board_thickness_override_mm=2.0)
    report = generate_enclosure_artifacts(
        geom,
        outdir=tmp_path / "custom",
        cfg=cfg,
        render_preview=False,
        render_html_preview=False,
    )

    # Top circular window LED1 included in cutout_checks
    by_des = {item["designator"]: item for item in report["printability_check"]["bridging_overhang_check"]["cutout_checks"]}
    assert "LED1" in by_des
    assert by_des["LED1"]["cutout_type"] == "top_window_circle"

    # Skipped B-Rep component tracked transparently
    inter = report["interferences"]
    assert inter["checked_component_count"] == 4
    assert inter["skipped_component_count"] == 1
    assert inter["skipped_components"] == [{"designator": "TP99", "reason": "missing_world_bbox_mm"}]

    # Dynamic density appears in Markdown header (1.27 g/cm³, not hardcoded 1.24)
    md = (tmp_path / "custom" / "assembly_report.md").read_text(encoding="utf-8")
    assert "1.27 g/cm³" in md
    assert "跳过无包络/零高度器件数：`1`" in md
