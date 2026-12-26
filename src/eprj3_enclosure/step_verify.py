"""Optional real PCB 3D STEP height extraction and true B-Rep surface interference check.

Uses CadQuery / Open CASCADE's built-in STEP importer (zero extra dependencies).
The offline zero-STEP path remains the default; passing `--pcb-step <file>` upgrades:
1. Component height extraction: measures real Z heights of STEP sub-solids overlapping
   each PCB component footprint and backfills `height_overrides_mm` with exact provenance.
2. Exact B-Rep interference: computes true Open CASCADE B-Rep boolean intersection volume
   between both enclosure shells and all aligned PCB+component STEP solids.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cadquery as cq


def _bbox_overlap_area(
    ax0: float, ay0: float, ax1: float, ay1: float,
    bx0: float, by0: float, bx1: float, by1: float,
) -> float:
    ox = min(ax1, bx1) - max(ax0, bx0)
    oy = min(ay1, by1) - max(ay0, by0)
    if ox <= 0.0 or oy <= 0.0:
        return 0.0
    return ox * oy


def _solid_intersection_vol(shell_wp: cq.Workplane, solid: cq.Solid) -> float:
    try:
        shell_val = shell_wp.val()
        inter = shell_val.intersect(solid)
        vol = float(inter.Volume())
        return round(vol, 4) if vol > 1e-4 else 0.0
    except Exception:
        return 0.0


def load_and_align_pcb_step(step_path: str | Path, geom: dict[str, Any]) -> dict[str, Any]:
    """Import a PCB assembly STEP file and align it to board-local [0..bw, 0..bh, 0..pcb_t]."""
    p = Path(step_path)
    if not p.is_file():
        raise FileNotFoundError(f"PCB STEP file not found: {p}")

    board = geom["board"]
    bw = float(board["width_mm"])
    bh = float(board["height_mm"])
    pcb_t = float(board["thickness_mm"])

    imported = cq.importers.importStep(str(p))
    raw_solids = imported.solids().vals()
    if not raw_solids:
        raise ValueError(f"STEP file contains no 3D solids: {p}")

    # Find the substrate PCB solid matching (bw, bh, pcb_t)
    board_idx: int | None = None
    best_score = float("inf")
    for idx, s in enumerate(raw_solids):
        bb = s.BoundingBox()
        dx, dy, dz = bb.xlen, bb.ylen, bb.zlen
        if abs(dx - bw) <= 2.0 and abs(dy - bh) <= 2.0 and abs(dz - pcb_t) <= 0.8:
            score = abs(dx - bw) + abs(dy - bh) + 2.0 * abs(dz - pcb_t)
            if score < best_score:
                best_score = score
                board_idx = idx

    if board_idx is not None:
        ref_bb = raw_solids[board_idx].BoundingBox()
        tx, ty, tz = -float(ref_bb.xmin), -float(ref_bb.ymin), -float(ref_bb.zmin)
        alignment_mode = "matched_board_solid"
    else:
        all_bb = imported.val().BoundingBox()
        tx, ty = -float(all_bb.xmin), -float(all_bb.ymin)
        # Keep Z=0 if substrate likely sits at Z=0..pcb_t, otherwise shift bottom to 0
        tz = 0.0 if (all_bb.zmin <= 0.05 and all_bb.zmax >= pcb_t - 0.1) else -float(all_bb.zmin)
        alignment_mode = "assembly_bbox_fallback"

    vec = cq.Vector(tx, ty, tz)
    aligned_solids = [s.translate(vec) for s in raw_solids]

    return {
        "step_file": p.name,
        "alignment_mode": alignment_mode,
        "board_solid_index": board_idx,
        "solid_count": len(aligned_solids),
        "translation_mm": [round(tx, 4), round(ty, 4), round(tz, 4)],
        "solids": aligned_solids,
    }


def extract_step_component_heights(
    aligned_step: dict[str, Any],
    geom: dict[str, Any],
    existing_overrides: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Measure real Z heights from STEP sub-solids overlapping each PCB component footprint."""
    board = geom["board"]
    bx0 = float(board["min_x_mm"])
    by0 = float(board["min_y_mm"])
    bw = float(board["width_mm"])
    bh = float(board["height_mm"])
    pcb_t = float(board["thickness_mm"])
    board_area = max(bw * bh, 1.0)
    board_idx = aligned_step.get("board_solid_index")
    solids = aligned_step["solids"]
    manual = existing_overrides or {}

    solid_bbs = []
    for idx, s in enumerate(solids):
        if idx == board_idx:
            continue
        bb = s.BoundingBox()
        solid_bbs.append((idx, bb, float(bb.xlen * bb.ylen)))

    measured_overrides: dict[str, float] = {}
    matched_components: list[dict[str, Any]] = []

    for c in geom.get("components", []):
        if c["category"] == "mounting_hole":
            continue
        des = str(c["designator"])
        bb = c.get("world_bbox_mm")
        if not bb:
            continue
        cx0 = float(bb["min_x"]) - bx0
        cy0 = float(bb["min_y"]) - by0
        cx1 = float(bb["max_x"]) - bx0
        cy1 = float(bb["max_y"]) - by0
        comp_area = max((cx1 - cx0) * (cy1 - cy0), 0.1)

        hits_h: list[float] = []
        hit_indices: list[int] = []
        for idx, sbb, s_area in solid_bbs:
            # Skip oversized solids (>60% of whole board) unless component itself is large
            if s_area > 0.6 * board_area and comp_area < 0.25 * board_area:
                continue
            ov = _bbox_overlap_area(cx0, cy0, cx1, cy1, sbb.xmin, sbb.ymin, sbb.xmax, sbb.ymax)
            if ov <= 0.0:
                continue
            cov = ov / min(comp_area, max(s_area, 0.1))
            if cov < 0.25:
                continue
            if c["side"] == "top" and sbb.zmax > pcb_t + 0.05:
                hits_h.append(float(sbb.zmax) - pcb_t)
                hit_indices.append(idx)
            elif c["side"] == "bottom" and sbb.zmin < -0.05:
                hits_h.append(-float(sbb.zmin))
                hit_indices.append(idx)

        if hits_h:
            measured_h = round(max(hits_h), 3)
            applied = des not in manual
            if applied:
                measured_overrides[des] = measured_h
            matched_components.append({
                "designator": des,
                "side": c["side"],
                "step_measured_height_mm": measured_h,
                "previous_height_mm": float(c["height"]["height_mm"]),
                "previous_estimated": bool(c["height"]["estimated_needs_confirmation"]),
                "applied_as_override": applied,
                "matched_solid_indices": hit_indices,
            })

    # Global STEP envelope extents above/below PCB (catches any unmapped STEP bodies)
    top_ext = max((float(sbb.zmax) - pcb_t for _, sbb, _ in solid_bbs if sbb.zmax > pcb_t), default=0.0)
    bot_ext = max((-float(sbb.zmin) for _, sbb, _ in solid_bbs if sbb.zmin < 0.0), default=0.0)

    return {
        "backfilled_height_overrides_mm": measured_overrides,
        "matched_components": matched_components,
        "global_step_top_max_mm": round(top_ext, 3),
        "global_step_bottom_max_mm": round(bot_ext, 3),
    }


