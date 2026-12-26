"""CLI Keepout write-back module for JLCEDA Pro (.eprj3 copies).

Writes mechanical screw-boss and inner-wall clearance zones into an .eprj3 copy
as PCB Prohibit/Keepout regions via `lceda-pro` headless CLI, saves, closes,
and optionally reopens in a fresh session to verify round-trip persistence.

Notes verified against JLCEDA Pro 4.1.140:
- JLCEDA Pro overwrites `name` to `"PROHIBIT"` on disk for Keepout regions, so
  round-trip checks and idempotent re-runs track `primitiveId` via a sidecar manifest.
- CLI executable path is resolved via `--cli` or `LCEDA_CLI_BIN` (no hardcoded paths).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import CliWritebackError, EnclosureConfig, UnsupportedBoardError, get_cli_binary
from .retention import plan_snap_ledge_zones, resolve_retention_mode

MM_TO_MIL = 1.0 / 0.0254
MANIFEST_FILENAME = ".eprj3-enclosure-keepouts.json"


def _run_cli(cli_bin: str, cli_args: list[str], stdin_text: str | None = None, timeout_s: int = 90) -> dict[str, Any]:
    cmd = [cli_bin, *cli_args]
    try:
        proc = subprocess.run(
            cmd,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except FileNotFoundError as exc:
        raise CliWritebackError(
            f"JLCEDA Pro CLI executable not found: {cli_bin!r}. Set LCEDA_CLI_BIN or pass --cli."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise CliWritebackError(f"JLCEDA Pro CLI command timed out after {timeout_s}s: {cmd}") from exc

    combined = proc.stdout + "\n" + proc.stderr
    for line in reversed(combined.splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                return json.loads(s)
            except json.JSONDecodeError:
                pass
    raise CliWritebackError(f"No JSON envelope returned by {cmd} (rc={proc.returncode}):\n{combined[-600:]}")


def build_keepout_specs(
    geom: dict[str, Any],
    cfg: EnclosureConfig | None = None,
    retention: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Compute screw-boss, snap_ledge (bottom ledges + top hold-down ribs), and inner-wall Keepouts in PCB mil coords."""
    cfg = cfg or EnclosureConfig()
    board = geom["board"]
    if not board.get("supported"):
        raise UnsupportedBoardError(board.get("reason") or f"Unsupported board shape: {board.get('shape')}")

    bx0 = float(board["min_x_mm"])
    by0 = float(board["min_y_mm"])
    bw = float(board["width_mm"])
    bh = float(board["height_mm"])

    boss_ko_od = float(cfg.boss_od_mm) + 2.0 * float(cfg.boss_keepout_margin_mm)
    wall_inset = float(cfg.wall_keepout_inset_mm)
    effective_mode = (retention.get("mode") if retention else None) or resolve_retention_mode(geom, cfg)

    specs: list[dict[str, Any]] = []

    # 1. Screw boss keepouts around each mounting hole (Multi layer 12: NO_COMPONENTS + NO_WIRES)
    if effective_mode == "bosses":
        for idx, mh in enumerate(geom.get("mounting_holes", []), 1):
            hx = float(mh["x_mm"])
            hy = float(mh["y_mm"])
            half = boss_ko_od / 2.0
            specs.append({
                "label": f"ENC_BOSS_KO_{mh.get('name') or idx}",
                "layer": 12,
                "ruleType": [2, 5],  # NO_COMPONENTS (2) + NO_WIRES (5)
                "rect_mil": [
                    "R",
                    round((hx - half) * MM_TO_MIL, 3),
                    round((hy + half) * MM_TO_MIL, 3),
                    round(boss_ko_od * MM_TO_MIL, 3),
                    round(boss_ko_od * MM_TO_MIL, 3),
                    0,
                    0,
                ],
            })

    # 2. Holeless snap_ledge contact zones: Bottom PCB ledges (layer 2) & Top hold-down ribs (layer 1)
    if effective_mode == "snap_ledge":
        zone_src = retention if (retention and ("pcb_ledges" in retention or "hold_down_ribs" in retention)) else plan_snap_ledge_zones(geom, cfg)
        for key, layer_id, prefix in (
            ("pcb_ledges", 2, "ENC_LEDGE_KO"),
            ("hold_down_ribs", 1, "ENC_RIB_KO"),
        ):
            for item in zone_src.get(key, []):
                if item.get("status") != "added" or not item.get("xy_bounds_mm"):
                    continue
                x0, y0, x1, y1 = [float(v) for v in item["xy_bounds_mm"]]
                # Clip contact projection cleanly to PCB footprint [0..bw, 0..bh]
                cx0, cy0 = max(0.0, x0), max(0.0, y0)
                cx1, cy1 = min(bw, x1), min(bh, y1)
                rw, rh = cx1 - cx0, cy1 - cy0
                if rw < 0.2 or rh < 0.2:
                    continue
                specs.append({
                    "label": f"{prefix}_{item.get('corner', 'ZONE')}",
                    "layer": layer_id,
                    "ruleType": [2],  # NO_COMPONENTS
                    "rect_mil": [
                        "R",
                        round((bx0 + cx0) * MM_TO_MIL, 3),
                        round((by0 + cy1) * MM_TO_MIL, 3),  # topLeftY (Y increases upward)
                        round(rw * MM_TO_MIL, 3),
                        round(rh * MM_TO_MIL, 3),
                        0,
                        0,
                    ],
                })

    # 3. Inner-wall perimeter clearance keepout strips (Top layer 1: NO_COMPONENTS [2])
    edges = [
        ("ENC_WALL_KO_TOP", bx0, by0 + bh, bw, wall_inset),
        ("ENC_WALL_KO_BOTTOM", bx0, by0 + wall_inset, bw, wall_inset),
        ("ENC_WALL_KO_LEFT", bx0, by0 + bh, wall_inset, bh),
        ("ENC_WALL_KO_RIGHT", bx0 + bw - wall_inset, by0 + bh, wall_inset, bh),
    ]
    for label, tlx_mm, tly_mm, w_mm, h_mm in edges:
        specs.append({
            "label": label,
            "layer": 1,
            "ruleType": [2],
            "rect_mil": [
                "R",
                round(tlx_mm * MM_TO_MIL, 3),
                round(tly_mm * MM_TO_MIL, 3),
                round(w_mm * MM_TO_MIL, 3),
                round(h_mm * MM_TO_MIL, 3),
                0,
                0,
            ],
        })
    return specs


