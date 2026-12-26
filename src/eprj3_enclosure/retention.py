"""Pure-Python retention zone planner shared by generator.py and writeback.py.

Computes PCB corner/edge support ledges (bottom face) and upper hold-down ribs
(top face) with component collision avoidance — zero CadQuery dependency so
`writeback` can emit exact Top/Bottom Keepout zones offline.
"""

from __future__ import annotations

from typing import Any

from .config import EnclosureConfig


def resolve_retention_mode(geom: dict[str, Any], cfg: EnclosureConfig) -> str:
    """Resolve effective retention mode ('bosses' vs 'snap_ledge')."""
    if cfg.retention_mode != "auto":
        return cfg.retention_mode
    return "bosses" if len(geom.get("mounting_holes", [])) > 0 else "snap_ledge"


def plan_snap_ledge_zones(geom: dict[str, Any], cfg: EnclosureConfig) -> dict[str, Any]:
    """Deterministically plan bottom PCB ledges and top hold-down ribs in normalized board XY."""
    board = geom["board"]
    bw = float(board["width_mm"])
    bh = float(board["height_mm"])
    bx0 = float(board["min_x_mm"])
    by0 = float(board["min_y_mm"])
    board_r = float(board.get("corner_radius_mm") or 0.0)
    xy_clr = float(cfg.xy_clearance_mm)
    inner_r = (board_r + xy_clr) if board_r > 0.05 else 0.0

    def norm_xy(x: float, y: float) -> tuple[float, float]:
        return (x - bx0, y - by0)

    comp_boxes_by_side: dict[str, list[tuple[str, float, float, float, float]]] = {"top": [], "bottom": []}
    port_edges_used: set[str] = set()
    for c in geom.get("components", []):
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

    ledge_in = min(float(cfg.pcb_ledge_inward_mm), min(bw, bh) * 0.12)
    ledge_len = min(float(cfg.pcb_ledge_length_mm), min(bw, bh) * 0.22)

    def _corner_box(corner_name: str, inward: float, span: float) -> tuple[float, float, float, float]:
        if corner_name == "BL":
            return (-xy_clr, -xy_clr, inward, span)
        if corner_name == "BR":
            return (bw - inward, -xy_clr, bw + xy_clr, span)
        if corner_name == "TR":
            return (bw - inward, bh - span, bw + xy_clr, bh + xy_clr)
        return (-xy_clr, bh - span, inward, bh + xy_clr)

    def _find_edge_fallback_boxes(
        side_key: str,
        existing_count: int,
        inward: float,
        span: float,
    ) -> list[tuple[str, tuple[float, float, float, float]]]:
        if existing_count >= 2:
            return []
        added: list[tuple[str, tuple[float, float, float, float]]] = []
        half_sp = span / 2.0
        edge_pad = max(inner_r + 1.0, 2.5)
        ordered_edges = sorted(("left", "right", "bottom", "top"), key=lambda e: (e in port_edges_used, e))
        for edge in ordered_edges:
            if existing_count + len(added) >= 2:
                break
            axis_len = bh if edge in ("left", "right") else bw
            start = edge_pad + half_sp
            end = axis_len - edge_pad - half_sp
            if end < start:
                continue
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

    def _plan_side(side_key: str) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        added_count = 0
        for cname in ("BL", "BR", "TR", "TL"):
            chosen = None
            blockers: list[str] = []
            for scale_in, scale_sp in ((ledge_in, ledge_len), (max(0.8, ledge_in * 0.75), max(2.2, ledge_len * 0.55))):
                bx_a, by_a, bx_b, by_b = _corner_box(cname, scale_in, scale_sp)
                blockers = _find_blocking_comps(side_key, bx_a, by_a, bx_b, by_b)
                if not blockers:
                    chosen = (bx_a, by_a, bx_b, by_b)
                    break
            if chosen:
                bx_a, by_a, bx_b, by_b = chosen
                added_count += 1
                results.append({
                    "corner": cname,
                    "status": "added",
                    "xy_bounds_mm": [round(bx_a, 3), round(by_a, 3), round(bx_b, 3), round(by_b, 3)],
                })
            else:
                results.append({
                    "corner": cname,
                    "status": "skipped_component_clearance",
                    "blocked_by": blockers,
                })
        for ename, (bx_a, by_a, bx_b, by_b) in _find_edge_fallback_boxes(
            side_key, added_count, max(0.9, ledge_in * 0.85), max(3.0, ledge_len * 0.75)
        ):
            results.append({
                "corner": ename,
                "status": "added",
                "xy_bounds_mm": [round(bx_a, 3), round(by_a, 3), round(bx_b, 3), round(by_b, 3)],
            })
        return results

    return {
        "port_edges_used": sorted(port_edges_used),
        "pcb_ledges": _plan_side("bottom"),
        "hold_down_ribs": _plan_side("top"),
    }
