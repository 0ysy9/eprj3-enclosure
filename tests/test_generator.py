"""Integration and digital-verification tests for CadQuery enclosure generator."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eprj3_enclosure.config import EnclosureConfig, UnsupportedBoardError
from eprj3_enclosure.generator import generate_enclosure_artifacts
from eprj3_enclosure.parser import parse_project

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
CONFIGS = ROOT / "configs"


def test_case1_ch32h417_default_and_header_slot_mode(tmp_path: Path):
    geom = json.loads((FIXTURES / "derived" / "ch32h417_board_geometry.json").read_text(encoding="utf-8"))

    # Default closed-top mode: must pass digital verification & emit vertical header top-slot hint
    report_closed = generate_enclosure_artifacts(geom, outdir=tmp_path / "closed", render_preview=False)
    assert report_closed["digital_verification_pass"] is True
    assert report_closed["verification_mode"] == "digital_only"
    assert report_closed["meshes"]["bottom_shell"]["is_watertight"] is True
    assert report_closed["meshes"]["top_shell"]["is_watertight"] is True
    assert report_closed["meshes"]["bottom_shell"]["max_dim_error_mm"] <= 0.05
    assert report_closed["meshes"]["top_shell"]["max_dim_error_mm"] <= 0.05
    assert report_closed["interferences"]["lower_vs_pcb_mm3"] == 0.0
    assert report_closed["interferences"]["upper_vs_pcb_mm3"] == 0.0
    assert report_closed["interferences"]["lower_vs_upper_mm3"] == 0.0
    assert report_closed["interferences"]["components"] == []
    assert len(report_closed["header_slot_suggestions"]) == 1
    assert report_closed["header_slot_suggestions"][0]["potential_height_reduction_mm"] > 0

    # Header-slot + vents + height-override config mode
    cfg = EnclosureConfig.from_file(CONFIGS / "ch32h417_header_slots.json")
    report_slotted = generate_enclosure_artifacts(geom, outdir=tmp_path / "slotted", cfg=cfg, render_preview=True)
    assert report_slotted["digital_verification_pass"] is True
    assert report_slotted["expected_dims"]["assembled_total_z_mm"] < report_closed["expected_dims"]["assembled_total_z_mm"]
    slot_cutouts = [c for c in report_slotted["cutouts"] if c["type"] == "top_header_slot"]
    assert len(slot_cutouts) >= 2
    assert (tmp_path / "slotted" / "preview.png").exists()
    assert (tmp_path / "slotted" / "assembly_report.md").exists()


def test_case2_official_eprj3_example(tmp_path: Path):
    geom = json.loads((FIXTURES / "derived" / "eprj3_example_board_geometry.json").read_text(encoding="utf-8"))
    report = generate_enclosure_artifacts(geom, outdir=tmp_path / "example", render_preview=False)
    assert report["digital_verification_pass"] is True
    assert report["retention"]["mode"] == "snap_ledge"
    assert len(report["retention"]["snap_clips"]) == 2
    assert report["meshes"]["bottom_shell"]["is_watertight"] is True
    assert report["meshes"]["top_shell"]["is_watertight"] is True
    assert report["meshes"]["bottom_shell"]["measured_extents_mm"] == [42.465, 28.876, 6.6]
    assert report["meshes"]["top_shell"]["dim_check_pass"] is True
    assert (tmp_path / "example" / "bottom_shell.step").stat().st_size > 1000
    assert (tmp_path / "example" / "top_shell.step").stat().st_size > 1000


def test_case3_non_rectangular_outline_raises_clear_error(tmp_path: Path):
    geom = parse_project(FIXTURES / "non_rect_lshape")
    with pytest.raises(UnsupportedBoardError, match="Non-rectangular"):
        generate_enclosure_artifacts(geom, outdir=tmp_path / "should_fail", render_preview=False)


def test_rounded_rect_m3_with_bosses_cutouts_and_vents(tmp_path: Path):
    geom = parse_project(FIXTURES / "rounded_rect_m3")
    cfg = EnclosureConfig(enable_header_top_slots=True, enable_vents=True, height_overrides_mm={"J1": 3.26})
    report = generate_enclosure_artifacts(geom, outdir=tmp_path / "rounded", cfg=cfg, render_preview=True)
    assert report["digital_verification_pass"] is True
    assert report["expected_dims"]["board_shape"] == "rounded_rectangle"
    assert report["expected_dims"]["board_corner_radius_mm"] == 3.0
    assert len(report["bosses"]) == 4
    cutout_types = {c["designator"]: c["type"] for c in report["cutouts"]}
    assert cutout_types["J1"] == "side_wall_left"
    assert cutout_types["SW1"] == "top_window_rect"
    assert cutout_types["LED1"] == "top_window_circle"
    assert cutout_types["H1"] == "top_header_slot"
    assert report["vents_added"] >= 1
    assert report["interferences"]["components"] == []