_WAIT_READY_SNIPPET = r"""
let proj = null;
for (let i = 0; i < 20; i++) {
  const rs = await eda.dmt_Project.getReadyState();
  if (rs === "ready") {
    proj = await eda.dmt_Project.getCurrentProjectInfo();
    if (proj?.uuid) break;
  }
  await new Promise(r => setTimeout(r, 1000));
}
if (!proj?.uuid) throw new Error("Project did not reach ready state within 20s");
await eda.dmt_Project.waitForReady(proj.uuid, 20000);
let pcbs = [];
for (let i = 0; i < 10; i++) {
  pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
  if (pcbs && pcbs.length > 0) break;
  await new Promise(r => setTimeout(r, 1000));
}
if (!pcbs || pcbs.length === 0) throw new Error("No PCB found in project");
const tabId = await eda.dmt_EditorControl.openDocument(pcbs[0].uuid);
if (!tabId || !(await eda.dmt_EditorControl.waitForDocumentReady(tabId))) {
  throw new Error("PCB document failed to become ready");
}
"""

_WRITE_JS = (
    "const specs = __CLI__.args.specs;\n"
    "const staleIds = __CLI__.args.staleIds || [];\n"
    + _WAIT_READY_SNIPPET
    + r"""
let deletedStaleCount = 0;
if (staleIds.length > 0) {
  const existing = await eda.pcb_PrimitiveRegion.getAll();
  const existingSet = new Set(existing.map(r => r.getState_PrimitiveId()));
  const toDelete = staleIds.filter(id => existingSet.has(id));
  if (toDelete.length > 0) {
    await eda.pcb_PrimitiveRegion.delete(toDelete);
    deletedStaleCount = toDelete.length;
  }
}
const beforeRegions = await eda.pcb_PrimitiveRegion.getAll();
const created = [];
for (const s of specs) {
  const poly = eda.pcb_MathPolygon.createPolygon(s.rect_mil);
  const reg = await eda.pcb_PrimitiveRegion.create(s.layer, poly, s.ruleType, s.label, 10, false);
  created.push({
    id: reg.getState_PrimitiveId(),
    label: s.label,
    layer: reg.getState_Layer(),
    ruleType: reg.getState_RuleType(),
  });
}
const saved = await eda.pcb_Document.save();
if (!saved) throw new Error("pcb_Document.save() returned false");
return {
  pcbName: pcbs[0].name,
  deletedStaleCount,
  beforeRegionCount: beforeRegions.length,
  createdCount: created.length,
  created,
  saved,
};
"""
)

_VERIFY_JS = (
    "const expectedItems = __CLI__.args.expectedItems;\n"
    "const staleIds = __CLI__.args.staleIds || [];\n"
    + _WAIT_READY_SNIPPET
    + r"""
const allRegions = await eda.pcb_PrimitiveRegion.getAll();
const byId = new Map();
for (const r of allRegions) {
  byId.set(r.getState_PrimitiveId(), {
    id: r.getState_PrimitiveId(),
    layer: r.getState_Layer(),
    ruleType: r.getState_RuleType(),
    source: r.getState_ComplexPolygon().getSource(),
  });
}
const mismatches = [];
for (const exp of expectedItems) {
  const got = byId.get(exp.id);
  if (!got) {
    mismatches.push({ id: exp.id, reason: "missing_after_reopen" });
  } else if (
    got.layer !== exp.layer ||
    JSON.stringify([...got.ruleType].sort()) !== JSON.stringify([...exp.ruleType].sort())
  ) {
    mismatches.push({ id: exp.id, reason: "attr_mismatch", exp, got });
  }
}
const staleRemaining = staleIds.filter(id => byId.has(id));
return {
  pcbName: pcbs[0].name,
  totalRegionsAfterReopen: allRegions.length,
  expectedCount: expectedItems.length,
  matchedCount: expectedItems.length - mismatches.length,
  mismatches,
  staleRemaining,
};
"""
)


