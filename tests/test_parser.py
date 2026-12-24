"""Unit and fixture tests for offline .eprj3 / .epro2 parser."""

from __future__ import annotations

from pathlib import Path

from eprj3_enclosure.parser import analyze_outline, extract_poly_points_mm, parse_project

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
