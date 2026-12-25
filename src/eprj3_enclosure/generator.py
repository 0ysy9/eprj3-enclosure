"""Parametric CadQuery 3D enclosure generator and digital verification layer.

Consumes ONLY board_geometry.json + EnclosureConfig (decoupled from JLCEDA Pro).
Supports rectangular and rounded-rectangular boards, screw bosses, side port
cutouts, top button/LED windows, optional vertical pin-header top slots,
optional cooling vents, STL/STEP export, and B-Rep 3D interference verification.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import cadquery as cq
import trimesh

from .config import EnclosureConfig, UnsupportedBoardError


def _make_rect_prism(
    cx: float,
    cy: float,
    w: float,
    h: float,
    z0: float,
    dz: float,
    corner_r: float = 0.0,
) -> cq.Workplane:
    wp = cq.Workplane("XY").workplane(offset=z0).center(cx, cy).rect(w, h).extrude(dz)
    if corner_r > 0.05:
        safe_r = min(corner_r, min(w, h) / 2.0 - 0.1)
        if safe_r > 0.05:
            wp = wp.edges("|Z").fillet(safe_r)
    return wp


def _intersection_volume(a: cq.Workplane, b: cq.Workplane) -> float:
    inter = a.intersect(b)
    solids = inter.solids().vals()
    return round(sum(float(s.Volume()) for s in solids), 6)


def build_enclosure(geom: dict[str, Any], cfg: EnclosureConfig) -> dict[str, Any]:
    """Build lower & upper shells and run exact B-Rep 3D interference verification."""
    board = geom["board"]
    if not board.get("supported"):
        raise UnsupportedBoardError(
            board.get("reason") or f"Unsupported board outline shape: {board.get('shape')}"
        )

    bx0 = float(board["min_x_mm"])
    by0 = float(board["min_y_mm"])
    bw = float(board["width_mm"])
    bh = float(board["height_mm"])
    pcb_t = float(cfg.board_thickness_override_mm) if cfg.board_thickness_override_mm is not None else float(board["thickness_mm"])
    if pcb_t <= 0.0:
        raise ValueError(f"Resolved PCB thickness must be > 0 mm, got {pcb_t}")
    board_r = max(0.0, float(board.get("corner_radius_mm", 0.0)))

    def norm_xy(x: float, y: float) -> tuple[float, float]:
        return (x - bx0, y - by0)

    # Apply per-component height overrides cleanly
    overrides = cfg.height_overrides_mm or {}
    components: list[dict[str, Any]] = []
    for c in geom.get("components", []):
        c_copy = dict(c)
        h_info = dict(c["height"])
        if c["designator"] in overrides:
            h_info["height_mm"] = float(overrides[c["designator"]])
            h_info["source"] = "user_config_override"
            h_info["estimated_needs_confirmation"] = False
        c_copy["height"] = h_info
        components.append(c_copy)

    # Analyze vertical pin headers for top-slot suggestions
    top_vertical_headers = [
        c for c in components
        if c["category"] == "header"
        and c["side"] == "top"
        and (c.get("header_orientation") or "vertical") == "vertical"
    ]
    non_header_top = [c for c in components if c["side"] == "top" and c not in top_vertical_headers]

    max_all_top_h = max((float(c["height"]["height_mm"]) for c in components if c["side"] == "top"), default=2.0)
    max_non_header_top_h = max((float(c["height"]["height_mm"]) for c in non_header_top), default=2.0)
    max_bot_h = max((float(c["height"]["height_mm"]) for c in components if c["side"] == "bottom"), default=0.0)

    if cfg.enable_header_top_slots and top_vertical_headers:
        effective_top_h = max_non_header_top_h
    else:
        effective_top_h = max_all_top_h

    header_slot_suggestions: list[dict[str, Any]] = []
    if top_vertical_headers:
        tallest_hdr = max(float(c["height"]["height_mm"]) for c in top_vertical_headers)
        saved_mm = round(max(0.0, tallest_hdr - max_non_header_top_h), 3)
        header_slot_suggestions.append({
            "designators": [c["designator"] for c in top_vertical_headers],
            "tallest_header_mm": tallest_hdr,
            "max_other_top_component_mm": max_non_header_top_h,
            "potential_height_reduction_mm": saved_mm,
            "slots_currently_enabled": bool(cfg.enable_header_top_slots),
            "advice": (
                f"检测到 {len(top_vertical_headers)} 个顶面直插排针（{', '.join(c['designator'] for c in top_vertical_headers)}，"
                f"高度 {tallest_hdr:.2f} mm）。"
                + (
                    f"已启用顶面排针开槽，上壳净高按其余器件（{max_non_header_top_h:.2f} mm）计算。"
                    if cfg.enable_header_top_slots
                    else f"当前采用全封闭上壳；如在配置中设置 enable_header_top_slots=true 改为顶部开槽引出排针，外壳总高可降低约 {saved_mm:.2f} mm。"
                )
            ),
        })

    wall = float(cfg.wall_thickness_mm)
    tb = float(cfg.top_bottom_thickness_mm)
    xy_clr = float(cfg.xy_clearance_mm)
    bot_clr = max(float(cfg.min_bottom_clearance_mm), max_bot_h + 1.0)
    top_inner_h = max(4.0, effective_top_h + float(cfg.top_component_margin_mm))

    inner_w = bw + 2.0 * xy_clr
    inner_h = bh + 2.0 * xy_clr
    outer_w = inner_w + 2.0 * wall
    outer_h = inner_h + 2.0 * wall

    cx = bw / 2.0
    cy = bh / 2.0

    # Concentric corner radii for rounded-rectangle PCBs
    inner_r = (board_r + xy_clr) if board_r > 0.05 else 0.0
    outer_r = max(float(cfg.corner_fillet_mm), (inner_r + wall) if inner_r > 0.05 else 0.0)
    outer_r = min(outer_r, min(outer_w, outer_h) / 2.0 - 0.5)

    # Z stack:
    # Z = 0              : PCB bottom face
    # Z = pcb_t          : PCB top face (parting plane)
    # Z = -bot_clr       : Lower inner floor
    # Z = -bot_clr - tb  : Lower outer bottom
    # Z = pcb_t + top_inner_h      : Upper inner ceiling
    # Z = pcb_t + top_inner_h + tb : Upper outer top
    z_bot_outer = -(bot_clr + tb)
    z_bot_inner = -bot_clr
    z_split = pcb_t
    z_top_inner = pcb_t + top_inner_h
    z_top_outer = z_top_inner + tb

    lower_total_h = z_split - z_bot_outer
    upper_total_h = z_top_outer - z_split

    # --- 1. Lower Shell ---
    lower = _make_rect_prism(cx, cy, outer_w, outer_h, z_bot_outer, lower_total_h, outer_r)
    lower_cavity = _make_rect_prism(cx, cy, inner_w, inner_h, z_bot_inner, lower_total_h + 1.0, inner_r)
    lower = lower.cut(lower_cavity)

    # --- 2. Upper Shell ---
    upper = _make_rect_prism(cx, cy, outer_w, outer_h, z_split, upper_total_h, outer_r)
    upper_cavity = _make_rect_prism(cx, cy, inner_w, inner_h, z_split - 0.5, top_inner_h + 0.5, inner_r)
    upper = upper.cut(upper_cavity)

    # --- 3. Mounting Bosses (aligned with mounting holes) ---
    boss_report: list[dict[str, Any]] = []
    top_occupied_xy: list[tuple[float, float, float, float]] = []

    for mh in geom.get("mounting_holes", []):
        hx, hy = norm_xy(float(mh["x_mm"]), float(mh["y_mm"]))
        drill_d = float(mh["drill_diameter_mm"])
        max_r = min(hx + xy_clr, bw - hx + xy_clr, hy + xy_clr, bh - hy + xy_clr)
        eff_od = min(float(cfg.boss_od_mm), max(drill_d + 1.6, 2.0 * max_r - 0.1))

        # Lower standoff pillar (Z = z_bot_inner .. 0.0)
        standoff = (
            cq.Workplane("XY")
            .workplane(offset=z_bot_inner)
            .center(hx, hy)
            .circle(eff_od / 2.0)
            .extrude(bot_clr)
        )
        lower = lower.union(standoff)
        pilot_hole = (
            cq.Workplane("XY")
            .workplane(offset=z_bot_inner + 0.8)
            .center(hx, hy)
            .circle(float(cfg.boss_bottom_hole_d_mm) / 2.0)
            .extrude(bot_clr + 1.0)
        )
        lower = lower.cut(pilot_hole)

        # Upper clamping boss (Z = z_split + 0.1 .. z_top_inner)
        clamp_gap = 0.1
        clamp_h = top_inner_h - clamp_gap
        if clamp_h > 0.5:
            up_boss = (
                cq.Workplane("XY")
                .workplane(offset=z_split + clamp_gap)
                .center(hx, hy)
                .circle(eff_od / 2.0)
                .extrude(clamp_h)
            )
            upper = upper.union(up_boss)
            up_hole = (
                cq.Workplane("XY")
                .workplane(offset=z_split - 0.5)
                .center(hx, hy)
                .circle(float(cfg.boss_top_hole_d_mm) / 2.0)
                .extrude(upper_total_h + 1.0)
            )
            upper = upper.cut(up_hole)
            if cfg.boss_top_cbore_depth_mm > 0 and cfg.boss_top_cbore_d_mm > cfg.boss_top_hole_d_mm:
                cbore = (
                    cq.Workplane("XY")
                    .workplane(offset=z_top_outer - float(cfg.boss_top_cbore_depth_mm))
                    .center(hx, hy)
                    .circle(float(cfg.boss_top_cbore_d_mm) / 2.0)
                    .extrude(float(cfg.boss_top_cbore_depth_mm) + 0.5)
                )
                upper = upper.cut(cbore)

        r_occ = eff_od / 2.0 + 1.5
        top_occupied_xy.append((hx - r_occ, hy - r_occ, hx + r_occ, hy + r_occ))
        boss_report.append({
            "hole_name": mh["name"],
            "x_mm": round(hx, 4),
            "y_mm": round(hy, 4),
            "pcb_drill_mm": drill_d,
            "boss_od_mm": round(eff_od, 3),
            "lower_standoff_z_range_mm": [round(z_bot_inner, 3), 0.0],
            "upper_boss_z_range_mm": [round(z_split + clamp_gap, 3), round(z_top_inner, 3)],
        })

    # --- 4. Interface Cutouts ---
    cutout_report: list[dict[str, Any]] = []
    p_xy = float(cfg.port_clearance_xy_mm)
    p_zt = float(cfg.port_clearance_z_top_mm)
    p_zb = float(cfg.port_clearance_z_bot_mm)

    for c in components:
        cat = c["category"]
        comp_h = float(c["height"]["height_mm"])
        bb = c.get("world_bbox_mm")
        cx_c, cy_c = norm_xy(float(c["x_mm"]), float(c["y_mm"]))

        # A. Board-edge connector (USB-C, USB, edge connector)
        edge = c.get("facing_edge")
        if cat in ("usb_c", "usb", "connector") and edge and bb:
            w_min_x, w_min_y = norm_xy(bb["min_x"], bb["min_y"])
            w_max_x, w_max_y = norm_xy(bb["max_x"], bb["max_y"])
            cut_z0 = (pcb_t - p_zb) if c["side"] == "top" else (-comp_h - p_zt)
            cut_z1 = (pcb_t + comp_h + p_zt) if c["side"] == "top" else (0.0 + p_zb)
            cut_h = cut_z1 - cut_z0
            wall_span = wall + xy_clr + 4.0

            if edge in ("left", "right"):
                slot_w = (w_max_y - w_min_y) + 2.0 * p_xy
                slot_cy = (w_min_y + w_max_y) / 2.0
                slot_cx = (-xy_clr - wall / 2.0) if edge == "left" else (bw + xy_clr + wall / 2.0)
                cutter = _make_rect_prism(slot_cx, slot_cy, wall_span, slot_w, cut_z0, cut_h)
            else:
                slot_w = (w_max_x - w_min_x) + 2.0 * p_xy
                slot_cx = (w_min_x + w_max_x) / 2.0
                slot_cy = (-xy_clr - wall / 2.0) if edge == "bottom" else (bh + xy_clr + wall / 2.0)
                cutter = _make_rect_prism(slot_cx, slot_cy, slot_w, wall_span, cut_z0, cut_h)

            lower = lower.cut(cutter)
            upper = upper.cut(cutter)
            cutout_report.append({
                "designator": c["designator"],
                "category": cat,
                "type": f"side_wall_{edge}",
                "width_mm": round(slot_w, 3),
                "height_mm": round(cut_h, 3),
                "z_range_mm": [round(cut_z0, 3), round(cut_z1, 3)],
                "height_estimated": c["height"]["estimated_needs_confirmation"],
            })

        # B. Top-side tactile button window
        elif cat == "button" and c["side"] == "top":
            bw_c = (bb["w_x"] if bb else 5.2) + 2.0 * float(cfg.button_window_margin_mm)
            bh_c = (bb["w_y"] if bb else 5.2) + 2.0 * float(cfg.button_window_margin_mm)
            cutter = _make_rect_prism(cx_c, cy_c, bw_c, bh_c, z_top_inner - 0.5, tb + 1.0)
            upper = upper.cut(cutter)
            top_occupied_xy.append((cx_c - bw_c / 2 - 1.5, cy_c - bh_c / 2 - 1.5, cx_c + bw_c / 2 + 1.5, cy_c + bh_c / 2 + 1.5))
            cutout_report.append({
                "designator": c["designator"],
                "category": cat,
                "type": "top_window_rect",
                "center_mm": [round(cx_c, 3), round(cy_c, 3)],
                "size_mm": [round(bw_c, 3), round(bh_c, 3)],
                "height_estimated": c["height"]["estimated_needs_confirmation"],
            })

        # C. LED light window
        elif cat == "led":
            led_d = float(cfg.led_window_diameter_mm)
            if c["side"] == "top":
                cutter = (
                    cq.Workplane("XY")
                    .workplane(offset=z_top_inner - 0.5)
                    .center(cx_c, cy_c)
                    .circle(led_d / 2.0)
                    .extrude(tb + 1.0)
                )
                upper = upper.cut(cutter)
                top_occupied_xy.append((cx_c - led_d, cy_c - led_d, cx_c + led_d, cy_c + led_d))
                wtype = "top_window_circle"
            else:
                cutter = (
                    cq.Workplane("XY")
                    .workplane(offset=z_bot_outer - 0.5)
                    .center(cx_c, cy_c)
                    .circle(led_d / 2.0)
                    .extrude(tb + 1.0)
                )
                lower = lower.cut(cutter)
                wtype = "bottom_window_circle"
            cutout_report.append({
                "designator": c["designator"],
                "category": cat,
                "type": wtype,
                "center_mm": [round(cx_c, 3), round(cy_c, 3)],
                "diameter_mm": led_d,
                "height_estimated": c["height"]["estimated_needs_confirmation"],
            })

        # D. Optional vertical pin-header top slot
        elif cat == "header" and cfg.enable_header_top_slots and c in top_vertical_headers and bb:
            w_min_x, w_min_y = norm_xy(bb["min_x"], bb["min_y"])
            w_max_x, w_max_y = norm_xy(bb["max_x"], bb["max_y"])
            sw = (w_max_x - w_min_x) + 2.0 * float(cfg.header_slot_margin_mm)
            sh = (w_max_y - w_min_y) + 2.0 * float(cfg.header_slot_margin_mm)
            scx = (w_min_x + w_max_x) / 2.0
            scy = (w_min_y + w_max_y) / 2.0
            cutter = _make_rect_prism(scx, scy, sw, sh, z_top_inner - 0.5, tb + 1.0)
            upper = upper.cut(cutter)
            top_occupied_xy.append((scx - sw / 2 - 1.5, scy - sh / 2 - 1.5, scx + sw / 2 + 1.5, scy + sh / 2 + 1.5))
            cutout_report.append({
                "designator": c["designator"],
                "category": cat,
                "type": "top_header_slot",
                "center_mm": [round(scx, 3), round(scy, 3)],
                "size_mm": [round(sw, 3), round(sh, 3)],
                "height_estimated": c["height"]["estimated_needs_confirmation"],
            })

    # --- 5. Optional Cooling Vents on Top Face ---
    vents_added = 0
    if cfg.enable_vents:
        v_len = min(float(cfg.vent_slot_length_mm), bw * 0.4)
        v_w = float(cfg.vent_slot_width_mm)
        v_pitch = float(cfg.vent_slot_pitch_mm)
        v_count = int(cfg.vent_slot_count)
        start_y = cy - (v_count - 1) * v_pitch / 2.0

        def overlaps_occupied(x0: float, y0: float, x1: float, y1: float) -> bool:
            for ox0, oy0, ox1, oy1 in top_occupied_xy:
                if x0 < ox1 and x1 > ox0 and y0 < oy1 and y1 > oy0:
                    return True
            return False

        for k in range(v_count):
            vy = start_y + k * v_pitch
            if (
                cx - v_len / 2 > 3.0
                and cx + v_len / 2 < bw - 3.0
                and vy - v_w / 2 > 3.0
                and vy + v_w / 2 < bh - 3.0
                and not overlaps_occupied(cx - v_len / 2, vy - v_w / 2, cx + v_len / 2, vy + v_w / 2)
            ):
                vent = _make_rect_prism(cx, vy, v_len, v_w, z_top_inner - 0.5, tb + 1.0, corner_r=v_w / 2.0 - 0.05)
                upper = upper.cut(vent)
                vents_added += 1

    # --- 6. Exact B-Rep 3D Interference Check ---
    pcb_solid = _make_rect_prism(cx, cy, bw, bh, 0.0, pcb_t, board_r)
    for mh in geom.get("mounting_holes", []):
        hx, hy = norm_xy(float(mh["x_mm"]), float(mh["y_mm"]))
        pcb_solid = pcb_solid.cut(
            cq.Workplane("XY")
            .workplane(offset=-0.5)
            .center(hx, hy)
            .circle(float(mh["drill_diameter_mm"]) / 2.0)
            .extrude(pcb_t + 1.0)
        )

    checked_comp_count = 0
    skipped_components: list[dict[str, str]] = []
    interferences: dict[str, Any] = {
        "lower_vs_pcb_mm3": _intersection_volume(lower, pcb_solid),
        "upper_vs_pcb_mm3": _intersection_volume(upper, pcb_solid),
        "lower_vs_upper_mm3": _intersection_volume(lower, upper),
        "checked_component_count": 0,
        "skipped_component_count": 0,
        "skipped_components": skipped_components,
        "components": [],
    }

    for c in components:
        if c["category"] == "mounting_hole":
            continue
        bb = c.get("world_bbox_mm")
        comp_h = float(c["height"]["height_mm"])
        if not bb:
            skipped_components.append({"designator": c["designator"], "reason": "missing_world_bbox_mm"})
            continue
        if comp_h <= 0:
            skipped_components.append({"designator": c["designator"], "reason": "non_positive_height_mm"})
            continue
        checked_comp_count += 1
        w0x, w0y = norm_xy(bb["min_x"], bb["min_y"])
        w1x, w1y = norm_xy(bb["max_x"], bb["max_y"])
        cw_x, cw_y = max(w1x - w0x, 0.2), max(w1y - w0y, 0.2)
        ccx, ccy = (w0x + w1x) / 2.0, (w0y + w1y) / 2.0
        z0 = pcb_t if c["side"] == "top" else -comp_h
        comp_box = _make_rect_prism(ccx, ccy, cw_x, cw_y, z0, comp_h)
        v_low = _intersection_volume(lower, comp_box)
        v_up = _intersection_volume(upper, comp_box)
        if v_low > 1e-4 or v_up > 1e-4:
            interferences["components"].append({
                "designator": c["designator"],
                "lower_collision_mm3": v_low,
                "upper_collision_mm3": v_up,
            })

    interferences["checked_component_count"] = checked_comp_count
    interferences["skipped_component_count"] = len(skipped_components)

    return {
        "lower": lower,
        "upper": upper,
        "pcb": pcb_solid,
        "expected_dims": {
            "board_shape": board.get("shape"),
            "board_corner_radius_mm": round(board_r, 4),
            "outer_corner_radius_mm": round(outer_r, 4),
            "outer_w_mm": round(outer_w, 4),
            "outer_h_mm": round(outer_h, 4),
            "lower_z_mm": round(lower_total_h, 4),
            "upper_z_mm": round(upper_total_h, 4),
            "assembled_total_z_mm": round(z_top_outer - z_bot_outer, 4),
            "inner_top_clearance_mm": round(top_inner_h, 4),
            "inner_bottom_clearance_mm": round(bot_clr, 4),
        },
        "bosses": boss_report,
        "cutouts": cutout_report,
        "vents_added": vents_added,
        "header_slot_suggestions": header_slot_suggestions,
        "interferences": interferences,
        "estimated_height_warnings": [
            {
                "designator": c["designator"],
                "category": c["category"],
                "used_height_mm": c["height"]["height_mm"],
                "source": c["height"]["source"],
            }
            for c in components
            if c["height"]["estimated_needs_confirmation"]
        ],
    }


def verify_stl_mesh(
    stl_path: Path,
    expected_xyz: tuple[float, float, float],
    density_g_cm3: float,
    dim_tolerance_mm: float = 0.05,
) -> dict[str, Any]:
    """Run trimesh watertight/manifold and dimensional checks on an exported STL."""
    mesh = trimesh.load(str(stl_path), force="mesh")
    ext = [round(float(v), 4) for v in mesh.extents]
    diffs = [round(abs(ext[i] - expected_xyz[i]), 4) for i in range(3)]
    vol_mm3 = abs(float(mesh.volume))
    vol_cm3 = vol_mm3 / 1000.0
    return {
        "file": stl_path.name,
        "triangles": int(len(mesh.faces)),
        "is_watertight": bool(mesh.is_watertight),
        "is_winding_consistent": bool(mesh.is_winding_consistent),
        "is_volume": bool(mesh.is_volume),
        "measured_extents_mm": ext,
        "expected_extents_mm": [round(v, 4) for v in expected_xyz],
        "max_dim_error_mm": max(diffs),
        "dim_check_pass": max(diffs) <= dim_tolerance_mm,
        "volume_mm3": round(vol_mm3, 2),
        "volume_cm3": round(vol_cm3, 3),
        "estimated_pla_g": round(vol_cm3 * density_g_cm3, 2),
    }


def generate_enclosure_artifacts(
    geom: dict[str, Any],
    outdir: str | Path,
    cfg: EnclosureConfig | None = None,
    render_preview: bool = True,
    render_html_preview: bool = True,
) -> dict[str, Any]:
    """Generate STL/STEP shells, assembly reports (JSON + Markdown), and optional previews."""
    cfg = cfg or EnclosureConfig()
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)

    built = build_enclosure(geom, cfg)

    lower_stl = out / "bottom_shell.stl"
    upper_stl = out / "top_shell.stl"
    lower_step = out / "bottom_shell.step"
    upper_step = out / "top_shell.step"

    cq.exporters.export(built["lower"], str(lower_stl), tolerance=0.02, angularTolerance=0.1)
    cq.exporters.export(built["upper"], str(upper_stl), tolerance=0.02, angularTolerance=0.1)
    cq.exporters.export(built["lower"], str(lower_step))
    cq.exporters.export(built["upper"], str(upper_step))

    exp = built["expected_dims"]
    lower_mesh = verify_stl_mesh(
        lower_stl,
        (exp["outer_w_mm"], exp["outer_h_mm"], exp["lower_z_mm"]),
        cfg.pla_density_g_per_cm3,
        cfg.dim_tolerance_mm,
    )
    upper_mesh = verify_stl_mesh(
        upper_stl,
        (exp["outer_w_mm"], exp["outer_h_mm"], exp["upper_z_mm"]),
        cfg.pla_density_g_per_cm3,
        cfg.dim_tolerance_mm,
    )

    inter = built["interferences"]
    no_interference = (
        inter["lower_vs_pcb_mm3"] == 0.0
        and inter["upper_vs_pcb_mm3"] == 0.0
        and inter["lower_vs_upper_mm3"] == 0.0
        and len(inter["components"]) == 0
    )

    preview_name = None
    if render_preview:
        from .report import render_preview_png

        preview_path = out / "preview.png"
        render_preview_png(lower_stl, upper_stl, preview_path, title=str(geom.get("project_name", "enclosure")))
        preview_name = preview_path.name

    from .report import compute_printability_check, format_assembly_report_md

    printability_check = compute_printability_check(
        geom=geom,
        cfg=cfg,
        expected_dims=exp,
        bosses=built["bosses"],
        cutouts=built["cutouts"],
        lower_mesh=lower_mesh,
        upper_mesh=upper_mesh,
    )

    report = {
        "project_name": geom.get("project_name"),
        "verification_mode": "digital_only",
        "expected_dims": exp,
        "meshes": {"bottom_shell": lower_mesh, "top_shell": upper_mesh},
        "total_estimated_pla_g": round(lower_mesh["estimated_pla_g"] + upper_mesh["estimated_pla_g"], 2),
        "bosses": built["bosses"],
        "cutouts": built["cutouts"],
        "vents_added": built["vents_added"],
        "header_slot_suggestions": built["header_slot_suggestions"],
        "interferences": inter,
        "printability_check": printability_check,
        "digital_verification_pass": (
            lower_mesh["is_watertight"]
            and upper_mesh["is_watertight"]
            and lower_mesh["is_winding_consistent"]
            and upper_mesh["is_winding_consistent"]
            and lower_mesh["dim_check_pass"]
            and upper_mesh["dim_check_pass"]
            and no_interference
        ),
        "estimated_height_warnings": built["estimated_height_warnings"],
        "print_orientation_advice": {
            "bottom_shell": "底面平放打印（Z-min 贴热床），无需支撑。",
            "top_shell": "倒扣 180° 打印（顶面贴热床），减少内部悬垂支撑。",
        },
        "artifacts": {
            "bottom_shell_stl": lower_stl.name,
            "top_shell_stl": upper_stl.name,
            "bottom_shell_step": lower_step.name,
            "top_shell_step": upper_step.name,
            "preview_png": preview_name,
            "preview_3d_html": None,
        },
    }

    if render_html_preview:
        from .preview_html import render_preview_html

        html_path = out / "preview_3d.html"
        render_preview_html(geom, cfg, report, lower_stl, upper_stl, html_path)
        report["artifacts"]["preview_3d_html"] = html_path.name

    (out / "assembly_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    (out / "assembly_report.md").write_text(format_assembly_report_md(report), encoding="utf-8")
    return report
