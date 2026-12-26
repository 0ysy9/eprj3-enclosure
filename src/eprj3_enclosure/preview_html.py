"""Standalone offline interactive 3D assembly preview generator (preview_3d.html).

Generates a single self-contained HTML5 file with embedded JSON geometry and a
zero-dependency Canvas 3D renderer (no external CDN, no fetch() / file:// CORS
issues, works completely offline in any modern browser).

Layers supported:
- PCB board slab (with mounting hole markers)
- Component envelopes split by explicit/verified height vs estimated height
- Semi-transparent lower shell (actual CadQuery STL mesh)
- Semi-transparent upper shell (actual CadQuery STL mesh)
- Mechanical Keepout zones (screw boss & inner wall clearance zones)

Controls:
- 360-degree drag orbit, wheel zoom, camera presets (Iso / Top / Front / Side)
- Assembly / Z-axis explode slider (0..30 mm)
- Per-layer visibility toggles & shell opacity slider
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import trimesh

from .config import EnclosureConfig
from .writeback import build_keepout_specs

MIL_TO_MM = 0.0254


def _mesh_to_indexed_triangles(stl_path: Path, max_faces: int = 3500) -> dict[str, Any]:
    """Extract compact rounded vertices and face indices from an STL mesh."""
    mesh = trimesh.load(str(stl_path), force="mesh")
    verts = [[round(float(x), 3), round(float(y), 3), round(float(z), 3)] for x, y, z in mesh.vertices]
    faces_raw = mesh.faces
    # Subsample only if unexpectedly huge, preserving full fidelity for normal enclosures
    step = max(1, len(faces_raw) // max_faces) if len(faces_raw) > max_faces else 1
    faces = [[int(f[0]), int(f[1]), int(f[2])] for f in faces_raw[::step]]
    return {
        "vertices": verts,
        "faces": faces,
        "total_faces": int(len(faces_raw)),
    }


def _extract_scene_payload(
    geom: dict[str, Any],
    cfg: EnclosureConfig,
    report: dict[str, Any],
    lower_stl: Path,
    upper_stl: Path,
) -> dict[str, Any]:
    board = geom["board"]
    bx0 = float(board["min_x_mm"])
    by0 = float(board["min_y_mm"])
    bw = float(board["width_mm"])
    bh = float(board["height_mm"])
    pcb_t = float(board["thickness_mm"])
    board_r = float(board.get("corner_radius_mm", 0.0))

    overrides = cfg.height_overrides_mm or {}
    comp_boxes: list[dict[str, Any]] = []
    for c in geom.get("components", []):
        if c["category"] == "mounting_hole":
            continue
        bb = c.get("world_bbox_mm")
        h_info = dict(c["height"])
        if c["designator"] in overrides:
            h_info["height_mm"] = float(overrides[c["designator"]])
            h_info["source"] = "user_config_override"
            h_info["estimated_needs_confirmation"] = False
        comp_h = float(h_info["height_mm"])
        if not bb or comp_h <= 0:
            continue
        x0 = round(float(bb["min_x"]) - bx0, 3)
        y0 = round(float(bb["min_y"]) - by0, 3)
        x1 = round(float(bb["max_x"]) - bx0, 3)
        y1 = round(float(bb["max_y"]) - by0, 3)
        z0 = pcb_t if c["side"] == "top" else -comp_h
        z1 = pcb_t + comp_h if c["side"] == "top" else 0.0
        comp_boxes.append({
            "designator": c["designator"],
            "category": c["category"],
            "side": c["side"],
            "estimated": bool(h_info["estimated_needs_confirmation"]),
            "height_mm": round(comp_h, 3),
            "source": h_info["source"],
            "box": [x0, y0, round(z0, 3), x1, y1, round(z1, 3)],
        })

    holes = [
        {
            "name": mh.get("name", ""),
            "x": round(float(mh["x_mm"]) - bx0, 3),
            "y": round(float(mh["y_mm"]) - by0, 3),
            "d": round(float(mh["drill_diameter_mm"]), 3),
        }
        for mh in geom.get("mounting_holes", [])
    ]

    # Convert Keepout specs (mil) to normalized PCB mm rectangles (including snap_ledge bottom ledges & top ribs)
    keepouts: list[dict[str, Any]] = []
    for spec in build_keepout_specs(geom, cfg, retention=report.get("retention")):
        r = spec["rect_mil"]
        if len(r) >= 5 and r[0] == "R":
            tlx = float(r[1]) * MIL_TO_MM - bx0
            tly = float(r[2]) * MIL_TO_MM - by0
            w = float(r[3]) * MIL_TO_MM
            h = float(r[4]) * MIL_TO_MM
            keepouts.append({
                "label": spec["label"],
                "layer": spec["layer"],
                "rect": [round(tlx, 3), round(tly - h, 3), round(tlx + w, 3), round(tly, 3)],
            })

    # Extract independent highlight overlays for auto-repaired & retention features
    wall = float((report.get("expected_dims") or {}).get("effective_wall_thickness_mm", cfg.wall_thickness_mm))
    xy_clr = float(cfg.xy_clearance_mm)
    feature_highlights: list[dict[str, Any]] = []
    for c in report.get("cutouts") or []:
        ctype = str(c.get("type", ""))
        if not ctype.startswith("side_wall_"):
            continue
        edge = ctype.replace("side_wall_", "")
        half_w = float(c.get("width_mm", 4.0)) / 2.0
        center_pos = float(c.get("center_along_wall_mm", bh / 2.0 if edge in ("left", "right") else bw / 2.0))
        z0, z1 = [float(v) for v in c.get("z_range_mm", [pcb_t, pcb_t + 3.0])]

        def _wall_box(pad_w: float, pad_z: float, outer_only: bool) -> list[float]:
            if edge == "left":
                x0 = -xy_clr - wall - 0.15
                x1 = (-xy_clr - wall + 0.65) if outer_only else (-xy_clr + 0.1)
                return [round(x0, 3), round(center_pos - half_w - pad_w, 3), round(z0 - pad_z, 3), round(x1, 3), round(center_pos + half_w + pad_w, 3), round(z1 + pad_z, 3)]
            if edge == "right":
                x0 = (bw + xy_clr + wall - 0.65) if outer_only else (bw + xy_clr - 0.1)
                x1 = bw + xy_clr + wall + 0.15
                return [round(x0, 3), round(center_pos - half_w - pad_w, 3), round(z0 - pad_z, 3), round(x1, 3), round(center_pos + half_w + pad_w, 3), round(z1 + pad_z, 3)]
            if edge == "bottom":
                y0 = -xy_clr - wall - 0.15
                y1 = (-xy_clr - wall + 0.65) if outer_only else (-xy_clr + 0.1)
                return [round(center_pos - half_w - pad_w, 3), round(y0, 3), round(z0 - pad_z, 3), round(center_pos + half_w + pad_w, 3), round(y1, 3), round(z1 + pad_z, 3)]
            y0 = (bh + xy_clr + wall - 0.65) if outer_only else (bh + xy_clr - 0.1)
            y1 = bh + xy_clr + wall + 0.15
            return [round(center_pos - half_w - pad_w, 3), round(y0, 3), round(z0 - pad_z, 3), round(center_pos + half_w + pad_w, 3), round(y1, 3), round(z1 + pad_z, 3)]

        if c.get("bridge_downgraded_to_open_notch"):
            feature_highlights.append({
                "kind": "bridge_downgrade",
                "label": f"U形降级槽:{c['designator']}",
                "box": _wall_box(0.0, 0.0, outer_only=False),
            })
        if c.get("plug_relief"):
            rm = float(c["plug_relief"].get("margin_mm", 0.8))
            feature_highlights.append({
                "kind": "plug_relief",
                "label": f"插头避让沉槽:{c['designator']}",
                "box": _wall_box(rm, rm, outer_only=True),
            })

    ret = report.get("retention") or {}
    for key, label_prefix in (("hold_down_ribs", "压筋"), ("pcb_ledges", "限位台阶")):
        for item in ret.get(key) or []:
            if item.get("status") == "added" and item.get("xy_bounds_mm") and item.get("z_range_mm"):
                x0, y0, x1, y1 = [round(float(v), 3) for v in item["xy_bounds_mm"]]
                z0, z1 = [round(float(v), 3) for v in item["z_range_mm"]]
                feature_highlights.append({
                    "kind": "retention_zone",
                    "label": f"{label_prefix}:{item.get('corner', '')}",
                    "box": [x0, y0, z0, x1, y1, z1],
                })

    mesh_overhang = (report.get("printability_check") or {}).get("mesh_overhang_check")

    return {
        "project_name": geom.get("project_name", "enclosure"),
        "verification_mode": report.get("verification_mode", "digital_only"),
        "digital_verification_pass": bool(report.get("digital_verification_pass", False)),
        "expected_dims": report.get("expected_dims", {}),
        "mesh_overhang_check": mesh_overhang,
        "estimated_height_count": sum(1 for c in comp_boxes if c["estimated"]),
        "verified_height_count": sum(1 for c in comp_boxes if not c["estimated"]),
        "board": {
            "w": round(bw, 3),
            "h": round(bh, 3),
            "t": round(pcb_t, 3),
            "corner_r": round(board_r, 3),
        },
        "mounting_holes": holes,
        "components": comp_boxes,
        "keepouts": keepouts,
        "feature_highlights": feature_highlights,
        "lower_shell": _mesh_to_indexed_triangles(lower_stl),
        "upper_shell": _mesh_to_indexed_triangles(upper_stl),
    }


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>__TITLE__ — 3D 装配数字预览 (eprj3-enclosure)</title>
<style>
  :root {
    --bg: #0f172a;
    --panel: #1e293b;
    --border: #334155;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --ok: #22c55e;
    --warn: #ef4444;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans SC", sans-serif;
    background: var(--bg);
    color: var(--text);
    display: flex;
    height: 100vh;
    overflow: hidden;
  }
  #sidebar {
    width: 310px;
    min-width: 280px;
    background: var(--panel);
    border-right: 1px solid var(--border);
    padding: 16px;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  h1 { font-size: 16px; margin: 0 0 4px 0; color: #f8fafc; word-break: break-all; }
  .sub { font-size: 12px; color: var(--muted); margin: 0; }
  .badge {
    display: inline-block;
    padding: 3px 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
    margin-top: 6px;
  }
  .badge-pass { background: rgba(34,197,94,0.18); color: #4ade80; border: 1px solid rgba(34,197,94,0.4); }
  .badge-fail { background: rgba(239,68,68,0.18); color: #f87171; border: 1px solid rgba(239,68,68,0.4); }
  .card {
    background: rgba(15,23,42,0.55);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px;
  }
  .card h2 { font-size: 12px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--accent); margin: 0 0 10px 0; }
  label.toggle {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 13px;
    margin: 6px 0;
    cursor: pointer;
    user-select: none;
  }
  .swatch { width: 12px; height: 12px; border-radius: 3px; display: inline-block; flex-shrink: 0; }
  .slider-row { margin: 8px 0; }
  .slider-row .top { display: flex; justify-content: space-between; font-size: 12px; margin-bottom: 4px; }
  input[type=range] { width: 100%; accent-color: var(--accent); }
  .btn-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
  button {
    background: #334155;
    color: var(--text);
    border: 1px solid #475569;
    border-radius: 6px;
    padding: 5px 9px;
    font-size: 12px;
    cursor: pointer;
  }
  button:hover { background: #475569; }
  .kv { display: flex; justify-content: space-between; font-size: 12px; padding: 3px 0; border-bottom: 1px dashed rgba(148,163,184,0.15); }
  .kv:last-child { border-bottom: none; }
  .kv span:first-child { color: var(--muted); }
  #viewport {
    flex: 1;
    position: relative;
    display: flex;
    flex-direction: column;
  }
  #canvas { width: 100%; height: 100%; display: block; cursor: grab; }
  #canvas:active { cursor: grabbing; }
  #hud {
    position: absolute;
    bottom: 12px;
    left: 14px;
    background: rgba(15,23,42,0.82);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 11px;
    color: var(--muted);
    pointer-events: none;
  }
  #note-offline {
    font-size: 11px;
    color: var(--muted);
    line-height: 1.45;
  }
</style>
</head>
<body>
<aside id="sidebar">
  <div>
    <h1 id="proj-title">eprj3-enclosure</h1>
    <p class="sub">单文件离线 3D 装配数字预览（纯数字验证）</p>
    <div id="status-badge"></div>
  </div>

  <div class="card">
    <h2>Z 轴爆炸视图 / 视角</h2>
    <div class="slider-row">
      <div class="top"><span>爆炸间距 (Z)</span><strong id="explode-val">10.0 mm</strong></div>
      <input id="explode-slider" type="range" min="0" max="32" step="0.5" value="10" />
    </div>
    <div class="slider-row">
      <div class="top"><span>外壳透明度</span><strong id="alpha-val">55%</strong></div>
      <input id="alpha-slider" type="range" min="15" max="95" step="5" value="55" />
    </div>
    <div class="btn-row">
      <button id="btn-assemble">合并装配</button>
      <button id="btn-explode">爆炸视图</button>
      <button id="btn-print-bed">倒扣打印摆放</button>
      <button id="btn-iso">等轴测</button>
      <button id="btn-top">俯视</button>
      <button id="btn-front">正视</button>
      <button id="btn-side">侧视</button>
    </div>
  </div>

  <div class="card">
    <h2>图层开关</h2>
    <label class="toggle"><input type="checkbox" id="ly-pcb" checked /><span class="swatch" style="background:#16a34a"></span>PCB 板体 &amp; 安装孔</label>
    <label class="toggle"><input type="checkbox" id="ly-comp-ok" checked /><span class="swatch" style="background:#06b6d4"></span>器件包络（明确高度 <span id="cnt-ok">0</span>）</label>
    <label class="toggle"><input type="checkbox" id="ly-comp-est" checked /><span class="swatch" style="background:#ef4444"></span>器件包络（估算高度 <span id="cnt-est">0</span>，需确认）</label>
    <label class="toggle"><input type="checkbox" id="ly-upper" checked /><span class="swatch" style="background:#f59e0b"></span>半透明上壳 (top_shell)</label>
    <label class="toggle"><input type="checkbox" id="ly-lower" checked /><span class="swatch" style="background:#3b82f6"></span>半透明下壳 (bottom_shell)</label>
    <label class="toggle"><input type="checkbox" id="ly-keepout" checked /><span class="swatch" style="background:#d946ef"></span>Keepout 禁布区（螺柱/压筋/内壁）</label>
    <label class="toggle"><input type="checkbox" id="ly-highlights" checked /><span class="swatch" style="background:#a3e635"></span>DFM 修复与压筋高亮 (<span id="cnt-hi">0</span>)</label>
  </div>

  <div class="card">
    <h2>几何摘要</h2>
    <div id="summary-kv"></div>
  </div>

  <p id="note-offline">
    本页面所有 3D 网格与几何数据均内嵌于单个 HTML 文件，采用零外部依赖 Canvas 3D 引擎渲染，可直接通过 <code>file://</code> 离线打开，无需联网或安装 CAD 软件。
  </p>
</aside>

<main id="viewport">
  <canvas id="canvas"></canvas>
  <div id="hud">左键拖拽 360° 旋转 · 滚轮缩放 · Shift+拖拽平移 · 双击重置视角</div>
</main>

<script id="scene-data" type="application/json">__SCENE_JSON__</script>
<script>
(function() {
  const SCENE = JSON.parse(document.getElementById("scene-data").textContent);

  // Populate UI metadata
  document.getElementById("proj-title").textContent = SCENE.project_name || "enclosure";
  document.getElementById("cnt-ok").textContent = SCENE.verified_height_count;
  document.getElementById("cnt-est").textContent = SCENE.estimated_height_count;
  document.getElementById("cnt-hi").textContent = (SCENE.feature_highlights || []).length;

  const badgeEl = document.getElementById("status-badge");
  const pass = SCENE.digital_verification_pass;
  badgeEl.innerHTML = `<span class="badge ${pass ? "badge-pass" : "badge-fail"}">${pass ? "数字验证 PASS" : "数字验证 FAIL"} · 纯数字估算</span>`;

  const dims = SCENE.expected_dims || {};
  const kvEl = document.getElementById("summary-kv");
  const rows = [
    ["PCB 尺寸", `${SCENE.board.w} × ${SCENE.board.h} × ${SCENE.board.t} mm`],
    ["板框形态", `${dims.board_shape || "rectangle"} (R=${SCENE.board.corner_r} mm)`],
    ["外壳外形", `${dims.outer_w_mm || "-"} × ${dims.outer_h_mm || "-"} × ${dims.assembled_total_z_mm || "-"} mm`],
    ["安装孔数", `${SCENE.mounting_holes.length}`],
    ["Keepout 区", `${SCENE.keepouts.length}`],
    ["上下壳面数", `${SCENE.upper_shell.total_faces} / ${SCENE.lower_shell.total_faces}`],
  ];
  if (SCENE.mesh_overhang_check) {
    const tu = SCENE.mesh_overhang_check.top_shell_upright;
    const ti = SCENE.mesh_overhang_check.top_shell_inverted_180;
    rows.push(["上壳悬垂 (>45°)", `正放 ${tu.overhang_area_ratio_pct}% → 倒扣 ${ti.overhang_area_ratio_pct}%`]);
  }
  kvEl.innerHTML = rows.map(([k, v]) => `<div class="kv"><span>${k}</span><strong>${v}</strong></div>`).join("");

  // Pure offline Canvas 3D renderer
  const canvas = document.getElementById("canvas");
  const ctx = canvas.getContext("2d");

  const center = [
    SCENE.board.w / 2,
    SCENE.board.h / 2,
    SCENE.board.t / 2,
  ];
  const baseRadius = Math.max(SCENE.board.w, SCENE.board.h, dims.assembled_total_z_mm || 20) * 0.9;

  const state = {
    yaw: -0.78,
    pitch: 0.52,
    zoom: 1.0,
    panX: 0,
    panY: 0,
    explode: 10.0,
    shellAlpha: 0.55,
    printBedMode: false,
    layers: {
      pcb: true,
      compOk: true,
      compEst: true,
      upper: true,
      lower: true,
      keepout: true,
      highlights: true,
    },
  };

  function meshZBounds(meshObj) {
    let zmin = Infinity, zmax = -Infinity;
    for (const v of meshObj.vertices) {
      if (v[2] < zmin) zmin = v[2];
      if (v[2] > zmax) zmax = v[2];
    }
    return [zmin, zmax];
  }
  const lowerZB = meshZBounds(SCENE.lower_shell);
  const upperZB = meshZBounds(SCENE.upper_shell);

  function resize() {
    const rect = canvas.parentElement.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.max(1, Math.floor(rect.width * dpr));
    canvas.height = Math.max(1, Math.floor(rect.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    render();
  }

  function makeBoxTris(x0, y0, z0, x1, y1, z1) {
    const v = [
      [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
      [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
    ];
    const idx = [
      [0,2,1],[0,3,2], // bottom
      [4,5,6],[4,6,7], // top
      [0,1,5],[0,5,4], // front
      [2,3,7],[2,7,6], // back
      [1,2,6],[1,6,5], // right
      [3,0,4],[3,4,7], // left
    ];
    return idx.map(([a, b, c]) => [v[a], v[b], v[c]]);
  }

  function makeQuadTris(x0, y0, x1, y1, z) {
    const a = [x0, y0, z], b = [x1, y0, z], c = [x1, y1, z], d = [x0, y1, z];
    return [[a, b, c], [a, c, d]];
  }

  // Light direction in camera space
  const lightDir = [0.38, -0.55, 0.74];

  function shadeHex(rgb, shade) {
    const r = Math.min(255, Math.max(0, Math.round(rgb[0] * shade)));
    const g = Math.min(255, Math.max(0, Math.round(rgb[1] * shade)));
    const b = Math.min(255, Math.max(0, Math.round(rgb[2] * shade)));
    return [r, g, b];
  }

  function render() {
    const rect = canvas.parentElement.getBoundingClientRect();
    const W = rect.width;
    const H = rect.height;
    ctx.clearRect(0, 0, W, H);

    const cy = Math.cos(state.yaw), sy = Math.sin(state.yaw);
    const cp = Math.cos(state.pitch), sp = Math.sin(state.pitch);
    const scale = (Math.min(W, H) * 0.44 * state.zoom) / Math.max(baseRadius, 10);
    const camDist = baseRadius * 3.8;

    function transformPt(p, dz) {
      const x = p[0] - center[0];
      const y = p[1] - center[1];
      const z = (p[2] + dz) - center[2];
      // Yaw around Z, then pitch around X
      const x1 = x * cy - y * sy;
      const y1 = x * sy + y * cy;
      const z1 = z;
      const y2 = y1 * cp - z1 * sp;
      const z2 = y1 * sp + z1 * cp;
      // Camera looks along +Y in rotated space; screen X = x1, screen Y = -z2, depth = y2
      const persp = camDist / Math.max(camDist - y2, 10);
      return [
        W / 2 + state.panX + x1 * scale * persp,
        H / 2 + state.panY - z2 * scale * persp,
        y2,
        x1, y2, z2,
      ];
    }

    const drawList = [];

    function pushMesh(meshObj, dz, rgb, alpha, strokeAlpha) {
      const verts = meshObj.vertices;
      const faces = meshObj.faces;
      const proj = new Array(verts.length);
      for (let i = 0; i < verts.length; i++) {
        proj[i] = transformPt(verts[i], dz);
      }
      for (let i = 0; i < faces.length; i++) {
        const f = faces[i];
        const a = proj[f[0]], b = proj[f[1]], c = proj[f[2]];
        // Compute camera-space normal
        const ux = b[3] - a[3], uy = b[4] - a[4], uz = b[5] - a[5];
        const vx = c[3] - a[3], vy = c[4] - a[4], vz = c[5] - a[5];
        let nx = uy * vz - uz * vy;
        let ny = uz * vx - ux * vz;
        let nz = ux * vy - uy * vx;
        const nlen = Math.hypot(nx, ny, nz);
        if (nlen < 1e-6) continue;
        nx /= nlen; ny /= nlen; nz /= nlen;
        const ndotl = Math.abs(nx * lightDir[0] + ny * lightDir[1] + nz * lightDir[2]);
        const shade = 0.42 + 0.58 * ndotl;
        const depth = (a[2] + b[2] + c[2]) / 3;
        drawList.push({ a, b, c, depth, rgb: shadeHex(rgb, shade), alpha, strokeAlpha });
      }
    }

    function pushRawTris(tris, dz, rgb, alpha, strokeAlpha) {
      for (let i = 0; i < tris.length; i++) {
        const t = tris[i];
        const a = transformPt(t[0], dz);
        const b = transformPt(t[1], dz);
        const c = transformPt(t[2], dz);
        const ux = b[3] - a[3], uy = b[4] - a[4], uz = b[5] - a[5];
        const vx = c[3] - a[3], vy = c[4] - a[4], vz = c[5] - a[5];
        let nx = uy * vz - uz * vy;
        let ny = uz * vx - ux * vz;
        let nz = ux * vy - uy * vx;
        const nlen = Math.hypot(nx, ny, nz);
        const shade = nlen > 1e-6
          ? 0.45 + 0.55 * Math.abs((nx * lightDir[0] + ny * lightDir[1] + nz * lightDir[2]) / nlen)
          : 0.7;
        const depth = (a[2] + b[2] + c[2]) / 3;
        drawList.push({ a, b, c, depth, rgb: shadeHex(rgb, shade), alpha, strokeAlpha });
      }
    }

    function pushMeshTransformed(meshObj, mapFn, rgb, alpha, strokeAlpha) {
      const verts = meshObj.vertices;
      const faces = meshObj.faces;
      const proj = new Array(verts.length);
      for (let i = 0; i < verts.length; i++) {
        proj[i] = transformPt(mapFn(verts[i]), 0);
      }
      for (let i = 0; i < faces.length; i++) {
        const f = faces[i];
        const a = proj[f[0]], b = proj[f[1]], c = proj[f[2]];
        const ux = b[3] - a[3], uy = b[4] - a[4], uz = b[5] - a[5];
        const vx = c[3] - a[3], vy = c[4] - a[4], vz = c[5] - a[5];
        let nx = uy * vz - uz * vy;
        let ny = uz * vx - ux * vz;
        let nz = ux * vy - uy * vx;
        const nlen = Math.hypot(nx, ny, nz);
        if (nlen < 1e-6) continue;
        nx /= nlen; ny /= nlen; nz /= nlen;
        const ndotl = Math.abs(nx * lightDir[0] + ny * lightDir[1] + nz * lightDir[2]);
        const shade = 0.42 + 0.58 * ndotl;
        const depth = (a[2] + b[2] + c[2]) / 3;
        drawList.push({ a, b, c, depth, rgb: shadeHex(rgb, shade), alpha, strokeAlpha });
      }
    }

    if (state.printBedMode) {
      // Side-by-side build plate view: lower shell upright (left), upper shell inverted 180° (right)
      const shiftX = (dims.outer_w_mm || SCENE.board.w) * 0.62 + 4.0;
      const bedW = shiftX + (dims.outer_w_mm || SCENE.board.w) * 0.7;
      const bedH = (dims.outer_h_mm || SCENE.board.h) * 0.85;
      pushRawTris(
        makeQuadTris(center[0] - bedW, center[1] - bedH, center[0] + bedW, center[1] + bedH, -0.05),
        0,
        [51, 65, 85],
        0.35,
        0.4,
      );
      if (state.layers.lower) {
        pushMeshTransformed(
          SCENE.lower_shell,
          (v) => [v[0] - shiftX, v[1], v[2] - lowerZB[0]],
          [59, 130, 246],
          Math.max(state.shellAlpha, 0.75),
          0.16,
        );
      }
      if (state.layers.upper) {
        pushMeshTransformed(
          SCENE.upper_shell,
          (v) => [v[0] + shiftX, 2 * center[1] - v[1], upperZB[1] - v[2]],
          [245, 158, 11],
          Math.max(state.shellAlpha, 0.75),
          0.16,
        );
      }
    } else {
      const dzLower = -state.explode;
      const dzUpper = state.explode;

      if (state.layers.lower) {
        pushMesh(SCENE.lower_shell, dzLower, [59, 130, 246], state.shellAlpha, 0.14);
      }
      if (state.layers.pcb) {
        pushRawTris(makeBoxTris(0, 0, 0, SCENE.board.w, SCENE.board.h, SCENE.board.t), 0, [22, 163, 74], 0.92, 0.25);
      }
      if (state.layers.keepout) {
        for (const ko of SCENE.keepouts) {
          const [x0, y0, x1, y1] = ko.rect;
          const koZ = ko.layer === 2 ? -0.08 : (SCENE.board.t + 0.08);
          const koRgb = ko.layer === 2 ? [168, 85, 247] : [217, 70, 239];
          pushRawTris(makeQuadTris(x0, y0, x1, y1, koZ), 0, koRgb, 0.45, 0.55);
        }
      }
      for (const comp of SCENE.components) {
        if (comp.estimated && !state.layers.compEst) continue;
        if (!comp.estimated && !state.layers.compOk) continue;
        const [x0, y0, z0, x1, y1, z1] = comp.box;
        const rgb = comp.estimated ? [239, 68, 68] : [6, 182, 212];
        pushRawTris(makeBoxTris(x0, y0, z0, x1, y1, z1), 0, rgb, 0.88, 0.35);
      }
      if (state.layers.highlights) {
        for (const hi of (SCENE.feature_highlights || [])) {
          const [x0, y0, z0, x1, y1, z1] = hi.box;
          const rgb = hi.kind === "bridge_downgrade"
            ? [163, 230, 53]
            : (hi.kind === "plug_relief" ? [45, 212, 191] : [251, 113, 133]);
          const dzHi = hi.kind === "retention_zone" ? (z1 <= 0.05 ? dzLower : dzUpper) : 0;
          pushRawTris(makeBoxTris(x0, y0, z0, x1, y1, z1), dzHi, rgb, 0.72, 0.65);
        }
      }
      if (state.layers.upper) {
        pushMesh(SCENE.upper_shell, dzUpper, [245, 158, 11], state.shellAlpha, 0.14);
      }
    }

    // Painter's algorithm: draw farthest first (smallest depth y2 first)
    drawList.sort((p, q) => p.depth - q.depth);

    for (let i = 0; i < drawList.length; i++) {
      const d = drawList[i];
      ctx.beginPath();
      ctx.moveTo(d.a[0], d.a[1]);
      ctx.lineTo(d.b[0], d.b[1]);
      ctx.lineTo(d.c[0], d.c[1]);
      ctx.closePath();
      ctx.fillStyle = `rgba(${d.rgb[0]},${d.rgb[1]},${d.rgb[2]},${d.alpha})`;
      ctx.fill();
      if (d.strokeAlpha > 0) {
        ctx.strokeStyle = `rgba(15,23,42,${d.strokeAlpha})`;
        ctx.lineWidth = 0.5;
        ctx.stroke();
      }
    }

    // Draw mounting hole crosshairs on PCB
    if (!state.printBedMode && state.layers.pcb) {
      for (const mh of SCENE.mounting_holes) {
        const p = transformPt([mh.x, mh.y, SCENE.board.t + 0.1], 0);
        ctx.beginPath();
        ctx.arc(p[0], p[1], Math.max(3, (mh.d / 2) * scale * 0.85), 0, Math.PI * 2);
        ctx.strokeStyle = "#fde047";
        ctx.lineWidth = 1.5;
        ctx.stroke();
      }
    }
  }

  // Mouse interaction
  let dragging = false, lastX = 0, lastY = 0;
  canvas.addEventListener("mousedown", (e) => { dragging = true; lastX = e.clientX; lastY = e.clientY; });
  window.addEventListener("mouseup", () => { dragging = false; });
  window.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    const dx = e.clientX - lastX, dy = e.clientY - lastY;
    lastX = e.clientX; lastY = e.clientY;
    if (e.shiftKey || e.buttons === 2) {
      state.panX += dx;
      state.panY += dy;
    } else {
      state.yaw += dx * 0.01;
      state.pitch = Math.max(-Math.PI / 2 + 0.05, Math.min(Math.PI / 2 - 0.05, state.pitch + dy * 0.01));
    }
    render();
  });
  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    state.zoom = Math.max(0.3, Math.min(4.0, state.zoom * (e.deltaY > 0 ? 0.92 : 1.08)));
    render();
  }, { passive: false });
  canvas.addEventListener("dblclick", () => {
    state.yaw = -0.78; state.pitch = 0.52; state.zoom = 1.0; state.panX = 0; state.panY = 0;
    render();
  });

  // UI bindings
  const expSlider = document.getElementById("explode-slider");
  const expVal = document.getElementById("explode-val");
  expSlider.addEventListener("input", () => {
    state.explode = parseFloat(expSlider.value);
    expVal.textContent = `${state.explode.toFixed(1)} mm`;
    render();
  });

  const alphaSlider = document.getElementById("alpha-slider");
  const alphaVal = document.getElementById("alpha-val");
  alphaSlider.addEventListener("input", () => {
    state.shellAlpha = parseInt(alphaSlider.value, 10) / 100;
    alphaVal.textContent = `${alphaSlider.value}%`;
    render();
  });

  document.getElementById("btn-assemble").onclick = () => { state.printBedMode = false; state.explode = 0; expSlider.value = "0"; expVal.textContent = "0.0 mm"; render(); };
  document.getElementById("btn-explode").onclick = () => { state.printBedMode = false; state.explode = 14; expSlider.value = "14"; expVal.textContent = "14.0 mm"; render(); };
  document.getElementById("btn-print-bed").onclick = () => { state.printBedMode = !state.printBedMode; state.yaw = -0.78; state.pitch = 0.52; render(); };
  document.getElementById("btn-iso").onclick = () => { state.yaw = -0.78; state.pitch = 0.52; render(); };
  document.getElementById("btn-top").onclick = () => { state.yaw = 0; state.pitch = Math.PI / 2 - 0.06; render(); };
  document.getElementById("btn-front").onclick = () => { state.yaw = 0; state.pitch = 0.08; render(); };
  document.getElementById("btn-side").onclick = () => { state.yaw = Math.PI / 2; state.pitch = 0.08; render(); };

  const toggles = [
    ["ly-pcb", "pcb"],
    ["ly-comp-ok", "compOk"],
    ["ly-comp-est", "compEst"],
    ["ly-upper", "upper"],
    ["ly-lower", "lower"],
    ["ly-keepout", "keepout"],
    ["ly-highlights", "highlights"],
  ];
  for (const [id, key] of toggles) {
    document.getElementById(id).addEventListener("change", (e) => {
      state.layers[key] = e.target.checked;
      render();
    });
  }

  window.addEventListener("resize", resize);
  resize();
})();
</script>
</body>
</html>
"""


def render_preview_html(
    geom: dict[str, Any],
    cfg: EnclosureConfig,
    report: dict[str, Any],
    lower_stl: Path,
    upper_stl: Path,
    out_html: Path,
) -> Path:
    """Write a standalone offline interactive 3D HTML assembly preview file."""
    payload = _extract_scene_payload(geom, cfg, report, lower_stl, upper_stl)
    # Prevent accidental </script> injection in embedded JSON
    scene_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    title = str(payload["project_name"]).replace("<", "&lt;").replace(">", "&gt;")
    html = _HTML_TEMPLATE.replace("__TITLE__", title).replace("__SCENE_JSON__", scene_json)
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(html, encoding="utf-8")
    return out_html
