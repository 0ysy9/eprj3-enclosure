"""Offline parsing layer: JLCEDA Pro (.eprj3 / .epro2 / .epcb2) -> board_geometry.json.

Pure Python, zero dependency on a running JLCEDA Pro desktop client,
and zero hardcoded host paths.
"""

from __future__ import annotations

import io
import json
import math
import re
import zipfile
from pathlib import Path
from typing import Any, Iterable

from . import SCHEMA_VERSION
from .config import ProjectParseError

MIL_TO_MM = 0.0254

# Fallback height defaults ONLY used when no explicit height exists in project metadata.
# Every fallback value MUST set estimated_needs_confirmation=True.
ESTIMATED_HEIGHT_DEFAULTS_MM: dict[str, tuple[float, str]] = {
    "usb_c": (3.26, "Typical SMD USB-C receptacle"),
    "usb": (3.00, "Typical SMD USB connector"),
    "button": (2.50, "Typical SMD tactile switch"),
    "led": (0.80, "Typical SMD LED"),
    "header": (8.50, "Typical 2.54mm vertical pin header"),
    "connector": (5.00, "Typical board-edge connector"),
    "battery_holder": (4.80, "Typical CR2032 SMD/TH coin-cell battery holder"),
    "electrolytic_cap": (10.50, "Typical radial/SMD aluminum electrolytic capacitor"),
    "ic": (1.80, "Typical SMD IC"),
    "passive": (0.80, "Typical SMD chip resistor/capacitor"),
    "mounting_hole": (0.00, "Mechanical mounting hole"),
    "unknown": (3.00, "Conservative unknown SMD default"),
}


def parse_log_stream(lines: Iterable[str]) -> list[dict[str, Any]]:
    """Parse V3 log document stream with eventual-consistency replay per DOCHEAD."""
    docs: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None

    for raw in lines:
        line = raw.strip()
        if not line or "||" not in line:
            continue
        head_s, body_s = line.split("||", 1)
        head = json.loads(head_s)
        body_clean = body_s[:-1] if body_s.endswith("|") else body_s
        body = json.loads(body_clean) if body_clean else ""

        rec_type = head.get("type")
        if rec_type == "DOCHEAD":
            cur = {
                "docType": body.get("docType"),
                "uuid": body.get("uuid"),
                "client": body.get("client", ""),
                "records": {},
            }
            docs.append(cur)
            continue

        if cur is None:
            continue

        rec_id = head.get("id")
        id_key = json.dumps(rec_id, sort_keys=True) if isinstance(rec_id, (list, dict)) else str(rec_id)
        key = (rec_type, id_key)
        ticket = head.get("ticket", 0)
        prev = cur["records"].get(key)
        if prev is None or ticket >= prev[0]:
            cur["records"][key] = (ticket, head, body)

    for doc in docs:
        doc["active"] = [
            (head, body)
            for (_, head, body) in doc["records"].values()
            if body != ""
        ]
    return docs


def load_project_docs(input_path: Path) -> tuple[str, str, list[dict[str, Any]]]:
    """Load V3 documents from an .eprj3 directory, .eprj3 index file, .epro2 zip, or .epcb2 file."""
    if not input_path.exists():
        raise ProjectParseError(f"Input path does not exist: {input_path}")

    # Allow passing either the project folder or the <name>.eprj3 index file inside it
    if input_path.is_file() and input_path.suffix.lower() == ".eprj3":
        input_path = input_path.parent

    if input_path.is_dir():
        eprj_files = sorted(input_path.glob("*.eprj3"))
        proj_name = input_path.name
        if eprj_files:
            meta = json.loads(eprj_files[0].read_text(encoding="utf-8"))
            proj_name = meta.get("name", proj_name)
        pcb_dir = input_path / "pcb"
        pcb_files = sorted(pcb_dir.glob("*.epcb2")) if pcb_dir.is_dir() else []
        if not pcb_files:
            raise ProjectParseError(f"No .epcb2 files found under {pcb_dir}")
        epcb_path = max(pcb_files, key=lambda p: p.stat().st_size)
        with epcb_path.open("r", encoding="utf-8") as f:
            docs = parse_log_stream(f)
        return proj_name, epcb_path.name, docs

    if input_path.suffix.lower() == ".epro2":
        with zipfile.ZipFile(input_path, "r") as zf:
            epru_names = [n for n in zf.namelist() if n.lower().endswith(".epru")]
            if not epru_names:
                raise ProjectParseError(f"No .epru stream found inside {input_path.name}")
            with zf.open(epru_names[0]) as f:
                docs = parse_log_stream(io.TextIOWrapper(f, encoding="utf-8"))
        return input_path.stem, epru_names[0], docs

    if input_path.suffix.lower() in (".epcb2", ".epru"):
        with input_path.open("r", encoding="utf-8") as f:
            docs = parse_log_stream(f)
        return input_path.stem, input_path.name, docs

    raise ProjectParseError(
        f"Unsupported input format: {input_path.name} (expected .eprj3 directory/file, .epro2, or .epcb2)"
    )


