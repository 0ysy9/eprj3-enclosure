"""Tests for optional --pcb-step real STEP height extraction and true B-Rep surface interference check."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import cadquery as cq

from eprj3_enclosure.config import EnclosureConfig
from eprj3_enclosure.generator import _make_rect_prism, generate_enclosure_artifacts
from eprj3_enclosure.parser import parse_project

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def _build_synthetic_pcb_step(geom: dict, step_path: Path, header_real_h: float = 11.2, usbc_real_h: float = 3.4) -> Path:
    """Export a realistic multi-solid PCB assembly STEP matching rounded_rect_m3 with custom real Z heights."""
    board = geom["board"]
    bx0, by0 = float(board["min_x_mm"]), float(board["min_y_mm"])
    bw, bh = float(board["width_mm"]), float(board["height_mm"])
    pcb_t = float(board["thickness_mm"])
    board_r = float(board["corner_radius_mm"])

    # Deliberately offset STEP origin by (+15, -8, +2) to verify automatic board-solid alignment!
    ox, oy, oz = 15.0, -8.0, 2.0

    pcb = _make_rect_prism(bw / 2.0, bh / 2.0, bw, bh, 0.0, pcb_t, board_r)
    for mh in geom["mounting_holes"]:
        hx, hy = float(mh["x_mm"]) - bx0, float(mh["y_mm"]) - by0
        pcb = pcb.cut(
            cq.Workplane("XY").workplane(offset=-0.5).center(hx, hy).circle(float(mh["drill_diameter_mm"]) / 2.0).extrude(pcb_t + 1.0)
        )

    solids = [pcb.val()]
    real_heights = {"J1": usbc_real_h, "SW1": 1.5, "LED1": 0.6, "H1": header_real_h}
    for c in geom["components"]:
        bb = c.get("world_bbox_mm")
        if not bb or c["designator"] not in real_heights:
            continue
        x0, y0 = float(bb["min_x"]) - bx0, float(bb["min_y"]) - by0
        x1, y1 = float(bb["max_x"]) - bx0, float(bb["max_y"]) - by0
        h_mm = real_heights[c["designator"]]
        comp_solid = _make_rect_prism((x0 + x1) / 2.0, (y0 + y1) / 2.0, max(x1 - x0, 0.5), max(y1 - y0, 0.5), pcb_t, h_mm).val()
        solids.append(comp_solid)

    shifted = [s.translate(cq.Vector(ox, oy, oz)) for s in solids]
    compound = cq.Compound.makeCompound(shifted)
    cq.exporters.export(compound, str(step_path))
    return step_path


def test_pcb_step_height_backfill_and_zero_brep_interference(tmp_path: Path):
    """Real STEP height (H1=11.2mm > 8.5mm estimate) auto-backfills, clears warnings, and passes true B-Rep check."""
    geom = parse_project(FIXTURES / "rounded_rect_m3")
    step_path = _build_synthetic_pcb_step(geom, tmp_path / "rounded_rect_m3.step", header_real_h=11.2, usbc_real_h=3.4)

    report = generate_enclosure_artifacts(
        geom,
        outdir=tmp_path / "with_step",
        pcb_step_path=step_path,
        render_preview=False,
        render_html_preview=False,
    )
    assert report["digital_verification_pass"] is True

    sv = report["step_verification"]
    assert sv is not None
    assert sv["alignment_mode"] == "matched_board_solid"
    assert sv["solid_count"] == 5  # PCB + J1 + SW1 + LED1 + H1
    assert sv["backfilled_height_overrides_mm"]["H1"] == 11.2
    assert sv["backfilled_height_overrides_mm"]["J1"] == 3.4
    assert sv["step_vs_lower_mm3"] == 0.0
    assert sv["step_vs_upper_mm3"] == 0.0
    assert sv["brep_surface_pass"] is True

    # Because STEP measured all 4 components, zero estimated height warnings remain!
    assert report["estimated_height_warnings"] == []
    # Top inner clearance must accommodate the real 11.2mm header (+2.0mm margin = 13.2mm)
    assert report["expected_dims"]["inner_top_clearance_mm"] >= 13.2

    md = (tmp_path / "with_step" / "assembly_report.md").read_text(encoding="utf-8")
    assert "可选真实 PCB STEP 高度反哺与真曲面 B-Rep 干涉校验" in md


def test_pcb_step_detects_real_collision_when_manual_override_too_short(tmp_path: Path):
    """If a user forces an under-sized manual override, true STEP B-Rep check catches the collision."""
    geom = parse_project(FIXTURES / "rounded_rect_m3")
    step_path = _build_synthetic_pcb_step(geom, tmp_path / "tall_header.step", header_real_h=14.0)

    # User mistakenly overrides H1 to 4.0mm while actual STEP body is 14.0mm tall -> hits upper roof!
    cfg = EnclosureConfig(height_overrides_mm={"H1": 4.0})
    report = generate_enclosure_artifacts(
        geom,
        outdir=tmp_path / "collision_step",
        cfg=cfg,
        pcb_step_path=step_path,
        render_preview=False,
        render_html_preview=False,
    )
    sv = report["step_verification"]
    assert sv["brep_surface_pass"] is False
    assert sv["step_vs_upper_mm3"] > 0.0
    assert report["digital_verification_pass"] is False
    assert "top_component_margin_mm" in report["suggested_config_patch"]["auto_applicable_patch"]


def test_cli_run_with_pcb_step_flag(tmp_path: Path):
    geom = parse_project(FIXTURES / "rounded_rect_m3")
    step_path = _build_synthetic_pcb_step(geom, tmp_path / "cli_board.step", header_real_h=9.8)
    outdir = tmp_path / "cli_step_out"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "eprj3_enclosure.cli",
            "run",
            "-i",
            str(FIXTURES / "rounded_rect_m3"),
            "-o",
            str(outdir),
            "--pcb-step",
            str(step_path),
            "--no-preview",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    rep = json.loads(proc.stdout)
    assert rep["digital_verification_pass"] is True
    assert rep["step_verification"]["brep_surface_pass"] is True
    assert rep["step_verification"]["backfilled_height_overrides_mm"]["H1"] == 9.8
