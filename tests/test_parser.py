"""Unit and fixture tests for offline .eprj3 / .epro2 parser."""

from __future__ import annotations

from pathlib import Path

from eprj3_enclosure.parser import (
    analyze_outline,
    extract_poly_points_mm,
    parse_project,
    resolve_board_thickness_mm,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def test_parse_rounded_rect_m3_fixture():
    geom = parse_project(FIXTURES / "rounded_rect_m3")
    board = geom["board"]
    assert board["supported"] is True
    assert board["shape"] == "rounded_rectangle"
    assert abs(board["corner_radius_mm"] - 3.0) < 0.01
    assert abs(board["width_mm"] - 60.0) < 0.01
    assert abs(board["height_mm"] - 40.0) < 0.01
    assert abs(board["thickness_mm"] - 1.6) < 0.01
    assert board["thickness_unit_detected"] == "0.1mm_schema"
    assert len(geom["mounting_holes"]) == 4

    by_des = {c["designator"]: c for c in geom["components"]}
    assert by_des["J1"]["category"] == "usb_c"
    assert by_des["J1"]["facing_edge"] == "left"
    assert by_des["J1"]["height"]["estimated_needs_confirmation"] is True

    assert by_des["SW1"]["category"] == "button"
    assert by_des["SW1"]["height"]["height_mm"] == 1.5
    assert by_des["SW1"]["height"]["estimated_needs_confirmation"] is False

    assert by_des["LED1"]["category"] == "led"
    assert by_des["LED1"]["height"]["height_mm"] == 0.6
    assert by_des["LED1"]["height"]["estimated_needs_confirmation"] is False

    assert by_des["H1"]["category"] == "header"
    assert by_des["H1"]["header_orientation"] == "vertical"
    assert by_des["H1"]["height"]["estimated_needs_confirmation"] is True


def test_parse_rounded_rect_arc_polyline():
    # 50x30 mm rectangle with 4x 90-degree R=2.5mm corner arcs (in mil)
    mm = 1.0 / 0.0254
    r = 2.5
    w, h = 50.0, 30.0
    path = [
        r * mm, 0.0,
        "L", (w - r) * mm, 0.0,
        "ARC", 90, w * mm, r * mm,
        "L", w * mm, (h - r) * mm,
        "ARC", 90, (w - r) * mm, h * mm,
        "L", r * mm, h * mm,
        "ARC", 90, 0.0, (h - r) * mm,
        "L", 0.0, r * mm,
        "ARC", 90, r * mm, 0.0,
    ]
    pts, meta = extract_poly_points_mm(path)
    info = analyze_outline(pts, meta)
    assert info["supported"] is True
    assert info["shape"] == "rounded_rectangle"
    assert abs(info["corner_radius_mm"] - 2.5) < 0.05
    assert abs(info["width_mm"] - 50.0) < 0.05
    assert abs(info["height_mm"] - 30.0) < 0.05


def test_resolve_board_thickness_dual_unit_schema_and_client_mil():
    # 1. Official TLayerPhys schema (0.1 mm disk unit): 16.0 -> 1.6 mm
    r_single = resolve_board_thickness_mm([
        ({"id": ["LAYER_PHYS", 361]}, {"material": "FR4", "thickness": 16.0}),
    ])
    assert r_single["thickness_unit_detected"] == "0.1mm_schema"
    assert abs(r_single["thickness_mm"] - 1.6) < 1e-4

    # 2. Official TLayerPhys multi-layer example (0.1 mm): 0.35 + 15.1 + 0.35 + 0.1 + 0.1 = 16.0 -> 1.6 mm
    r_multi_01mm = resolve_board_thickness_mm([
        ({"id": '["LAYER_PHYS",5]'}, {"material": "", "thickness": 0.1}),
        ({"id": '["LAYER_PHYS",1]'}, {"material": "Cu", "thickness": 0.35}),
        ({"id": '["LAYER_PHYS",361]'}, {"material": "FR4", "thickness": 15.1}),
        ({"id": '["LAYER_PHYS",2]'}, {"material": "Cu", "thickness": 0.35}),
        ({"id": '["LAYER_PHYS",6]'}, {"material": "", "thickness": 0.1}),
    ])
    assert r_multi_01mm["thickness_unit_detected"] == "0.1mm_schema"
    assert abs(r_multi_01mm["thickness_mm"] - 1.6) < 1e-4

    # 3. Thin 0.8 mm board in official 0.1 mm schema
    r_thin = resolve_board_thickness_mm([
        ({"id": '["LAYER_PHYS",1]'}, {"material": "Cu", "thickness": 0.35}),
        ({"id": '["LAYER_PHYS",361]'}, {"material": "FR4", "thickness": 7.3}),
        ({"id": '["LAYER_PHYS",2]'}, {"material": "Cu", "thickness": 0.35}),
    ])
    assert r_thin["thickness_unit_detected"] == "0.1mm_schema"
    assert abs(r_thin["thickness_mm"] - 0.8) < 1e-4

    # 4. Real JLCEDA Pro client mil format (eprj3-example stackup = 62.994 mil -> 1.600 mm)
    r_mil = resolve_board_thickness_mm([
        ({"id": '["LAYER_PHYS",5]'}, {"material": "", "thickness": 0.394}),
        ({"id": '["LAYER_PHYS",1]'}, {"material": None, "thickness": 1.379}),
        ({"id": '["LAYER_PHYS",361]'}, {"material": "FR4", "thickness": 59.449}),
        ({"id": '["LAYER_PHYS",2]'}, {"material": None, "thickness": 1.378}),
        ({"id": '["LAYER_PHYS",6]'}, {"material": "", "thickness": 0.394}),
    ])
    assert r_mil["thickness_unit_detected"] == "mil_legacy"
    assert abs(r_mil["thickness_mm"] - 1.6) < 0.001

    # 5. Thin 0.55 mm board in mil with explicit "mil" material text (21.65 mil -> 0.55 mm, NOT 2.165 mm)
    r_thin_mil_hint = resolve_board_thickness_mm([
        ({"id": '["LAYER_PHYS",361]'}, {"material": "FR4 21.6mil", "thickness": 21.65}),
    ])
    assert r_thin_mil_hint["thickness_unit_detected"] == "mil_legacy"
    assert abs(r_thin_mil_hint["thickness_mm"] - 0.5499) < 0.002

    # 6. Thick 3.0 mm & 3.2 mm single-FR4 boards in official 0.1 mm schema (no copper records)
    r_thick_30 = resolve_board_thickness_mm([
        ({"id": '["LAYER_PHYS",361]'}, {"material": "FR4", "thickness": 30.0}),
    ])
    assert r_thick_30["thickness_unit_detected"] == "0.1mm_schema"
    assert abs(r_thick_30["thickness_mm"] - 3.0) < 1e-4

    r_thick_32 = resolve_board_thickness_mm([
        ({"id": '["LAYER_PHYS",361]'}, {"material": "FR4", "thickness": 32.0}),
    ])
    assert r_thick_32["thickness_unit_detected"] == "0.1mm_schema"
    assert abs(r_thick_32["thickness_mm"] - 3.2) < 1e-4

    # 7. Real 0.8 mm thin board in mil with 1oz copper layers (31.456 mil -> 0.799 mm)
    r_thin_mil_cu = resolve_board_thickness_mm([
        ({"id": '["LAYER_PHYS",1]'}, {"material": "1oz", "thickness": 1.378}),
        ({"id": '["LAYER_PHYS",361]'}, {"material": "FR4", "thickness": 28.7}),
        ({"id": '["LAYER_PHYS",2]'}, {"material": "1oz", "thickness": 1.378}),
    ])
    assert r_thin_mil_cu["thickness_unit_detected"] == "mil_legacy"
    assert abs(r_thin_mil_cu["thickness_mm"] - 0.799) < 0.002

    # 8. Dirty non-numeric thickness values must be skipped safely without raising
    r_dirty = resolve_board_thickness_mm([
        ({"id": '["LAYER_PHYS",1]'}, {"material": "Cu", "thickness": "N/A"}),
        ({"id": '["LAYER_PHYS",2]'}, {"material": "Cu", "thickness": {"bad": 1}}),
        ({"id": '["LAYER_PHYS",361]'}, {"material": "FR4", "thickness": 16.0}),
    ])
    assert r_dirty["thickness_unit_detected"] == "0.1mm_schema"
    assert abs(r_dirty["thickness_mm"] - 1.6) < 1e-4

    # 9. Empty LAYER_PHYS falls back to 1.6 mm estimated
    r_empty = resolve_board_thickness_mm([])
    assert r_empty["thickness_unit_detected"] == "default_fallback"
    assert r_empty["thickness_estimated"] is True
    assert r_empty["thickness_mm"] == 1.6


def test_parse_non_rectangular_lshape_rejected():
    geom = parse_project(FIXTURES / "non_rect_lshape")
    board = geom["board"]
    assert board["supported"] is False
    assert board["shape"] == "non_rectangular_polygon"
    assert "Non-rectangular" in (board["reason"] or "")


def test_parse_downloaded_real_projects_if_present():
    ch32 = FIXTURES / "downloaded" / "ch32h417" / "ch32h417_logic_analyzer.epro2"
    if ch32.exists():
        geom = parse_project(ch32)
        assert geom["board"]["supported"] is True
        assert abs(geom["board"]["width_mm"] - 33.3756) < 0.02
        assert geom["summary"]["component_count"] == 90
        assert geom["summary"]["mounting_hole_count"] == 0
        assert geom["summary"]["rejected_hole_count"] == 1
        by_des = {c["designator"]: c for c in geom["components"]}
        assert by_des["USB1"]["category"] == "usb_c"
        assert by_des["USB1"]["facing_edge"] == "bottom"
        assert by_des["U1"]["category"] == "ic"

    ex = FIXTURES / "downloaded" / "eprj3-example"
    if ex.exists():
        geom = parse_project(ex)
        assert geom["board"]["supported"] is True
        assert abs(geom["board"]["width_mm"] - 37.465) < 0.02
        assert abs(geom["board"]["height_mm"] - 23.876) < 0.02
        assert geom["summary"]["component_count"] == 12