def rotate_point(x: float, y: float, angle_deg: float) -> tuple[float, float]:
    rad = math.radians(angle_deg)
    c, s = math.cos(rad), math.sin(rad)
    return (x * c - y * s, x * s + y * c)


def rotate_around(px: float, py: float, ox: float, oy: float, angle_deg: float) -> tuple[float, float]:
    rx, ry = rotate_point(px - ox, py - oy, angle_deg)
    return (ox + rx, oy + ry)


def _arc_radius_from_chord(p0: tuple[float, float], p1: tuple[float, float], angle_deg: float) -> float | None:
    """Compute circular arc radius from chord endpoints and sweep angle (degrees)."""
    sweep = abs(angle_deg)
    if sweep < 1.0 or sweep >= 359.0:
        return None
    chord = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
    half_sin = math.sin(math.radians(sweep / 2.0))
    if half_sin < 1e-6:
        return None
    return chord / (2.0 * half_sin)


def extract_poly_points_mm(path: list[Any]) -> tuple[list[tuple[float, float]], dict[str, Any]]:
    """Extract points (mm) and shape metadata from TPcbSinglePolygon path."""
    if not path:
        return [], {"primitive": "empty"}

    if path[0] == "R" and len(path) >= 7:
        x = float(path[1]) * MIL_TO_MM
        y = float(path[2]) * MIL_TO_MM  # top-left Y in PCB coords (Y increases upward)
        w = float(path[3]) * MIL_TO_MM
        h = float(path[4]) * MIL_TO_MM
        rot = float(path[5])
        corner_r = float(path[6]) * MIL_TO_MM
        raw_pts = [(x, y), (x + w, y), (x + w, y - h), (x, y - h)]
        if abs(rot) > 1e-6:
            pts = [rotate_around(px, py, x, y, rot) for px, py in raw_pts]
        else:
            pts = raw_pts
        return pts, {"primitive": "R", "rotation_deg": rot, "corner_radius_mm": round(corner_r, 4)}

    if path[0] == "CIRCLE" and len(path) >= 4:
        cx = float(path[1]) * MIL_TO_MM
        cy = float(path[2]) * MIL_TO_MM
        r = float(path[3]) * MIL_TO_MM
        return [(cx - r, cy - r), (cx + r, cy + r)], {"primitive": "CIRCLE", "radius_mm": round(r, 4)}

    pts: list[tuple[float, float]] = []
    arcs: list[dict[str, float]] = []
    i = 0
    n = len(path)
    while i < n:
        tok = path[i]
        if isinstance(tok, (int, float)) and i + 1 < n and isinstance(path[i + 1], (int, float)):
            pts.append((float(tok) * MIL_TO_MM, float(path[i + 1]) * MIL_TO_MM))
            i += 2
        elif tok == "L":
            i += 1
        elif tok in ("ARC", "CARC"):
            if i + 3 < n and pts:
                sweep = float(path[i + 1])
                end_pt = (float(path[i + 2]) * MIL_TO_MM, float(path[i + 3]) * MIL_TO_MM)
                radius = _arc_radius_from_chord(pts[-1], end_pt, sweep)
                if radius is not None:
                    arcs.append({"sweep_deg": sweep, "radius_mm": round(radius, 4)})
                pts.append(end_pt)
            i += 4
        else:
            i += 1
    return pts, {"primitive": "POLYLINE", "has_arc": len(arcs) > 0, "arcs": arcs}


