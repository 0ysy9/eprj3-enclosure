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
    dfm_auto_repairs: list[dict[str, Any]] = []
    if cfg.dfm_auto_thicken_walls:
        min_w = float(cfg.dfm_min_wall_mm)
        if wall < min_w:
            dfm_auto_repairs.append({
                "strategy": "auto_thicken_wall",
                "feature": "outer_side_wall",
                "original_mm": round(wall, 3),
                "repaired_mm": round(min_w, 3),
                "reason": f"侧壁厚度 {wall:.2f} mm 低于 FDM 推荐下限 {min_w:.2f} mm，自动加厚至 {min_w:.2f} mm。",
            })
            wall = min_w
        if tb < min_w:
            dfm_auto_repairs.append({
                "strategy": "auto_thicken_wall",
                "feature": "top_bottom_plate",
                "original_mm": round(tb, 3),
                "repaired_mm": round(min_w, 3),
                "reason": f"顶底板厚度 {tb:.2f} mm 低于 FDM 推荐下限 {min_w:.2f} mm，自动加厚至 {min_w:.2f} mm。",
            })
            tb = min_w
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

    # --- 3. Retention Strategy: Screw Bosses OR Holeless (PCB Ledge + Hold-Down Ribs + Snap-Fit Clips) ---
    mounting_holes = geom.get("mounting_holes", [])
    effective_retention = (
        ("bosses" if len(mounting_holes) > 0 else "snap_ledge")
        if cfg.retention_mode == "auto"
        else cfg.retention_mode
    )

    boss_report: list[dict[str, Any]] = []
    retention_report: dict[str, Any] = {
        "mode": effective_retention,
        "fastener_preset": cfg.fastener_preset if effective_retention == "bosses" else None,
        "pcb_ledges": [],
        "hold_down_ribs": [],
        "snap_clips": [],
    }
    top_occupied_xy: list[tuple[float, float, float, float]] = []

    if effective_retention == "bosses":
        for mh in mounting_holes:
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

    # Pre-collect normalized component XY bboxes by side for smart ledge/rib collision avoidance
    comp_boxes_by_side: dict[str, list[tuple[str, float, float, float, float]]] = {"top": [], "bottom": []}
    port_edges_used: set[str] = set()
    for c in components:
        bb = c.get("world_bbox_mm")
        if bb and c["category"] != "mounting_hole":
            w0x, w0y = norm_xy(bb["min_x"], bb["min_y"])
            w1x, w1y = norm_xy(bb["max_x"], bb["max_y"])
            comp_boxes_by_side[c["side"]].append((c["designator"], w0x, w0y, w1x, w1y))
        if c["category"] in ("usb_c", "usb", "connector", "button") and c.get("facing_edge"):
            port_edges_used.add(str(c["facing_edge"]))

    def _find_blocking_comps(side_key: str, x0: float, y0: float, x1: float, y1: float, margin: float = 0.35) -> list[str]:
        hits = []
        for des, cx0, cy0, cx1, cy1 in comp_boxes_by_side[side_key]:
            if (x0 - margin) < cx1 and (x1 + margin) > cx0 and (y0 - margin) < cy1 and (y1 + margin) > cy0:
                hits.append(des)
        return hits

    upper_expected_w = outer_w
    upper_expected_h = outer_h
    upper_expected_z = upper_total_h

    if effective_retention == "snap_ledge":
        ledge_in = min(float(cfg.pcb_ledge_inward_mm), min(bw, bh) * 0.12)
        ledge_len = min(float(cfg.pcb_ledge_length_mm), min(bw, bh) * 0.22)
        # Candidate corner pads: (name, x0, y0, x1, y1) anchored into inner wall (-xy_clr .. bw+xy_clr)
        def _corner_box(corner_name: str, inward: float, span: float) -> tuple[float, float, float, float]:
            if corner_name == "BL":
                return (-xy_clr, -xy_clr, inward, span)
            if corner_name == "BR":
                return (bw - inward, -xy_clr, bw + xy_clr, span)
            if corner_name == "TR":
                return (bw - inward, bh - span, bw + xy_clr, bh + xy_clr)
            return (-xy_clr, bh - span, inward, bh + xy_clr)

        # Helper to scan free edge segments when corners are crowded by components
        def _find_edge_fallback_boxes(side_key: str, existing_count: int, inward: float, span: float) -> list[tuple[str, tuple[float, float, float, float]]]:
            if existing_count >= 2:
                return []
            added: list[tuple[str, tuple[float, float, float, float]]] = []
            half_sp = span / 2.0
            edge_pad = max(inner_r + 1.0, 2.5)
            # Prefer edges without sidewall ports first, then remaining edges
            ordered_edges = sorted(("left", "right", "bottom", "top"), key=lambda e: (e in port_edges_used, e))
            for edge in ordered_edges:
                if existing_count + len(added) >= 2:
                    break
                axis_len = bh if edge in ("left", "right") else bw
                start = edge_pad + half_sp
                end = axis_len - edge_pad - half_sp
                if end < start:
                    continue
                # Sample from center outward for balanced clamping
                mid = (start + end) / 2.0
                steps = max(1, int((end - start) / 2.0) + 1)
                candidates = sorted(
                    [start + (end - start) * i / max(1, steps) for i in range(steps + 1)],
                    key=lambda v: abs(v - mid),
                )
                for pos in candidates:
                    if edge == "left":
                        box = (-xy_clr, pos - half_sp, inward, pos + half_sp)
                    elif edge == "right":
                        box = (bw - inward, pos - half_sp, bw + xy_clr, pos + half_sp)
                    elif edge == "bottom":
                        box = (pos - half_sp, -xy_clr, pos + half_sp, inward)
                    else:
                        box = (pos - half_sp, bh - inward, pos + half_sp, bh + xy_clr)
                    if not _find_blocking_comps(side_key, *box, margin=0.55):
                        added.append((f"{edge}_edge", box))
                        break
            return added

        # (a) Lower PCB corner ledges (Z = z_bot_inner .. 0.0)
        added_ledge_count = 0
        for cname in ("BL", "BR", "TR", "TL"):
            chosen = None
            blockers: list[str] = []
            for scale_in, scale_sp in ((ledge_in, ledge_len), (max(0.8, ledge_in * 0.75), max(2.2, ledge_len * 0.55))):
                bx_a, by_a, bx_b, by_b = _corner_box(cname, scale_in, scale_sp)
                blockers = _find_blocking_comps("bottom", bx_a, by_a, bx_b, by_b)
                if not blockers:
                    chosen = (bx_a, by_a, bx_b, by_b)
                    break
            if chosen:
                bx_a, by_a, bx_b, by_b = chosen
                ledge = _make_rect_prism(
                    (bx_a + bx_b) / 2.0,
                    (by_a + by_b) / 2.0,
                    bx_b - bx_a,
                    by_b - by_a,
                    z_bot_inner,
                    bot_clr,
                )
                if inner_r > 0.05:
                    ledge = ledge.intersect(lower_cavity)
                lower = lower.union(ledge)
                added_ledge_count += 1
                retention_report["pcb_ledges"].append({
                    "corner": cname,
                    "status": "added",
                    "xy_bounds_mm": [round(bx_a, 3), round(by_a, 3), round(bx_b, 3), round(by_b, 3)],
                    "z_range_mm": [round(z_bot_inner, 3), 0.0],
                })
            else:
                retention_report["pcb_ledges"].append({
                    "corner": cname,
                    "status": "skipped_component_clearance",
                    "blocked_by": blockers,
                })
        for ename, (bx_a, by_a, bx_b, by_b) in _find_edge_fallback_boxes("bottom", added_ledge_count, max(0.9, ledge_in * 0.85), max(3.0, ledge_len * 0.75)):
            ledge = _make_rect_prism(
                (bx_a + bx_b) / 2.0,
                (by_a + by_b) / 2.0,
                bx_b - bx_a,
                by_b - by_a,
                z_bot_inner,
                bot_clr,
            )
            if inner_r > 0.05:
                ledge = ledge.intersect(lower_cavity)
            lower = lower.union(ledge)
            retention_report["pcb_ledges"].append({
                "corner": ename,
                "status": "added",
                "xy_bounds_mm": [round(bx_a, 3), round(by_a, 3), round(bx_b, 3), round(by_b, 3)],
                "z_range_mm": [round(z_bot_inner, 3), 0.0],
            })

        # (b) Upper hold-down ribs (Z = z_split + 0.15 .. z_top_inner)
        rib_gap = 0.15
        rib_h = top_inner_h - rib_gap
        if rib_h > 0.5:
            added_rib_count = 0
            for cname in ("BL", "BR", "TR", "TL"):
                chosen = None
                blockers = []
                for scale_in, scale_sp in ((ledge_in, ledge_len), (max(0.8, ledge_in * 0.75), max(2.2, ledge_len * 0.55))):
                    bx_a, by_a, bx_b, by_b = _corner_box(cname, scale_in, scale_sp)
                    blockers = _find_blocking_comps("top", bx_a, by_a, bx_b, by_b)
                    if not blockers:
                        chosen = (bx_a, by_a, bx_b, by_b)
                        break
                if chosen:
                    bx_a, by_a, bx_b, by_b = chosen
                    rib = _make_rect_prism(
                        (bx_a + bx_b) / 2.0,
                        (by_a + by_b) / 2.0,
                        bx_b - bx_a,
                        by_b - by_a,
                        z_split + rib_gap,
                        rib_h,
                    )
                    if inner_r > 0.05:
                        rib = rib.intersect(upper_cavity)
                    upper = upper.union(rib)
                    top_occupied_xy.append((bx_a - 1.0, by_a - 1.0, bx_b + 1.0, by_b + 1.0))
                    added_rib_count += 1
                    retention_report["hold_down_ribs"].append({
                        "corner": cname,
                        "status": "added",
                        "xy_bounds_mm": [round(bx_a, 3), round(by_a, 3), round(bx_b, 3), round(by_b, 3)],
                        "z_range_mm": [round(z_split + rib_gap, 3), round(z_top_inner, 3)],
                    })
                else:
                    retention_report["hold_down_ribs"].append({
                        "corner": cname,
                        "status": "skipped_component_clearance",
                        "blocked_by": blockers,
                    })
            for ename, (bx_a, by_a, bx_b, by_b) in _find_edge_fallback_boxes("top", added_rib_count, max(0.9, ledge_in * 0.85), max(3.0, ledge_len * 0.75)):
                rib = _make_rect_prism(
                    (bx_a + bx_b) / 2.0,
                    (by_a + by_b) / 2.0,
                    bx_b - bx_a,
                    by_b - by_a,
                    z_split + rib_gap,
                    rib_h,
                )
                if inner_r > 0.05:
                    rib = rib.intersect(upper_cavity)
                upper = upper.union(rib)
                top_occupied_xy.append((bx_a - 1.0, by_a - 1.0, bx_b + 1.0, by_b + 1.0))
                retention_report["hold_down_ribs"].append({
                    "corner": ename,
                    "status": "added",
                    "xy_bounds_mm": [round(bx_a, 3), round(by_a, 3), round(bx_b, 3), round(by_b, 3)],
                    "z_range_mm": [round(z_split + rib_gap, 3), round(z_top_inner, 3)],
                })

        # (c) Perimeter cantilever snap-fit clips (upper) + recessed catch pockets (lower)
        if cfg.enable_snap_clips and lower_total_h >= 4.2:
            lr_blocked = ("left" in port_edges_used) or ("right" in port_edges_used)
            bt_blocked = ("bottom" in port_edges_used) or ("top" in port_edges_used)
            clip_axis = "lr" if (not lr_blocked or bt_blocked) else "bt"

            clip_clr = float(cfg.snap_clip_clearance_mm)
            clip_t = float(cfg.snap_clip_thickness_mm)
            clip_drop = min(float(cfg.snap_clip_drop_mm), lower_total_h - 1.4)
            pocket_depth = min(0.7, max(0.4, wall - 1.25))  # keep >= 1.25 mm remaining lower wall!
            barb_engage = max(0.3, pocket_depth - clip_clr)
            bridge_h = min(1.8, upper_total_h - 0.5)

            if clip_axis == "lr":
                snap_w = min(float(cfg.snap_clip_width_mm), max(4.0, bh - 2.0 * outer_r - 4.0))
                for side_name, sign, x_outer in (("left", -1.0, -xy_clr - wall), ("right", 1.0, bw + xy_clr + wall)):
                    # Catch pocket in lower outer wall
                    p_x0 = (x_outer - 0.4) if sign < 0 else (x_outer - pocket_depth)
                    p_x1 = (x_outer + pocket_depth) if sign < 0 else (x_outer + 0.4)
                    pocket = _make_rect_prism(
                        (p_x0 + p_x1) / 2.0,
                        cy,
                        p_x1 - p_x0,
                        snap_w + 0.6,
                        z_split - clip_drop + 0.3,
                        1.6,
                    )
                    lower = lower.cut(pocket)

                    # Upper snap arm + top anchor bridge + inward catch barb
                    arm_x0 = (x_outer - clip_clr - clip_t) if sign < 0 else (x_outer + clip_clr)
                    arm_x1 = (x_outer - clip_clr) if sign < 0 else (x_outer + clip_clr + clip_t)
                    arm = _make_rect_prism((arm_x0 + arm_x1) / 2.0, cy, arm_x1 - arm_x0, snap_w, z_split - clip_drop, clip_drop + bridge_h)

                    br_x0 = arm_x0 if sign < 0 else (x_outer - 0.6)
                    br_x1 = (x_outer + 0.6) if sign < 0 else arm_x1
                    bridge = _make_rect_prism((br_x0 + br_x1) / 2.0, cy, br_x1 - br_x0, snap_w, z_split, bridge_h)

                    bb_x0 = (arm_x1 - 0.1) if sign < 0 else (x_outer - barb_engage)
                    bb_x1 = (x_outer + barb_engage) if sign < 0 else (arm_x0 + 0.1)
                    barb = _make_rect_prism((bb_x0 + bb_x1) / 2.0, cy, bb_x1 - bb_x0, snap_w, z_split - clip_drop + 0.5, 1.2)

                    upper = upper.union(arm).union(bridge).union(barb)
                    retention_report["snap_clips"].append({
                        "wall": side_name,
                        "width_mm": round(snap_w, 3),
                        "arm_thickness_mm": clip_t,
                        "drop_mm": round(clip_drop, 3),
                        "pocket_depth_mm": round(pocket_depth, 3),
                        "remaining_wall_at_pocket_mm": round(wall - pocket_depth, 3),
                    })
                upper_expected_w = outer_w + 2.0 * (clip_clr + clip_t)
                upper_expected_z = upper_total_h + clip_drop
            else:
                snap_w = min(float(cfg.snap_clip_width_mm), max(4.0, bw - 2.0 * outer_r - 4.0))
                for side_name, sign, y_outer in (("bottom", -1.0, -xy_clr - wall), ("top", 1.0, bh + xy_clr + wall)):
                    p_y0 = (y_outer - 0.4) if sign < 0 else (y_outer - pocket_depth)
                    p_y1 = (y_outer + pocket_depth) if sign < 0 else (y_outer + 0.4)
                    pocket = _make_rect_prism(
                        cx,
                        (p_y0 + p_y1) / 2.0,
                        snap_w + 0.6,
                        p_y1 - p_y0,
                        z_split - clip_drop + 0.3,
                        1.6,
                    )
                    lower = lower.cut(pocket)

                    arm_y0 = (y_outer - clip_clr - clip_t) if sign < 0 else (y_outer + clip_clr)
                    arm_y1 = (y_outer - clip_clr) if sign < 0 else (y_outer + clip_clr + clip_t)
                    arm = _make_rect_prism(cx, (arm_y0 + arm_y1) / 2.0, snap_w, arm_y1 - arm_y0, z_split - clip_drop, clip_drop + bridge_h)

                    br_y0 = arm_y0 if sign < 0 else (y_outer - 0.6)
                    br_y1 = (y_outer + 0.6) if sign < 0 else arm_y1
                    bridge = _make_rect_prism(cx, (br_y0 + br_y1) / 2.0, snap_w, br_y1 - br_y0, z_split, bridge_h)

                    bb_y0 = (arm_y1 - 0.1) if sign < 0 else (y_outer - barb_engage)
                    bb_y1 = (y_outer + barb_engage) if sign < 0 else (arm_y0 + 0.1)
                    barb = _make_rect_prism(cx, (bb_y0 + bb_y1) / 2.0, snap_w, bb_y1 - bb_y0, z_split - clip_drop + 0.5, 1.2)

                    upper = upper.union(arm).union(bridge).union(barb)
                    retention_report["snap_clips"].append({
                        "wall": side_name,
                        "width_mm": round(snap_w, 3),
                        "arm_thickness_mm": clip_t,
                        "drop_mm": round(clip_drop, 3),
                        "pocket_depth_mm": round(pocket_depth, 3),
                        "remaining_wall_at_pocket_mm": round(wall - pocket_depth, 3),
                    })
                upper_expected_h = outer_h + 2.0 * (clip_clr + clip_t)
                upper_expected_z = upper_total_h + clip_drop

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

        # A. Board-edge connector (USB-C, USB, edge connector) or side-actuated board-edge switch
        edge = c.get("facing_edge")
        if (cat in ("usb_c", "usb", "connector") or cat == "button") and edge and bb:
            w_min_x, w_min_y = norm_xy(bb["min_x"], bb["min_y"])
            w_max_x, w_max_y = norm_xy(bb["max_x"], bb["max_y"])
            z_off = float(c.get("z_offset_mm", 0.0))
            cut_z0 = (pcb_t + z_off - p_zb) if c["side"] == "top" else (-comp_h - z_off - p_zt)
            cut_z1 = (pcb_t + z_off + comp_h + p_zt) if c["side"] == "top" else (-z_off + p_zb)
            wall_span = wall + xy_clr + 4.0

            if edge in ("left", "right"):
                slot_w = (w_max_y - w_min_y) + 2.0 * p_xy
                slot_cy = (w_min_y + w_max_y) / 2.0
                slot_cx = (-xy_clr - wall / 2.0) if edge == "left" else (bw + xy_clr + wall / 2.0)
            else:
                slot_w = (w_max_x - w_min_x) + 2.0 * p_xy
                slot_cx = (w_min_x + w_max_x) / 2.0
                slot_cy = (-xy_clr - wall / 2.0) if edge == "bottom" else (bh + xy_clr + wall / 2.0)

            # DFM Auto-Repair 1: Downgrade wide enclosed bridge window to split-line open U-notch
            crosses_split = (cut_z0 <= z_split + 1e-6) and (cut_z1 >= z_split - 1e-6)
            downgraded_bridge = False
            if cfg.dfm_auto_downgrade_bridges and (not crosses_split) and slot_w > float(cfg.dfm_bridge_warn_mm):
                orig_z = [round(cut_z0, 3), round(cut_z1, 3)]
                if cut_z0 > z_split:
                    cut_z0 = z_split - 0.1
                else:
                    cut_z1 = z_split + 0.1
                downgraded_bridge = True
                dfm_auto_repairs.append({
                    "strategy": "downgrade_bridge_to_open_notch",
                    "designator": c["designator"],
                    "edge": edge,
                    "span_mm": round(slot_w, 3),
                    "bridge_warn_threshold_mm": round(float(cfg.dfm_bridge_warn_mm), 3),
                    "original_z_range_mm": orig_z,
                    "repaired_z_range_mm": [round(cut_z0, 3), round(cut_z1, 3)],
                    "reason": (
                        f"封闭侧窗 `{c['designator']}` 跨度 {slot_w:.2f} mm 超过阈值 {cfg.dfm_bridge_warn_mm:.2f} mm，"
                        "自动延伸至分型面降级为 U 形开口槽，消除悬垂桥接风险。"
                    ),
                })

            cut_h = cut_z1 - cut_z0
            if edge in ("left", "right"):
                cutter = _make_rect_prism(slot_cx, slot_cy, wall_span, slot_w, cut_z0, cut_h)
            else:
                cutter = _make_rect_prism(slot_cx, slot_cy, slot_w, wall_span, cut_z0, cut_h)

            lower = lower.cut(cutter)
            upper = upper.cut(cutter)

            # DFM Auto-Repair 2: Outer-face plug clearance relief around connector ports
            plug_relief_applied = None
            relief_margin = float(cfg.dfm_port_plug_relief_mm)
            relief_depth = min(0.6, max(0.0, round(wall - max(float(cfg.dfm_min_wall_mm), 1.2), 3)))
            if cat in ("usb_c", "usb", "connector") and relief_margin > 0.0 and relief_depth >= 0.25:
                rz0 = max(z_bot_outer + 0.35, cut_z0 - relief_margin)
                rz1 = min(z_top_outer - 0.35, cut_z1 + relief_margin)
                if rz1 - rz0 > cut_h * 0.5:
                    if edge in ("left", "right"):
                        flat_min = -xy_clr - wall + outer_r + 0.2
                        flat_max = bh + xy_clr + wall - outer_r - 0.2
                        ry0 = max(flat_min, slot_cy - slot_w / 2.0 - relief_margin)
                        ry1 = min(flat_max, slot_cy + slot_w / 2.0 + relief_margin)
                        if ry1 - ry0 > 1.0:
                            if edge == "left":
                                rx0 = -xy_clr - wall - 0.5
                                rx1 = -xy_clr - wall + relief_depth
                            else:
                                rx0 = bw + xy_clr + wall - relief_depth
                                rx1 = bw + xy_clr + wall + 0.5
                            rcutter = _make_rect_prism((rx0 + rx1) / 2.0, (ry0 + ry1) / 2.0, rx1 - rx0, ry1 - ry0, rz0, rz1 - rz0)
                            lower = lower.cut(rcutter)
                            upper = upper.cut(rcutter)
                            plug_relief_applied = {"margin_mm": round(relief_margin, 3), "depth_mm": round(relief_depth, 3), "remaining_wall_mm": round(wall - relief_depth, 3)}
                    else:
                        flat_min = -xy_clr - wall + outer_r + 0.2
                        flat_max = bw + xy_clr + wall - outer_r - 0.2
                        rx0 = max(flat_min, slot_cx - slot_w / 2.0 - relief_margin)
                        rx1 = min(flat_max, slot_cx + slot_w / 2.0 + relief_margin)
                        if rx1 - rx0 > 1.0:
                            if edge == "bottom":
                                ry0 = -xy_clr - wall - 0.5
                                ry1 = -xy_clr - wall + relief_depth
                            else:
                                ry0 = bh + xy_clr + wall - relief_depth
                                ry1 = bh + xy_clr + wall + 0.5
                            rcutter = _make_rect_prism((rx0 + rx1) / 2.0, (ry0 + ry1) / 2.0, rx1 - rx0, ry1 - ry0, rz0, rz1 - rz0)
                            lower = lower.cut(rcutter)
                            upper = upper.cut(rcutter)
                            plug_relief_applied = {"margin_mm": round(relief_margin, 3), "depth_mm": round(relief_depth, 3), "remaining_wall_mm": round(wall - relief_depth, 3)}
                    if plug_relief_applied:
                        dfm_auto_repairs.append({
                            "strategy": "port_plug_clearance_relief",
                            "designator": c["designator"],
                            "edge": edge,
                            **plug_relief_applied,
                            "reason": (
                                f"在接口 `{c['designator']}` 外壁四周增加 {relief_margin:.2f} mm 扩展、"
                                f"{relief_depth:.2f} mm 深的阶梯插头避让沉槽（保留壁厚 {wall - relief_depth:.2f} mm），避免注塑插头外壳顶壳。"
                            ),
                        })

            cutout_report.append({
                "designator": c["designator"],
                "category": cat,
                "type": f"side_wall_{edge}",
                "width_mm": round(slot_w, 3),
                "height_mm": round(cut_h, 3),
                "z_range_mm": [round(cut_z0, 3), round(cut_z1, 3)],
                "bridge_downgraded_to_open_notch": downgraded_bridge,
                "plug_relief": plug_relief_applied,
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
            "upper_extents_mm": [round(upper_expected_w, 4), round(upper_expected_h, 4), round(upper_expected_z, 4)],
            "assembled_total_z_mm": round(z_top_outer - z_bot_outer, 4),
            "inner_top_clearance_mm": round(top_inner_h, 4),
            "inner_bottom_clearance_mm": round(bot_clr, 4),
            "effective_wall_thickness_mm": round(wall, 4),
            "effective_top_bottom_thickness_mm": round(tb, 4),
        },
        "retention": retention_report,
        "bosses": boss_report,
        "cutouts": cutout_report,
        "dfm_auto_repairs": dfm_auto_repairs,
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
    upper_exp_xyz = tuple(exp.get("upper_extents_mm") or (exp["outer_w_mm"], exp["outer_h_mm"], exp["upper_z_mm"]))
    upper_mesh = verify_stl_mesh(
        upper_stl,
        (float(upper_exp_xyz[0]), float(upper_exp_xyz[1]), float(upper_exp_xyz[2])),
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
        retention=built["retention"],
        dfm_auto_repairs=built["dfm_auto_repairs"],
        min_wall_recommended_mm=float(cfg.dfm_min_wall_mm),
        bridge_warn_mm=float(cfg.dfm_bridge_warn_mm),
    )

    report = {
        "project_name": geom.get("project_name"),
        "verification_mode": "digital_only",
        "expected_dims": exp,
        "meshes": {"bottom_shell": lower_mesh, "top_shell": upper_mesh},
        "total_estimated_pla_g": round(lower_mesh["estimated_pla_g"] + upper_mesh["estimated_pla_g"], 2),
        "retention": built["retention"],
        "bosses": built["bosses"],
        "cutouts": built["cutouts"],
        "dfm_auto_repairs": built["dfm_auto_repairs"],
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
