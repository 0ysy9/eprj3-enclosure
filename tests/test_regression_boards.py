"""Multi-board regression benchmarks covering double-sided SMD, tall electrolytic/battery, and side slide switch boards."""

from __future__ import annotations

from pathlib import Path

from eprj3_enclosure.config import EnclosureConfig
from eprj3_enclosure.generator import generate_enclosure_artifacts
from eprj3_enclosure.parser import parse_project

ROOT = Path(__file__).resolve().parent.parent
REGRESSION = ROOT / "fixtures" / "regression"


def test_regression_double_sided_sensor_board(tmp_path: Path):
    """Double-sided 45x30mm R=2mm board with M2.5 preset, 5.2mm bottom module, bottom LED, and wide bottom port."""
    geom = parse_project(REGRESSION / "double_sided_sensor")
    assert geom["board"]["shape"] == "rounded_rectangle"
    assert abs(geom["board"]["width_mm"] - 45.0) < 0.05
    assert abs(geom["board"]["height_mm"] - 30.0) < 0.05
    assert abs(geom["board"]["thickness_mm"] - 1.6) < 0.01
    assert geom["board"]["thickness_unit_detected"] == "0.1mm_schema"
    assert len(geom["mounting_holes"]) == 4

    by_des = {c["designator"]: c for c in geom["components"]}
    assert by_des["U2"]["side"] == "bottom"
    assert by_des["U2"]["height"]["height_mm"] == 5.2
    assert by_des["LED2"]["side"] == "bottom"
    assert by_des["J2"]["side"] == "bottom"
    assert by_des["J2"]["facing_edge"] == "top"

    report = generate_enclosure_artifacts(
        geom,
        outdir=tmp_path / "double_sided",
        cfg=EnclosureConfig(fastener_preset="M2.5"),
        render_preview=False,
        render_html_preview=False,
    )
    assert report["digital_verification_pass"] is True
    assert report["retention"]["fastener_preset"] == "M2.5"
    # Bottom inner clearance must auto-expand for 5.2mm bottom sensor (+1.0mm margin = 6.2mm)
    assert report["expected_dims"]["inner_bottom_clearance_mm"] >= 6.2
    assert report["interferences"]["lower_vs_pcb_mm3"] == 0.0
    assert report["interferences"]["upper_vs_pcb_mm3"] == 0.0
    assert report["interferences"]["lower_vs_upper_mm3"] == 0.0
    assert report["interferences"]["components"] == []

    cut_by_des = {c["designator"]: c for c in report["cutouts"]}
    assert cut_by_des["LED1"]["type"] == "top_window_circle"
    assert cut_by_des["LED2"]["type"] == "bottom_window_circle"
    assert cut_by_des["J1"]["type"] == "side_wall_left"
    assert cut_by_des["J2"]["type"] == "side_wall_top"
    assert cut_by_des["J2"]["bridge_downgraded_to_open_notch"] is True


def test_regression_battery_and_tall_electrolytic_board(tmp_path: Path):
    """70x45mm board with 11.5mm vertical electrolytic cap, CR2032 battery holder, and M3 heat-set inserts."""
    geom = parse_project(REGRESSION / "battery_electrolytic_board")
    assert geom["board"]["shape"] == "rectangle"
    assert abs(geom["board"]["width_mm"] - 70.0) < 0.05
    assert abs(geom["board"]["height_mm"] - 45.0) < 0.05

    by_des = {c["designator"]: c for c in geom["components"]}
    assert by_des["C1"]["category"] == "electrolytic_cap"
    assert by_des["C1"]["height"]["height_mm"] == 11.5
    assert by_des["C1"]["height"]["estimated_needs_confirmation"] is False
    assert by_des["BT1"]["category"] == "battery_holder"
    assert by_des["BT1"]["height"]["estimated_needs_confirmation"] is True
    assert by_des["J1"]["facing_edge"] == "right"

    report = generate_enclosure_artifacts(
        geom,
        outdir=tmp_path / "battery_ecap",
        cfg=EnclosureConfig(fastener_preset="M3_heatset"),
        render_preview=False,
        render_html_preview=False,
    )
    assert report["digital_verification_pass"] is True
    assert report["retention"]["fastener_preset"] == "M3_heatset"
    # Top clearance must accommodate 11.5mm electrolytic cap (+2.0mm margin = 13.5mm)
    assert report["expected_dims"]["inner_top_clearance_mm"] >= 13.5
    assert report["interferences"]["components"] == []
    assert any(w["designator"] == "BT1" for w in report["estimated_height_warnings"])


def test_regression_side_slide_switch_holeless_board(tmp_path: Path):
    """50x30mm holeless board with left USB-C, right board-edge slide switch, and top/bottom snap clips."""
    geom = parse_project(REGRESSION / "side_slide_switch_board")
    assert len(geom["mounting_holes"]) == 0

    by_des = {c["designator"]: c for c in geom["components"]}
    assert by_des["SW1"]["category"] == "button"
    assert by_des["SW1"]["facing_edge"] == "right"
    assert by_des["SW1"]["height"]["height_mm"] == 4.5
    assert by_des["SW1"]["height"]["estimated_needs_confirmation"] is False
    assert by_des["J1"]["facing_edge"] == "left"

    report = generate_enclosure_artifacts(
        geom,
        outdir=tmp_path / "slide_switch",
        render_preview=False,
        render_html_preview=False,
    )
    assert report["digital_verification_pass"] is True
    assert report["retention"]["mode"] == "snap_ledge"
    # Left & right walls carry J1 and SW1 -> snap clips automatically switch to top & bottom walls!
    clip_walls = {c["wall"] for c in report["retention"]["snap_clips"]}
    assert clip_walls == {"bottom", "top"}
    assert report["interferences"]["lower_vs_pcb_mm3"] == 0.0
    assert report["interferences"]["upper_vs_pcb_mm3"] == 0.0
    assert report["interferences"]["lower_vs_upper_mm3"] == 0.0
    assert report["interferences"]["components"] == []

    cut_by_des = {c["designator"]: c for c in report["cutouts"]}
    assert cut_by_des["J1"]["type"] == "side_wall_left"
    assert cut_by_des["SW1"]["type"] == "side_wall_right"
    assert cut_by_des["LED1"]["type"] == "top_window_circle"