def analyze_outline(pts: list[tuple[float, float]], shape_meta: dict[str, Any], tol_mm: float = 0.08) -> dict[str, Any]:
    """Validate rectangular or rounded-rectangular board outline; reject complex shapes clearly."""
    if shape_meta.get("primitive") == "CIRCLE":
        return {
            "supported": False,
            "shape": "circle",
            "corner_radius_mm": 0.0,
            "reason": "Circular board outline is not supported in v1 (only rectangular / rounded-rectangular boards).",
        }

    if len(pts) < 4:
        return {
            "supported": False,
            "shape": "invalid",
            "corner_radius_mm": 0.0,
            "reason": f"Board outline has too few vertices ({len(pts)}).",
        }

    uniq: list[tuple[float, float]] = []
    for p in pts:
        if not uniq or math.hypot(p[0] - uniq[-1][0], p[1] - uniq[-1][1]) >= tol_mm:
            uniq.append(p)
    if len(uniq) > 1 and math.hypot(uniq[0][0] - uniq[-1][0], uniq[0][1] - uniq[-1][1]) < tol_mm:
        uniq.pop()

    xs = [p[0] for p in uniq]
    ys = [p[1] for p in uniq]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    width = max_x - min_x
    height = max_y - min_y

    corner_r = float(shape_meta.get("corner_radius_mm", 0.0))

    if shape_meta.get("primitive") == "R":
        rot = float(shape_meta.get("rotation_deg", 0.0)) % 90.0
        if min(rot, 90.0 - rot) <= 0.1:
            is_rect = True
            shape = "rounded_rectangle" if corner_r > 0.05 else "rectangle"
            reason = None
        else:
            is_rect = False
            shape = "rotated_rectangle"
            reason = f"Non-axis-aligned board rotation ({shape_meta.get('rotation_deg')} deg) is not supported in v1."
    else:
        # Verify whether every vertex lies on the bounding box boundary
        on_edges = all(
            (abs(x - min_x) <= tol_mm or abs(x - max_x) <= tol_mm)
            or (abs(y - min_y) <= tol_mm or abs(y - max_y) <= tol_mm)
            for x, y in uniq
        )
        on_corners = all(
            (abs(x - min_x) <= tol_mm or abs(x - max_x) <= tol_mm)
            and (abs(y - min_y) <= tol_mm or abs(y - max_y) <= tol_mm)
            for x, y in uniq
        )

        # Also check polygon area vs bounding-box area to catch L-shapes/notches whose vertices happen to lie on bbox edges
        signed_area = 0.0
        for idx in range(len(uniq)):
            x0, y0 = uniq[idx]
            x1, y1 = uniq[(idx + 1) % len(uniq)]
            signed_area += x0 * y1 - x1 * y0
        poly_area = abs(signed_area) / 2.0
        box_area = max(width * height, 1e-6)

        arcs = shape_meta.get("arcs", [])
        if on_corners and len(uniq) == 4 and abs(poly_area - box_area) / box_area < 0.01:
            is_rect = True
            shape = "rectangle"
            reason = None
        elif on_edges and len(uniq) <= 8 and len(arcs) >= 1:
            # Verify quarter-circle corner arcs and consistent corner radius
            radii = [a["radius_mm"] for a in arcs if 75.0 <= abs(a["sweep_deg"]) <= 105.0]
            if len(radii) == len(arcs) and radii:
                avg_r = sum(radii) / len(radii)
                max_dev = max(abs(r - avg_r) for r in radii)
                # Area check: octagon approximating rounded rect has area = W*H - 2*r^2 (for 4 corners)
                expected_poly_area = box_area - 0.5 * len(radii) * (avg_r ** 2)
                area_err = abs(poly_area - expected_poly_area) / box_area
                if max_dev <= 0.3 and avg_r < min(width, height) / 2.0 and area_err < 0.03:
                    is_rect = True
                    shape = "rounded_rectangle"
                    corner_r = round(avg_r, 4)
                    reason = None
                else:
                    is_rect = False
                    shape = "non_rectangular_polygon"
                    reason = "Board outline arcs do not form a uniform rounded rectangle (not supported in v1)."
            else:
                is_rect = False
                shape = "non_rectangular_polygon"
                reason = "Board outline contains non-corner arcs (not supported in v1)."
        else:
            is_rect = False
            shape = "non_rectangular_polygon"
            reason = (
                f"Non-rectangular board outline detected ({len(uniq)} vertices, "
                f"area ratio {poly_area / box_area:.2f}); v1 supports rectangular and rounded-rectangular boards only."
            )

    return {
        "supported": is_rect,
        "shape": shape,
        "corner_radius_mm": round(corner_r, 4),
        "vertex_count": len(uniq),
        "min_x_mm": round(min_x, 4),
        "max_x_mm": round(max_x, 4),
        "min_y_mm": round(min_y, 4),
        "max_y_mm": round(max_y, 4),
        "width_mm": round(width, 4),
        "height_mm": round(height, 4),
        "reason": reason,
    }