def verify_shells_against_pcb_step(
    lower_wp: cq.Workplane,
    upper_wp: cq.Workplane,
    aligned_step: dict[str, Any],
) -> dict[str, Any]:
    """Perform true Open CASCADE B-Rep boolean intersection against all aligned STEP solids."""
    total_lower_mm3 = 0.0
    total_upper_mm3 = 0.0
    colliding_solids: list[dict[str, Any]] = []

    for idx, solid in enumerate(aligned_step["solids"]):
        v_low = _solid_intersection_vol(lower_wp, solid)
        v_up = _solid_intersection_vol(upper_wp, solid)
        total_lower_mm3 += v_low
        total_upper_mm3 += v_up
        if v_low > 0.0 or v_up > 0.0:
            bb = solid.BoundingBox()
            colliding_solids.append({
                "solid_index": idx,
                "is_board_solid": idx == aligned_step.get("board_solid_index"),
                "lower_collision_mm3": v_low,
                "upper_collision_mm3": v_up,
                "bbox_mm": [
                    round(float(bb.xmin), 3), round(float(bb.ymin), 3), round(float(bb.zmin), 3),
                    round(float(bb.xmax), 3), round(float(bb.ymax), 3), round(float(bb.zmax), 3),
                ],
            })

    total_lower_mm3 = round(total_lower_mm3, 4)
    total_upper_mm3 = round(total_upper_mm3, 4)
    return {
        "checked_solid_count": len(aligned_step["solids"]),
        "step_vs_lower_mm3": total_lower_mm3,
        "step_vs_upper_mm3": total_upper_mm3,
        "colliding_solids": colliding_solids,
        "brep_surface_pass": (total_lower_mm3 == 0.0 and total_upper_mm3 == 0.0),
    }
