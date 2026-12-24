"""Unit tests for FDM 3D printability DFM digital check (printability_check)."""

from __future__ import annotations

import json
from pathlib import Path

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

    # Min wall thickness: default 2.0 mm >= 1.2 mm -> pass
    wt = pc["min_wall_thickness_check"]
    assert wt["recommended_min_wall_mm"] == 1.2
    assert wt["measured_min_wall_mm"] == 2.0
    assert wt["pass"] is True
    assert wt["warnings"] == []

    # Bridging/overhang check: CN1 (27.81mm) and USB1 (11.58mm) must be analyzed from real cutout spans
    bo = pc["bridging_overhang_check"]
    by_des = {item["designator"]: item for item in bo["cutout_checks"]}
    assert "CN1" in by_des
    assert by_des["CN1"]["span_mm"] > 20.0
    assert by_des["CN1"]["geometry_type"] == "open_notch_at_split"
    assert "USB1" in by_des
    assert by_des["USB1"]["span_mm"] > 10.0

    # Volume & mass check: must match exact watertight trimesh volume * 1.24 g/cm3
    vb = pc["volume_and_bbox_check"]
    total_cm3 = report["meshes"]["bottom_shell"]["volume_cm3"] + report["meshes"]["top_shell"]["volume_cm3"]
    assert abs(vb["total_volume_cm3"] - total_cm3) <= 0.01
    assert abs(vb["solid_mass_upper_bound_g"] - total_cm3 * 1.24) <= 0.05
    assert vb["bbox_check_pass"] is True
    assert vb["fits_common_256mm_bed"] is True

    # Markdown report must contain the printability section and digital-only phrasing
    md = (tmp_path / "ch32" / "assembly_report.md").read_text(encoding="utf-8")
    assert "FDM 3D 打印可制造性（DFM）数字体检" in md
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