def compute_footprint_geometry(fp_doc: dict[str, Any]) -> dict[str, Any]:
    """Compute local XY bounding box (pads + silkscreen + assembly), signal centroid, and round holes."""
    all_pts: list[tuple[float, float]] = []
    signal_pads: list[tuple[float, float, str]] = []
    mech_pads: list[tuple[float, float, str]] = []
    round_holes: list[dict[str, Any]] = []

    for head, body in fp_doc["active"]:
        t = head.get("type")
        if t == "PAD":
            cx = float(body.get("centerX", 0)) * MIL_TO_MM
            cy = float(body.get("centerY", 0)) * MIL_TO_MM
            pdef = body.get("defaultPad") or {}
            pw = float(pdef.get("width", 0)) * MIL_TO_MM
            ph = float(pdef.get("height", 0)) * MIL_TO_MM
            all_pts.extend([(cx - pw / 2, cy - ph / 2), (cx + pw / 2, cy + ph / 2)])
            hole = body.get("hole") or {}
            hw = float(hole.get("width", 0) or 0) * MIL_TO_MM
            has_hole = hw > 0
            num = str(body.get("num", ""))
            if has_hole or body.get("layerId") == 12:
                mech_pads.append((cx, cy, num))
                if hole.get("holeType") == "ROUND" and hw > 0:
                    round_holes.append({
                        "cx_mm": cx,
                        "cy_mm": cy,
                        "drill_mm": round(hw, 4),
                        "pad_mm": round(max(pw, ph), 4),
                        "plated": bool(body.get("plated", False)),
                    })
            else:
                signal_pads.append((cx, cy, num))
        elif t == "POLY" and body.get("layerId") in (3, 4, 9, 10, 11, 13, 14):
            pts, _ = extract_poly_points_mm(body.get("path", []))
            all_pts.extend(pts)

    if not all_pts:
        return {"local_bbox_mm": None, "signal_pad_centroid_mm": None, "pad_count": 0, "round_holes": round_holes}

    xs = [p[0] for p in all_pts]
    ys = [p[1] for p in all_pts]
    sig_c = None
    if signal_pads:
        sig_c = (
            round(sum(p[0] for p in signal_pads) / len(signal_pads), 4),
            round(sum(p[1] for p in signal_pads) / len(signal_pads), 4),
        )
    return {
        "local_bbox_mm": {
            "min_x": round(min(xs), 4),
            "max_x": round(max(xs), 4),
            "min_y": round(min(ys), 4),
            "max_y": round(max(ys), 4),
            "w": round(max(xs) - min(xs), 4),
            "h": round(max(ys) - min(ys), 4),
        },
        "signal_pad_centroid_mm": sig_c,
        "pad_count": len(signal_pads) + len(mech_pads),
        "round_holes": round_holes,
    }


def classify_component(designator: str, attrs: dict[str, Any], fp_title: str, fp_geom: dict[str, Any]) -> str:
    des = designator.upper()
    fp_low = fp_title.lower()
    primary_text = " ".join(
        str(x or "")
        for x in [
            designator,
            fp_title,
            attrs.get("LCSC Part Name"),
            attrs.get("Connector Type"),
            attrs.get("3D Model Title"),
        ]
    ).lower()

    if (
        (any(k in primary_text for k in ["mountinghole", "mounting_hole", "定位孔", "安装孔", "螺丝孔"]) or re.match(r"^(H|MH)\d+$", des))
        and len(fp_geom.get("round_holes", [])) == 1
        and fp_geom["round_holes"][0]["drill_mm"] >= 1.8
    ):
        return "mounting_hole"

    is_ic_pkg = any(k in fp_low for k in ["qfn", "lqfp", "tqfp", "bga", "soic", "sop-", "ssop", "tssop", "sot-", "dfn", "wson", "dip-"])
    if is_ic_pkg and re.match(r"^(U|IC)\d+", des):
        return "ic"

    if any(k in primary_text for k in ["cr2032", "cr1220", "18650", "battery", "batt", "电池座", "电池盒", "coin cell"]) or re.match(r"^(BT|BAT)\d+", des):
        return "battery_holder"
    if any(k in primary_text for k in ["cap-th", "cp-th", "cap-smd_bd", "电解电容", "electrolytic", "alum cap"]):
        return "electrolytic_cap"
    if "type-c" in primary_text or "usb-c" in primary_text or "usb_c" in primary_text:
        return "usb_c"
    if "usb" in primary_text and any(k in primary_text for k in ["conn", "母", "receptacle", "micro", "mini", "接口"]):
        return "usb"
    if any(k in primary_text for k in ["轻触开关", "拨动开关", "slide switch", "tact", "switch", "button", "按键", "ss-12", "sk-12"]) or re.match(r"^(SW|KEY|BTN|K)\d+", des):
        return "button"
    if "led" in primary_text or "发光二极管" in primary_text or re.match(r"^LED\d*", des):
        return "led"
    if any(k in primary_text for k in ["排针", "排母", "pin header", "pinheader", "header", "hdr-", "xh2.54", "ph2.0", "sh1.0", "jst", "牛角"]):
        return "header"
    if re.match(r"^(R|C|L|FB|RN|RP)\d+", des) or re.match(r"^[rcl]0[2468]0[1235]", fp_low):
        return "passive"
    if re.match(r"^(U|IC|Q|D|Y|X)\d+", des):
        return "ic"
    if re.match(r"^(J|P|CN|CON|USB)\d+", des):
        return "connector"
    return "unknown"


def is_side_mount_switch(attrs: dict[str, Any], fp_title: str) -> bool:
    """Detect side-actuated board-edge slide/tactile switches that need a sidewall slot."""
    text = " ".join(
        str(x or "")
        for x in [
            fp_title,
            attrs.get("LCSC Part Name"),
            attrs.get("Mounting Type"),
            attrs.get("3D Model Title"),
            attrs.get("Switch Type"),
        ]
    ).lower()
    return any(
        k in text
        for k in ("side", "侧按", "侧推", "拨动开关", "slide switch", "ss-12", "sk-12", "right-angle", "right angle", "卧贴")
    )