def writeback_keepouts_to_copy(
    geom: dict[str, Any],
    project_dir: str | Path,
    copy_dir: str | Path,
    cfg: EnclosureConfig | None = None,
    cli_bin: str | None = None,
    verify_reopen: bool = True,
    mode: str = "half_offline",
    retention: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Write Keepout zones into a fresh copy of an .eprj3 project and verify persistence."""
    src_dir = Path(project_dir)
    if src_dir.is_file() and src_dir.suffix.lower() == ".eprj3":
        src_dir = src_dir.parent
    dst_dir = Path(copy_dir)

    if not src_dir.is_dir():
        raise CliWritebackError(f"Source .eprj3 project directory does not exist: {src_dir}")
    if src_dir.resolve() == dst_dir.resolve():
        raise CliWritebackError("Refusing to overwrite source project in place; provide a separate copy_dir.")

    # Preserve previous manifest if re-running on existing copy, otherwise create fresh copy
    stale_ids: list[str] = []
    manifest_path = dst_dir / MANIFEST_FILENAME
    if dst_dir.exists():
        if manifest_path.exists():
            try:
                old = json.loads(manifest_path.read_text(encoding="utf-8"))
                stale_ids = [item["id"] for item in old.get("regions", []) if item.get("id")]
            except Exception:
                pass
        else:
            shutil.rmtree(dst_dir)
            shutil.copytree(src_dir, dst_dir)
    else:
        shutil.copytree(src_dir, dst_dir)

    eprj_files = sorted(dst_dir.glob("*.eprj3"))
    if not eprj_files:
        raise CliWritebackError(f"No .eprj3 index file found inside {dst_dir}")
    eprj_file = eprj_files[0]

    specs = build_keepout_specs(geom, cfg, retention=retention)
    exe = get_cli_binary(cli_bin)

    # Phase 1: Open headless, write Keepouts, save, close
    open1 = _run_cli(exe, ["open", "--path", str(eprj_file), "--headless", "--mode", mode])
    if not open1.get("ok"):
        raise CliWritebackError(f"CLI open failed: {open1}")
    sid1 = str(open1["value"]["sessionId"])
    try:
        write_res = _run_cli(
            exe,
            [
                "invoke",
                "--session",
                sid1,
                "--args",
                json.dumps({"specs": specs, "staleIds": stale_ids}),
                "--code-file",
                "-",
            ],
            stdin_text=_WRITE_JS,
        )
    finally:
        try:
            _run_cli(exe, ["session", "close", sid1])
        except Exception:
            pass

    if not write_res.get("ok"):
        raise CliWritebackError(f"CLI Keepout write failed: {write_res}")

    created = write_res["value"]["created"]
    manifest_path.write_text(
        json.dumps({"managed_by": "eprj3-enclosure", "regions": created}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    verify_phase = None
    roundtrip_pass = bool(write_res["value"]["saved"])

    if verify_reopen:
        expected_items = [{"id": c["id"], "layer": c["layer"], "ruleType": c["ruleType"]} for c in created]
        open2 = _run_cli(exe, ["open", "--path", str(eprj_file), "--headless", "--mode", mode])
        if not open2.get("ok"):
            raise CliWritebackError(f"CLI reopen failed: {open2}")
        sid2 = str(open2["value"]["sessionId"])
        try:
            verify_res = _run_cli(
                exe,
                [
                    "invoke",
                    "--session",
                    sid2,
                    "--args",
                    json.dumps({"expectedItems": expected_items, "staleIds": stale_ids}),
                    "--code-file",
                    "-",
                ],
                stdin_text=_VERIFY_JS,
            )
        finally:
            try:
                _run_cli(exe, ["session", "close", sid2])
            except Exception:
                pass

        if not verify_res.get("ok"):
            raise CliWritebackError(f"CLI reopen verification failed: {verify_res}")
        verify_phase = verify_res["value"]
        roundtrip_pass = (
            roundtrip_pass
            and len(verify_phase["mismatches"]) == 0
            and len(verify_phase.get("staleRemaining", [])) == 0
            and verify_phase["matchedCount"] == len(specs)
        )

    return {
        "copy_dir": str(dst_dir),
        "manifest_file": MANIFEST_FILENAME,
        "write_phase": write_res["value"],
        "reopen_verify_phase": verify_phase,
        "roundtrip_pass": roundtrip_pass,
    }