def infer_header_orientation(attrs: dict[str, Any], fp_title: str) -> str:
    """Distinguish vertical (直插) vs horizontal/right-angle (弯针/卧贴) pin headers."""
    text = f"{fp_title} {attrs.get('LCSC Part Name', '')} {attrs.get('Mounting Type', '')}".lower()
    if any(k in text for k in ["-h-", "_h_", "卧贴", "弯针", "right-angle", "right angle", "horizontal"]):
        return "horizontal"
    return "vertical"


def extract_height_mm(
    category: str,
    attrs: dict[str, Any],
    fp_title: str,
    header_orientation: str | None = None,
) -> dict[str, Any]:
    """Extract component height with strict provenance; never silently guess."""
    if category == "mounting_hole":
        return {"height_mm": 0.0, "source": "mechanical_hole", "estimated_needs_confirmation": False}

    for key in ("Height", "Switch Height", "Body Height", "Component Height", "高度", "Height - Seated (Max)"):
        val = attrs.get(key)
        if val:
            m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*mm", str(val), re.I)
            if m:
                return {
                    "height_mm": float(m.group(1)),
                    "source": f"device_attr:{key}",
                    "estimated_needs_confirmation": False,
                }

    for field_name, s in (("3D Model Title", attrs.get("3D Model Title", "")), ("Footprint", fp_title)):
        if s:
            m = re.search(r"[-_]H([0-9]+(?:\.[0-9]+)?)(?:$|[-_a-zA-Z])", str(s))
            if m:
                return {
                    "height_mm": float(m.group(1)),
                    "source": f"parsed_name:{field_name}",
                    "estimated_needs_confirmation": False,
                }

    if category == "header" and header_orientation == "horizontal":
        return {
            "height_mm": 4.50,
            "source": "category_default:header_horizontal (Typical horizontal/right-angle pin header)",
            "estimated_needs_confirmation": True,
        }

    default_h, reason = ESTIMATED_HEIGHT_DEFAULTS_MM.get(category, ESTIMATED_HEIGHT_DEFAULTS_MM["unknown"])
    return {
        "height_mm": default_h,
        "source": f"category_default:{category} ({reason})",
        "estimated_needs_confirmation": True,
    }


def resolve_board_thickness_mm(layer_phys_records: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    """Resolve total PCB thickness (mm) from LAYER_PHYS records.

    Handles both:
    - Official TLayerPhys schema (0.1 mm disk unit: thickness / 10.0, e.g. 16.0 -> 1.6 mm,
      copper 1oz ~ 0.35, FR4 core ~ 12.6-15.1).
    - Real JLCEDA Pro client files written in mil (thickness * 0.0254, e.g. 62.994 -> 1.6 mm,
      copper 1oz ~ 1.378, FR4 core ~ 41.9-59.4).
    """
    entries: list[tuple[int | None, str, float]] = []
    for head, body in layer_phys_records:
        raw_th = body.get("thickness")
        if raw_th is None or raw_th == "":
            continue
        try:
            th = float(raw_th)
        except (TypeError, ValueError):
            continue
        if th <= 0.0:
            continue
        lid = None
        rec_id = head.get("id")
        if isinstance(rec_id, str) and rec_id.startswith("["):
            try:
                parsed = json.loads(rec_id)
                if isinstance(parsed, list) and len(parsed) >= 2:
                    lid = int(parsed[1])
            except Exception:
                pass
        elif isinstance(rec_id, list) and len(rec_id) >= 2:
            try:
                lid = int(rec_id[1])
            except Exception:
                pass
        mat = str(body.get("material") or "")
        entries.append((lid, mat, th))

    if not entries:
        return {
            "thickness_mm": 1.6,
            "thickness_estimated": True,
            "thickness_unit_detected": "default_fallback",
        }

    total_raw = sum(th for _, _, th in entries)
    copper_vals = [th for lid, _, th in entries if lid in (1, 2)]
    has_mil_text_hint = any("mil" in mat.lower() for _, mat, _ in entries)

    # Check explicit unit hints and copper layer magnitudes when available:
    # - Explicit "mil" in material text (>= 10.0 mil ~= 0.25 mm+ thin/standard boards) -> mil_legacy.
    # - In 0.1 mm schema: 0.5oz..2oz copper is 0.175..0.70 (typically 0.35 for 1oz).
    # - In client mil format: 1oz copper is ~1.378 mil and total stackup for >=0.8mm PCB is >=28.0.
    if has_mil_text_hint and total_raw >= 10.0:
        unit = "mil_legacy"
        thickness_mm = round(total_raw * MIL_TO_MM, 4)
    elif copper_vals and all(0.05 <= c <= 0.85 for c in copper_vals) and total_raw <= 35.0:
        unit = "0.1mm_schema"
        thickness_mm = round(total_raw / 10.0, 4)
    elif copper_vals and all(1.0 <= c <= 3.5 for c in copper_vals) and total_raw >= 28.0:
        unit = "mil_legacy"
        thickness_mm = round(total_raw * MIL_TO_MM, 4)
    elif total_raw <= 35.0:
        # Up to 35.0 in 0.1mm -> up to 3.50 mm thick boards; real mil boards with copper layers hit the branch above
        unit = "0.1mm_schema"
        thickness_mm = round(total_raw / 10.0, 4)
    else:
        # >35.0 in mil -> >0.89 mm (e.g. 62.994 -> 1.60 mm), whereas in 0.1mm 63.0 would be 6.3 mm
        unit = "mil_legacy"
        thickness_mm = round(total_raw * MIL_TO_MM, 4)

    return {
        "thickness_mm": thickness_mm,
        "thickness_estimated": False,
        "thickness_unit_detected": unit,
    }


def parse_project(input_path: str | Path) -> dict[str, Any]:
    """Parse an .eprj3 / .epro2 / .epcb2 input into a decoupled board_geometry.json dict."""
    path = Path(input_path)
    proj_name, source_file, docs = load_project_docs(path)

    footprints_by_uuid: dict[str, dict[str, Any]] = {}
    devices_by_uuid: dict[str, dict[str, Any]] = {}
    pcb_docs: list[dict[str, Any]] = []

    for doc in docs:
        dt = doc["docType"]
        uid = str(doc["uuid"] or "")
        if dt == "FOOTPRINT":
            footprints_by_uuid[uid] = doc
            if "_" in uid:
                footprints_by_uuid[uid.split("_", 1)[1]] = doc
        elif dt == "DEVICE":
            devices_by_uuid[uid] = doc
            if "_" in uid:
                devices_by_uuid[uid.split("_", 1)[1]] = doc
        elif dt == "PCB":
            pcb_docs.append(doc)

    if not pcb_docs:
        raise ProjectParseError(f"No PCB DOCHEAD found in {source_file}")

    pcb_doc = max(pcb_docs, key=lambda d: sum(1 for h, _ in d["active"] if h.get("type") == "COMPONENT"))

    # 1. Board thickness from LAYER_PHYS (supports both official 0.1mm schema and client mil output)
    layer_phys_records = [
        (head, body) for head, body in pcb_doc["active"] if head.get("type") == "LAYER_PHYS"
    ]
    thickness_info = resolve_board_thickness_mm(layer_phys_records)

    # 2. Board outline (BOARD singleton or layer 11 POLY)
    outline_pts: list[tuple[float, float]] = []
    shape_meta: dict[str, Any] = {}
    outline_source = None
    for head, body in pcb_doc["active"]:
        if head.get("type") == "BOARD" and body.get("path"):
            outline_pts, shape_meta = extract_poly_points_mm(body["path"][0])
            outline_source = "BOARD"
            break
    if not outline_pts:
        layer11_polys = [
            (head, body) for head, body in pcb_doc["active"]
            if head.get("type") == "POLY" and body.get("layerId") == 11
        ]
        layer11_polys.sort(key=lambda hb: 0 if hb[1].get("polyType") == "BOARD_OUTLINE" else 1)
        if layer11_polys:
            _, body = layer11_polys[0]
            outline_pts, shape_meta = extract_poly_points_mm(body.get("path", []))
            outline_source = f"POLY:layer11:{body.get('polyType', 'NORMAL')}"

    board_info = analyze_outline(outline_pts, shape_meta)
    board_info["source"] = outline_source
    board_info["thickness_mm"] = thickness_info["thickness_mm"]
    board_info["thickness_estimated"] = thickness_info["thickness_estimated"]
    board_info["thickness_unit_detected"] = thickness_info["thickness_unit_detected"]

    bx0 = float(board_info.get("min_x_mm", 0.0))
    bx1 = float(board_info.get("max_x_mm", 0.0))
    by0 = float(board_info.get("min_y_mm", 0.0))
    by1 = float(board_info.get("max_y_mm", 0.0))

    # 3. Standalone mounting holes
    mounting_holes: list[dict[str, Any]] = []
    for head, body in pcb_doc["active"]:
        if head.get("type") == "PAD":
            hole = body.get("hole") or {}
            drill_d = float(hole.get("width", 0) or 0) * MIL_TO_MM
            if body.get("layerId") == 12 and hole.get("holeType") == "ROUND" and drill_d >= 1.8:
                cx = round(float(body["centerX"]) * MIL_TO_MM, 4)
                cy = round(float(body["centerY"]) * MIL_TO_MM, 4)
                pdef = body.get("defaultPad") or {}
                pad_d = round(float(pdef.get("width", 0)) * MIL_TO_MM, 4)
                mounting_holes.append({
                    "id": head.get("id"),
                    "source": "standalone_pad",
                    "name": str(body.get("num", "")),
                    "x_mm": cx,
                    "y_mm": cy,
                    "drill_diameter_mm": round(drill_d, 4),
                    "pad_diameter_mm": pad_d,
                    "plated": bool(body.get("plated", False)),
                    "net": body.get("netName", ""),
                })

    # 4. Component ATTR map
    comp_attrs_pcb: dict[str, dict[str, str]] = {}
    for head, body in pcb_doc["active"]:
        if head.get("type") == "ATTR" and body.get("parentId"):
            comp_attrs_pcb.setdefault(body["parentId"], {})[body.get("key", "")] = body.get("value", "")

    # 5. Components + footprint-based mounting holes
    components: list[dict[str, Any]] = []
    for head, body in pcb_doc["active"]:
        if head.get("type") != "COMPONENT":
            continue
        cid = head.get("id")
        cx = round(float(body["x"]) * MIL_TO_MM, 4)
        cy = round(float(body["y"]) * MIL_TO_MM, 4)
        angle = float(body.get("angle", 0))
        side = "top" if body.get("layerId") == 1 else "bottom"

        pcb_attrs = comp_attrs_pcb.get(cid, {})
        dev_ref_raw = (body.get("attrs") or {}).get("DeviceName", "{}")
        dev_ref = json.loads(dev_ref_raw) if isinstance(dev_ref_raw, str) else dev_ref_raw
        dev_uuid = dev_ref.get("uuid") or pcb_attrs.get("Device")
        dev_doc = devices_by_uuid.get(dev_uuid) if dev_uuid else None
        dev_meta_attrs: dict[str, Any] = {}
        dev_title = dev_ref.get("name")
        if dev_doc:
            for dh, db in dev_doc["active"]:
                if dh.get("type") == "META":
                    dev_meta_attrs = dict(db.get("attributes", {}))
                    if not dev_title:
                        dev_title = db.get("title")
                    break
        for k, v in pcb_attrs.items():
            if v not in (None, ""):
                dev_meta_attrs.setdefault(k, v)
                if k in ("3D Model Title", "3D Model", "Height"):
                    dev_meta_attrs[k] = v

        fp_ref_raw = dev_meta_attrs.get("FootprintName") or (body.get("attrs") or {}).get("FootprintName", "{}")
        fp_ref = json.loads(fp_ref_raw) if isinstance(fp_ref_raw, str) else fp_ref_raw
        fp_uuid = pcb_attrs.get("Footprint") or fp_ref.get("uuid") or dev_meta_attrs.get("Footprint")
        fp_doc = footprints_by_uuid.get(fp_uuid) if fp_uuid else None
        fp_title = fp_ref.get("name", "")
        if not fp_title and fp_doc:
            for fh, fb in fp_doc["active"]:
                if fh.get("type") == "META":
                    fp_title = fb.get("title", "")
                    break
        fp_geom = compute_footprint_geometry(fp_doc) if fp_doc else {
            "local_bbox_mm": None, "signal_pad_centroid_mm": None, "pad_count": 0, "round_holes": []
        }

        world_bbox = None
        if fp_geom["local_bbox_mm"]:
            lb = fp_geom["local_bbox_mm"]
            corners = [
                (lb["min_x"], lb["min_y"]),
                (lb["max_x"], lb["min_y"]),
                (lb["max_x"], lb["max_y"]),
                (lb["min_x"], lb["max_y"]),
            ]
            wpts = [(cx + rx, cy + ry) for rx, ry in (rotate_point(px, py, angle) for px, py in corners)]
            wxs = [p[0] for p in wpts]
            wys = [p[1] for p in wpts]
            world_bbox = {
                "min_x": round(min(wxs), 4),
                "max_x": round(max(wxs), 4),
                "min_y": round(min(wys), 4),
                "max_y": round(max(wys), 4),
                "w_x": round(max(wxs) - min(wxs), 4),
                "w_y": round(max(wys) - min(wys), 4),
            }

        designator = (
            pcb_attrs.get("Designator")
            or (body.get("attrs") or {}).get("Designator")
            or cid
        )
        category = classify_component(designator, dev_meta_attrs, fp_title, fp_geom)
        header_orientation = infer_header_orientation(dev_meta_attrs, fp_title) if category == "header" else None
        height_info = extract_height_mm(category, dev_meta_attrs, fp_title, header_orientation=header_orientation)

        if category == "mounting_hole" and fp_geom["round_holes"]:
            rh = fp_geom["round_holes"][0]
            rx, ry = rotate_point(rh["cx_mm"], rh["cy_mm"], angle)
            mounting_holes.append({
                "id": cid,
                "source": "component_footprint",
                "name": designator,
                "x_mm": round(cx + rx, 4),
                "y_mm": round(cy + ry, 4),
                "drill_diameter_mm": rh["drill_mm"],
                "pad_diameter_mm": rh["pad_mm"],
                "plated": rh["plated"],
                "net": "",
            })

        facing_edge = None
        facing_detail = None
        needs_side_edge = (
            category in ("usb_c", "usb", "connector")
            or (category == "button" and is_side_mount_switch(dev_meta_attrs, fp_title))
        )
        if needs_side_edge and world_bbox and board_info.get("supported"):
            edge_dists = {
                "left": abs(world_bbox["min_x"] - bx0),
                "right": abs(bx1 - world_bbox["max_x"]),
                "bottom": abs(world_bbox["min_y"] - by0),
                "top": abs(by1 - world_bbox["max_y"]),
            }
            overhangs = {
                "left": bx0 - world_bbox["min_x"],
                "right": world_bbox["max_x"] - bx1,
                "bottom": by0 - world_bbox["min_y"],
                "top": world_bbox["max_y"] - by1,
            }
            nearest_edge = min(edge_dists, key=edge_dists.get)
            mouth_dir = None
            if fp_geom["signal_pad_centroid_mm"]:
                sx, sy = rotate_point(*fp_geom["signal_pad_centroid_mm"], angle)
                if abs(sx) > 0.2 or abs(sy) > 0.2:
                    if abs(sx) >= abs(sy):
                        mouth_dir = "left" if sx > 0 else "right"
                    else:
                        mouth_dir = "bottom" if sy > 0 else "top"
            if edge_dists[nearest_edge] <= 3.0 or overhangs[nearest_edge] > 0:
                facing_edge = mouth_dir if (mouth_dir and edge_dists[mouth_dir] <= 3.0) else nearest_edge
                facing_detail = (
                    f"pad_asymmetry={mouth_dir}, nearest_edge={nearest_edge}, "
                    f"overhang_mm={round(overhangs[facing_edge], 3)}"
                )

        components.append({
            "id": cid,
            "designator": designator,
            "device_name": dev_title,
            "lcsc_part": dev_meta_attrs.get("Supplier Part"),
            "footprint": fp_title,
            "category": category,
            "header_orientation": header_orientation,
            "side": side,
            "x_mm": cx,
            "y_mm": cy,
            "rotation_deg": angle,
            "world_bbox_mm": world_bbox,
            "facing_edge": facing_edge,
            "facing_detail": facing_detail,
            "height": height_info,
            "has_model3d_ref": bool(dev_meta_attrs.get("3D Model")),
            "model3d_title": dev_meta_attrs.get("3D Model Title"),
        })

    # 6. Filter out interior plated GND/thermal holes overlapping an IC/component body
    filtered_holes: list[dict[str, Any]] = []
    rejected_holes: list[dict[str, Any]] = []
    for mh in mounting_holes:
        hx, hy = mh["x_mm"], mh["y_mm"]
        overlapping_comp = None
        if mh["source"] == "standalone_pad" and mh["plated"]:
            for c in components:
                if c["category"] == "mounting_hole" or not c.get("world_bbox_mm"):
                    continue
                bb = c["world_bbox_mm"]
                if bb["min_x"] <= hx <= bb["max_x"] and bb["min_y"] <= hy <= bb["max_y"]:
                    overlapping_comp = c["designator"]
                    break
        if overlapping_comp:
            mh_rej = dict(mh)
            mh_rej["rejected_reason"] = (
                f"Plated interior hole overlapping component {overlapping_comp} (likely thermal/GND pad)"
            )
            rejected_holes.append(mh_rej)
        else:
            filtered_holes.append(mh)

    estimated_count = sum(1 for c in components if c["height"]["estimated_needs_confirmation"])
    interfaces = [c for c in components if c["category"] in ("usb_c", "usb", "button", "led", "header", "connector")]

    return {
        "schema_version": SCHEMA_VERSION,
        "project_name": proj_name,
        "source_file": source_file,
        "board": board_info,
        "mounting_holes": filtered_holes,
        "rejected_hole_candidates": rejected_holes,
        "components": components,
        "summary": {
            "component_count": len(components),
            "mounting_hole_count": len(filtered_holes),
            "rejected_hole_count": len(rejected_holes),
            "interface_count": len(interfaces),
            "height_explicit_count": len(components) - estimated_count,
            "height_estimated_count": estimated_count,
            "max_top_height_mm": max((c["height"]["height_mm"] for c in components if c["side"] == "top"), default=0.0),
            "max_bottom_height_mm": max((c["height"]["height_mm"] for c in components if c["side"] == "bottom"), default=0.0),
        },
    }
