"""Assembly inspection report (Markdown), FDM DFM digital check, and 3D preview renderer."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from .config import EnclosureConfig


def analyze_mesh_overhang(
    stl_path: Path,
    threshold_deg: float = 45.0,
    flip_180_x: bool = False,
    bed_z_tol_mm: float = 0.15,
) -> dict[str, Any]:
    """Compute real triangle-normal >threshold_deg overhang area ratio using trimesh (excluding build plate)."""
    import numpy as np
    import trimesh

    mesh = trimesh.load(str(stl_path), force="mesh")
    verts = np.array(mesh.vertices, dtype=float)
    normals = np.array(mesh.face_normals, dtype=float)
    areas = np.array(mesh.area_faces, dtype=float)

    if flip_180_x:
        verts[:, 1] *= -1.0
        verts[:, 2] *= -1.0
        normals[:, 1] *= -1.0
        normals[:, 2] *= -1.0

    z_min = float(verts[:, 2].min())
    tri_z_mean = verts[mesh.faces, 2].mean(axis=1)
    # Face overhanging steeper than threshold_deg from vertical has nz < -sin(threshold_deg)
    nz_limit = -math.sin(math.radians(threshold_deg))
    is_overhang = (normals[:, 2] < nz_limit) & (tri_z_mean > z_min + bed_z_tol_mm)

    total_area = float(areas.sum())
    overhang_area = float(areas[is_overhang].sum())
    ratio_pct = round(100.0 * overhang_area / max(total_area, 1e-6), 2)
    return {
        "orientation": "inverted_180" if flip_180_x else "upright",
        "threshold_deg": threshold_deg,
        "total_surface_area_mm2": round(total_area, 2),
        "overhang_area_mm2": round(overhang_area, 2),
        "overhang_area_ratio_pct": ratio_pct,
        "overhang_face_count": int(is_overhang.sum()),
    }


def compute_printability_check(
    geom: dict[str, Any],
    cfg: EnclosureConfig,
    expected_dims: dict[str, Any],
    bosses: list[dict[str, Any]],
    cutouts: list[dict[str, Any]],
    lower_mesh: dict[str, Any],
    upper_mesh: dict[str, Any],
    retention: dict[str, Any] | None = None,
    dfm_auto_repairs: list[dict[str, Any]] | None = None,
    lower_stl: Path | None = None,
    upper_stl: Path | None = None,
    nozzle_diameter_mm: float = 0.4,
    min_wall_recommended_mm: float = 1.2,
    bridge_warn_mm: float = 10.0,
    bridge_support_mm: float = 20.0,
) -> dict[str, Any]:
    """Compute pure-digital FDM DFM metrics from actual geometry and watertight meshes."""
    pcb_t = float(geom["board"]["thickness_mm"])
    eff_wall = float(expected_dims.get("effective_wall_thickness_mm", cfg.wall_thickness_mm))
    eff_tb = float(expected_dims.get("effective_top_bottom_thickness_mm", cfg.top_bottom_thickness_mm))

    # 1. Minimum wall thickness check (against 0.4mm nozzle -> >= 1.2mm / 3 perimeters)
    wall_samples: list[dict[str, Any]] = [
        {"feature": "outer_side_wall", "thickness_mm": round(eff_wall, 3)},
        {"feature": "top_bottom_plate", "thickness_mm": round(eff_tb, 3)},
    ]
    for b in bosses:
        od = float(b["boss_od_mm"])
        low_radial = round((od - float(cfg.boss_bottom_hole_d_mm)) / 2.0, 3)
        up_radial = round((od - float(cfg.boss_top_hole_d_mm)) / 2.0, 3)
        wall_samples.append({"feature": f"boss_{b['hole_name']}_lower_radial_wall", "thickness_mm": low_radial})
        wall_samples.append({"feature": f"boss_{b['hole_name']}_upper_radial_wall", "thickness_mm": up_radial})

    for clip in (retention or {}).get("snap_clips", []):
        wname = clip["wall"]
        wall_samples.append({"feature": f"snap_clip_{wname}_arm", "thickness_mm": round(float(clip["arm_thickness_mm"]), 3)})
        wall_samples.append({"feature": f"snap_clip_{wname}_pocket_remaining_wall", "thickness_mm": round(float(clip["remaining_wall_at_pocket_mm"]), 3)})

    min_wall = min(s["thickness_mm"] for s in wall_samples)
    wall_warnings = [
        f"特征 `{s['feature']}` 壁厚 {s['thickness_mm']} mm 低于 {min_wall_recommended_mm} mm（0.4 mm 喷嘴建议至少 3 圈壁厚 >= 1.2 mm），建议加厚以防分层或强度不足。"
        for s in wall_samples
        if s["thickness_mm"] < min_wall_recommended_mm
    ]

    min_wall_check = {
        "recommended_min_wall_mm": min_wall_recommended_mm,
        "measured_min_wall_mm": round(min_wall, 3),
        "pass": len(wall_warnings) == 0,
        "features": wall_samples,
        "warnings": wall_warnings,
    }

    # 2. Bridging / overhang risk check for interface cutouts and top counterbores
    cutout_checks: list[dict[str, Any]] = []
    bridge_warnings: list[str] = []

    for c in cutouts:
        ctype = str(c.get("type", ""))
        des = str(c.get("designator", ""))
        if ctype.startswith("side_wall_"):
            span = round(float(c.get("width_mm", 0.0)), 3)
            z0, z1 = [float(v) for v in c.get("z_range_mm", [pcb_t, pcb_t])]
            crosses_split = (z0 <= pcb_t + 1e-6) and (z1 >= pcb_t - 1e-6)
            geom_type = "open_notch_at_split" if crosses_split else "enclosed_window"

            if crosses_split:
                if span > bridge_support_mm:
                    risk = "low_if_recommended_orientation"
                    needs_support = False
                    advice = (
                        f"开口 `{des}` 宽 {span} mm（>{bridge_support_mm} mm），因跨分型面形成 U 形开口，"
                        "按推荐方向打印（下壳底面朝下、上壳倒扣 180°）无需桥接支撑；若改用正放打印则会产生大跨度悬垂，必须加支撑。"
                    )
                    bridge_warnings.append(advice)
                elif span > bridge_warn_mm:
                    risk = "low_if_recommended_orientation"
                    needs_support = False
                    advice = (
                        f"开口 `{des}` 宽 {span} mm，跨分型面 U 形开口在推荐打印方向下无悬垂桥接；正放打印需开启强冷风扇或局部支撑。"
                    )
                else:
                    risk = "low"
                    needs_support = False
                    advice = f"开口 `{des}` 宽 {span} mm，在推荐打印方向下无桥接风险。"
            else:
                if span > bridge_support_mm:
                    risk = "high"
                    needs_support = True
                    advice = f"封闭侧窗 `{des}` 桥接跨度 {span} mm 超过 {bridge_support_mm} mm，建议添加局部支撑或将开窗延伸至分型面。"
                    bridge_warnings.append(advice)
                elif span > bridge_warn_mm:
                    risk = "medium"
                    needs_support = False
                    advice = f"封闭侧窗 `{des}` 桥接跨度 {span} mm（{bridge_warn_mm}~{bridge_support_mm} mm），建议加强吹风散热或降低桥接速度。"
                    bridge_warnings.append(advice)
                else:
                    risk = "low"
                    needs_support = False
                    advice = f"封闭侧窗 `{des}` 桥接跨度 {span} mm，常规 PLA 可直接桥接。"

            cutout_checks.append({
                "designator": des,
                "cutout_type": ctype,
                "geometry_type": geom_type,
                "span_mm": span,
                "risk_level": risk,
                "needs_support_in_recommended_orientation": needs_support,
                "advice": advice,
            })
        elif ctype in ("top_window_rect", "top_header_slot"):
            sx, sy = [float(v) for v in c.get("size_mm", [0.0, 0.0])]
            span = round(max(sx, sy), 3)
            cutout_checks.append({
                "designator": des,
                "cutout_type": ctype,
                "geometry_type": "flat_on_build_plate_when_inverted",
                "span_mm": span,
                "risk_level": "low",
                "needs_support_in_recommended_orientation": False,
                "advice": f"顶面开窗 `{des}`（{sx}×{sy} mm）在上壳倒扣 180° 打印时直接贴合热床，无桥接/悬垂风险。",
            })
        elif ctype in ("top_window_circle", "bottom_window_circle"):
            diam = round(float(c.get("diameter_mm", 0.0)), 3)
            is_top = ctype == "top_window_circle"
            cutout_checks.append({
                "designator": des,
                "cutout_type": ctype,
                "geometry_type": "flat_on_build_plate_when_inverted" if is_top else "flat_on_build_plate",
                "span_mm": diam,
                "risk_level": "low",
                "needs_support_in_recommended_orientation": False,
                "advice": (
                    f"{'顶面' if is_top else '底面'}圆形光孔 `{des}`（Ø{diam} mm）在推荐打印方向下直接贴合热床，无桥接/悬垂风险。"
                ),
            })

    cbore_note = None
    if bosses and cfg.boss_top_cbore_depth_mm > 0 and cfg.boss_top_cbore_d_mm > cfg.boss_top_hole_d_mm:
        cbore_note = (
            f"上壳顶面含 {len(bosses)} 处沉头孔（Ø{cfg.boss_top_cbore_d_mm} mm → Ø{cfg.boss_top_hole_d_mm} mm）；"
            "上壳倒扣打印时沉头台阶存在小跨度悬垂，切片可开启桥接检测或打印后轻微扩孔修整。"
        )

    bridging_check = {
        "bridge_warn_threshold_mm": bridge_warn_mm,
        "bridge_support_threshold_mm": bridge_support_mm,
        "cutout_checks": cutout_checks,
        "counterbore_note": cbore_note,
        "warnings": bridge_warnings,
    }

    # 3. Mesh-level >45 deg real overhang analysis & orientation comparison (trimesh)
    mesh_overhang_check: dict[str, Any] | None = None
    bot_area_mm2 = 0.0
    top_area_mm2 = 0.0
    if lower_stl is not None and upper_stl is not None and lower_stl.exists() and upper_stl.exists():
        bot_up = analyze_mesh_overhang(lower_stl, threshold_deg=45.0, flip_180_x=False)
        top_up = analyze_mesh_overhang(upper_stl, threshold_deg=45.0, flip_180_x=False)
        top_inv = analyze_mesh_overhang(upper_stl, threshold_deg=45.0, flip_180_x=True)
        bot_area_mm2 = bot_up["total_surface_area_mm2"]
        top_area_mm2 = top_up["total_surface_area_mm2"]

        rec_top = "inverted_180" if top_inv["overhang_area_mm2"] <= top_up["overhang_area_mm2"] else "upright"
        reduction_mm2 = round(top_up["overhang_area_mm2"] - top_inv["overhang_area_mm2"], 2)
        reduction_pct = (
            round(100.0 * reduction_mm2 / top_up["overhang_area_mm2"], 1)
            if top_up["overhang_area_mm2"] > 0.0
            else 0.0
        )
        mesh_overhang_check = {
            "threshold_deg": 45.0,
            "bottom_shell_upright": bot_up,
            "top_shell_upright": top_up,
            "top_shell_inverted_180": top_inv,
            "recommended_top_orientation": rec_top,
            "top_overhang_area_reduction_mm2": reduction_mm2,
            "top_overhang_area_reduction_pct": reduction_pct,
        }

    # 4. Watertight volume, 100% solid upper bound + 20% infill slicer approximation & bounding box check
    bot_vol_mm3 = float(lower_mesh.get("volume_mm3", lower_mesh["volume_cm3"] * 1000.0))
    top_vol_mm3 = float(upper_mesh.get("volume_mm3", upper_mesh["volume_cm3"] * 1000.0))
    total_vol_mm3 = round(bot_vol_mm3 + top_vol_mm3, 2)
    total_vol_cm3 = round(total_vol_mm3 / 1000.0, 3)
    density = float(cfg.pla_density_g_per_cm3)
    solid_mass_g = round(total_vol_cm3 * density, 2)

    # Slicer approximation: 2-wall shell skin (2 * nozzle_diameter_mm = 0.8mm) + 20% sparse core infill
    skin_t = 2.0 * float(nozzle_diameter_mm)
    if bot_area_mm2 > 0.0 and top_area_mm2 > 0.0:
        bot_skin = min(bot_vol_mm3, bot_area_mm2 * skin_t)
        top_skin = min(top_vol_mm3, top_area_mm2 * skin_t)
        infill20_vol_mm3 = (
            bot_skin + 0.20 * max(0.0, bot_vol_mm3 - bot_skin)
            + top_skin + 0.20 * max(0.0, top_vol_mm3 - top_skin)
        )
    else:
        solid_frac = min(1.0, (2.0 * skin_t) / max(eff_wall, 0.8))
        infill20_vol_mm3 = total_vol_mm3 * (solid_frac + 0.20 * (1.0 - solid_frac))
    infill20_mass_g = round((infill20_vol_mm3 / 1000.0) * density, 2)

    max_err = round(max(float(lower_mesh["max_dim_error_mm"]), float(upper_mesh["max_dim_error_mm"])), 4)
    max_part_dim = max(
        float(expected_dims["outer_w_mm"]),
        float(expected_dims["outer_h_mm"]),
        float(expected_dims["lower_z_mm"]),
        float(expected_dims["upper_z_mm"]),
    )

    volume_and_bbox_check = {
        "bottom_shell_volume_mm3": round(bot_vol_mm3, 2),
        "top_shell_volume_mm3": round(top_vol_mm3, 2),
        "total_volume_mm3": total_vol_mm3,
        "total_volume_cm3": total_vol_cm3,
        "pla_density_g_per_cm3": density,
        "solid_mass_upper_bound_g": solid_mass_g,
        "estimated_mass_20pct_infill_g": infill20_mass_g,
        "infill_approximation_volume_mm3": round(infill20_vol_mm3, 2),
        "mass_estimation_assumption": (
            f"实心上限按双壳水密总体积 ({total_vol_mm3} mm³) × PLA 密度 {density} g/cm³ 计算；"
            f"20% 填充近似（{infill20_mass_g} g）基于真实网格表面积扣除 {skin_t:.1f} mm（2 圈外壁）后对内部芯体取 20% 填充估算（不含裙边/支撑）。"
        ),
        "bottom_bbox_mm": lower_mesh["measured_extents_mm"],
        "top_bbox_mm": upper_mesh["measured_extents_mm"],
        "assembled_bbox_mm": [
            expected_dims["outer_w_mm"],
            expected_dims["outer_h_mm"],
            expected_dims["assembled_total_z_mm"],
        ],
        "max_dim_error_mm": max_err,
        "bbox_check_pass": bool(lower_mesh["dim_check_pass"] and upper_mesh["dim_check_pass"]),
        "fits_common_256mm_bed": max_part_dim <= 256.0,
    }

    return {
        "verification_mode": "digital_only",
        "estimation_basis": (
            f"基于几何模型与水密 STL 网格的纯数字 FDM DFM 估算（默认 {nozzle_diameter_mm} mm 喷嘴、"
            f"PLA {density} g/cm³），未进行实物 3D 打印。"
        ),
        "nozzle_diameter_mm": nozzle_diameter_mm,
        "min_wall_thickness_check": min_wall_check,
        "bridging_overhang_check": bridging_check,
        "mesh_overhang_check": mesh_overhang_check,
        "volume_and_bbox_check": volume_and_bbox_check,
        "auto_repairs_applied": list(dfm_auto_repairs or []),
    }


def build_suggested_config_patch(report: dict[str, Any], cfg: EnclosureConfig | None = None) -> dict[str, Any]:
    """Deterministically generate actionable config patches for AI agents (diagnose -> patch -> converge)."""
    cfg = cfg or EnclosureConfig()
    auto_patch: dict[str, Any] = {}
    opt_patch: dict[str, Any] = {}
    manual_template: dict[str, Any] = {}
    actions: list[dict[str, Any]] = []

    pc = report.get("printability_check") or {}
    wt = pc.get("min_wall_thickness_check") or {}
    bo = pc.get("bridging_overhang_check") or {}
    inter = report.get("interferences") or {}

    # 1. Thin wall warning -> enable dfm_auto_thicken_walls (and bump boss OD if radial boss wall failed)
    if wt and wt.get("pass") is False:
        auto_patch["dfm_auto_thicken_walls"] = True
        actions.append({
            "code": "auto_thicken_walls",
            "severity": "warning",
            "auto_applicable": True,
            "patch": {"dfm_auto_thicken_walls": True},
            "reason": (
                f"检测到最小壁厚 {wt.get('measured_min_wall_mm')} mm 低于建议下限 "
                f"{wt.get('recommended_min_wall_mm', 1.2)} mm，开启 dfm_auto_thicken_walls=true 自动加厚。"
            ),
        })
        min_rec = float(wt.get("recommended_min_wall_mm", 1.2))
        thin_boss_feats = [
            f for f in wt.get("features", [])
            if str(f.get("feature", "")).startswith("boss_") and float(f.get("thickness_mm", min_rec)) < min_rec
        ]
        if thin_boss_feats:
            req_od = round(max(float(cfg.boss_bottom_hole_d_mm), float(cfg.boss_top_hole_d_mm)) + 2.0 * min_rec + 0.2, 2)
            if req_od > float(cfg.boss_od_mm):
                auto_patch["boss_od_mm"] = req_od
                actions.append({
                    "code": "widen_boss_od",
                    "severity": "warning",
                    "auto_applicable": True,
                    "patch": {"boss_od_mm": req_od},
                    "reason": f"螺柱径向壁厚偏薄，建议将 boss_od_mm 增大至 {req_od} mm。",
                })

    # 2. Enclosed wide bridge warning -> enable dfm_auto_downgrade_bridges
    risky_bridges = [
        c for c in bo.get("cutout_checks", [])
        if c.get("geometry_type") == "enclosed_window" and c.get("risk_level") in ("medium", "high")
    ]
    if risky_bridges:
        auto_patch["dfm_auto_downgrade_bridges"] = True
        names = ", ".join(str(c.get("designator")) for c in risky_bridges)
        actions.append({
            "code": "auto_downgrade_bridges",
            "severity": "warning",
            "auto_applicable": True,
            "patch": {"dfm_auto_downgrade_bridges": True},
            "reason": f"封闭侧窗 {names} 存在大跨度桥接风险，开启 dfm_auto_downgrade_bridges=true 自动降级为分型面 U 形开口槽。",
        })

    # 3. B-Rep interference (envelope OR optional real PCB STEP surface collision) -> expand clearances
    comp_errs = inter.get("components") or []
    step_v = report.get("step_verification") or {}
    has_upper_hit = any(float(e.get("upper_collision_mm3", 0.0)) > 0 for e in comp_errs) or float(step_v.get("step_vs_upper_mm3", 0.0)) > 0
    has_lower_hit = any(float(e.get("lower_collision_mm3", 0.0)) > 0 for e in comp_errs) or float(step_v.get("step_vs_lower_mm3", 0.0)) > 0
    if has_upper_hit:
        new_top_margin = round(float(cfg.top_component_margin_mm) + 1.5, 2)
        auto_patch["top_component_margin_mm"] = new_top_margin
        actions.append({
            "code": "expand_top_clearance",
            "severity": "error",
            "auto_applicable": True,
            "patch": {"top_component_margin_mm": new_top_margin},
            "reason": f"检测到上壳器件/STEP 实体干涉，将 top_component_margin_mm 增大至 {new_top_margin} mm。",
        })
    if has_lower_hit:
        new_bot_clr = round(float(cfg.min_bottom_clearance_mm) + 1.5, 2)
        auto_patch["min_bottom_clearance_mm"] = new_bot_clr
        actions.append({
            "code": "expand_bottom_clearance",
            "severity": "error",
            "auto_applicable": True,
            "patch": {"min_bottom_clearance_mm": new_bot_clr},
            "reason": f"检测到下壳器件/STEP 实体干涉，将 min_bottom_clearance_mm 增大至 {new_bot_clr} mm。",
        })
    if float(inter.get("lower_vs_pcb_mm3", 0.0)) > 0 or float(inter.get("upper_vs_pcb_mm3", 0.0)) > 0:
        new_xy = round(float(cfg.xy_clearance_mm) + 0.3, 2)
        auto_patch["xy_clearance_mm"] = new_xy
        actions.append({
            "code": "expand_xy_clearance",
            "severity": "error",
            "auto_applicable": True,
            "patch": {"xy_clearance_mm": new_xy},
            "reason": f"检测到壳体与 PCB 干涉，将 xy_clearance_mm 增大至 {new_xy} mm。",
        })

    # 4. Tall vertical pin headers -> optional height-reduction optimization
    for sug in report.get("header_slot_suggestions") or []:
        if not sug.get("slots_currently_enabled") and float(sug.get("potential_height_reduction_mm", 0.0)) >= 1.5:
            opt_patch["enable_header_top_slots"] = True
            actions.append({
                "code": "enable_header_top_slots",
                "severity": "optimization",
                "auto_applicable": False,
                "patch": {"enable_header_top_slots": True},
                "reason": (
                    f"检测到顶面高直插排针（{', '.join(sug.get('designators', []))}），"
                    f"开启 enable_header_top_slots=true 可降低整壳高度约 {sug['potential_height_reduction_mm']} mm。"
                ),
            })

    # 5. Estimated component heights -> pre-filled height_overrides_mm confirmation template
    est_warnings = report.get("estimated_height_warnings") or []
    if est_warnings:
        tpl = {str(w["designator"]): float(w["used_height_mm"]) for w in est_warnings}
        manual_template["height_overrides_mm"] = tpl
        actions.append({
            "code": "confirm_estimated_heights",
            "severity": "info",
            "auto_applicable": False,
            "patch": {"height_overrides_mm": tpl},
            "reason": (
                f"有 {len(est_warnings)} 个器件采用封装类别默认估算高度；"
                "可按模板核对实测高度并填入 height_overrides_mm，或传入 --pcb-step 自动反填。"
            ),
        })

    converged = bool(
        report.get("digital_verification_pass")
        and (wt.get("pass", True) is True)
        and len(risky_bridges) == 0
        and len(auto_patch) == 0
    )

    return {
        "converged": converged,
        "auto_applicable_patch": auto_patch,
        "optional_optimization_patch": opt_patch,
        "manual_confirmation_template": manual_template,
        "actions": actions,
    }


def render_preview_png(lower_stl: Path, upper_stl: Path, out_png: Path, title: str = "enclosure") -> None:
    """Render an exploded isometric + top-down preview PNG of bottom and top shells."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    import trimesh
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection

    bot = trimesh.load(str(lower_stl), force="mesh")
    top = trimesh.load(str(upper_stl), force="mesh")

    fig = plt.figure(figsize=(10, 4.5), dpi=130)
    views = [
        (28, -55, "Exploded Isometric", 8.0),
        (89, -90, "Top View", 0.0),
    ]
    for idx, (elev, azim, subtitle, explode) in enumerate(views, 1):
        ax = fig.add_subplot(1, 2, idx, projection="3d")
        for mesh, color, dz in ((bot, "#3b82f6", 0.0), (top, "#f59e0b", explode)):
            tris = mesh.triangles.copy()
            tris[:, :, 2] += dz
            poly = Poly3DCollection(tris, facecolor=color, edgecolor="#1e293b", linewidths=0.05, alpha=0.82)
            ax.add_collection3d(poly)
        all_v = np.vstack([bot.vertices, top.vertices + [0.0, 0.0, explode]])
        mins, maxs = all_v.min(axis=0), all_v.max(axis=0)
        mid = (mins + maxs) / 2.0
        span = float((maxs - mins).max()) * 0.58
        ax.set_xlim(mid[0] - span, mid[0] + span)
        ax.set_ylim(mid[1] - span, mid[1] + span)
        ax.set_zlim(mid[2] - span, mid[2] + span)
        ax.view_init(elev=elev, azim=azim)
        ax.set_title(f"{title} - {subtitle}")
        ax.set_xlabel("X (mm)")
        ax.set_ylabel("Y (mm)")
        ax.set_zlabel("Z (mm)")

    plt.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(str(out_png))
    plt.close(fig)


def format_assembly_report_md(report: dict[str, Any]) -> str:
    """Format assembly_report.json into a concise, transparent Chinese Markdown report."""
    dims = report["expected_dims"]
    meshes = report["meshes"]
    inter = report["interferences"]
    status = "PASS（纯数字验证通过）" if report["digital_verification_pass"] else "FAIL（存在异常项）"

    pc = report.get("printability_check")
    pla_density = (
        pc["volume_and_bbox_check"]["pla_density_g_per_cm3"]
        if pc and pc.get("volume_and_bbox_check")
        else 1.24
    )

    lines = [
        f"# 装配检查与数字验证报告：{report.get('project_name', 'unknown')}",
        "",
        f"- **验证结论**：{status}",
        "- **验证方式**：纯数字验证（STL 水密/流形检测 + 外形尺寸核对 + CadQuery B-Rep 3D 布尔干涉检测；未进行实物 3D 打印）",
        f"- **板框形态**：`{dims.get('board_shape')}`（板角圆角 `{dims.get('board_corner_radius_mm')} mm`，外壳外圆角 `{dims.get('outer_corner_radius_mm')} mm`）",
        f"- **整壳外形**：`{dims['outer_w_mm']} × {dims['outer_h_mm']} × {dims['assembled_total_z_mm']} mm`（下壳高 `{dims['lower_z_mm']} mm`，上壳高 `{dims['upper_z_mm']} mm`）",
        f"- **预估耗材上限（PLA {pla_density} g/cm³ 实心体积）**：`{report['total_estimated_pla_g']} g`",
        "",
        "## 1. 网格与尺寸核对",
        "",
        "| 壳体 | 三角面数 | 水密 (Watertight) | 法向一致 | 实测尺寸 (mm) | 期望尺寸 (mm) | 最大误差 (mm) | 体积 (mm³) | 实心重量上限 (g) |",
        "| --- | ---: | :---: | :---: | --- | --- | ---: | ---: | ---: |",
    ]

    for key, label in (("bottom_shell", "下壳"), ("top_shell", "上壳")):
        m = meshes[key]
        vol_mm3 = m.get("volume_mm3", round(m["volume_cm3"] * 1000.0, 2))
        lines.append(
            f"| {label} | {m['triangles']} | {m['is_watertight']} | {m['is_winding_consistent']} | "
            f"{m['measured_extents_mm']} | {m['expected_extents_mm']} | {m['max_dim_error_mm']} | {vol_mm3} | {m['estimated_pla_g']} |"
        )

    lines.extend([
        "",
        "## 2. B-Rep 3D 干涉检查",
        "",
        f"- 下壳 vs PCB：`{inter['lower_vs_pcb_mm3']} mm³`",
        f"- 上壳 vs PCB：`{inter['upper_vs_pcb_mm3']} mm³`",
        f"- 下壳 vs 上壳：`{inter['lower_vs_upper_mm3']} mm³`",
        f"- 已检查器件包络数：`{inter.get('checked_component_count', 0)}`（跳过无包络/零高度器件数：`{inter.get('skipped_component_count', 0)}`）",
        f"- 器件干涉数量：`{len(inter['components'])}`",
    ])
    for skipped in inter.get("skipped_components", []):
        lines.append(f"  - 跳过检查器件 `{skipped['designator']}`（原因：`{skipped['reason']}`）")
    for comp_err in inter["components"]:
        lines.append(
            f"  - 碰撞器件 `{comp_err['designator']}`：下壳 `{comp_err['lower_collision_mm3']} mm³`，上壳 `{comp_err['upper_collision_mm3']} mm³`"
        )

    step_v = report.get("step_verification")
    if step_v:
        lines.extend([
            "",
            "### 2.1 可选真实 PCB STEP 高度反哺与真曲面 B-Rep 干涉校验",
            "",
            f"- **STEP 文件**：`{step_v['step_file']}`（对齐模式 `{step_v['alignment_mode']}`，实体数 `{step_v['solid_count']}`）",
            f"- **真曲面干涉体积**：下壳 vs STEP `{step_v['step_vs_lower_mm3']} mm³`，上壳 vs STEP `{step_v['step_vs_upper_mm3']} mm³` → **{'PASS' if step_v['brep_surface_pass'] else 'FAIL'}**",
            f"- **自动反填高度器件数**：`{len(step_v.get('backfilled_height_overrides_mm', {}))}`（`{step_v.get('backfilled_height_overrides_mm', {})}`）",
        ])

    lines.extend(["", "## 3. 固定结构（螺柱 / 无孔卡扣台阶）与接口开口", ""])
    ret = report.get("retention") or {}
    if ret:
        mode_label = (
            f"螺柱紧固（紧固件预设：`{ret.get('fastener_preset') or 'custom'}`）"
            if ret.get("mode") == "bosses"
            else "无孔板卡扣 + 板边限位台阶 + 上盖压筋（snap_ledge）"
        )
        lines.append(f"- **固定模式**：{mode_label}")
        if ret.get("mode") == "snap_ledge":
            added_ledges = [x["corner"] for x in ret.get("pcb_ledges", []) if x["status"] == "added"]
            added_ribs = [x["corner"] for x in ret.get("hold_down_ribs", []) if x["status"] == "added"]
            clips = [f"{x['wall']}(宽{x['width_mm']}mm)" for x in ret.get("snap_clips", [])]
            lines.append(f"  - 下壳板边限位台阶：{added_ledges or '无'}")
            lines.append(f"  - 上壳角落压筋：{added_ribs or '无'}")
            lines.append(f"  - 外周卡扣：{', '.join(clips) if clips else '未启用'}")
    if report["bosses"]:
        lines.append(f"- **螺柱数量**：{len(report['bosses'])}")
        for b in report["bosses"]:
            lines.append(
                f"  - `{b['hole_name']}` @ `({b['x_mm']}, {b['y_mm']}) mm`：PCB 孔径 `{b['pcb_drill_mm']} mm`，螺柱外径 `{b['boss_od_mm']} mm`"
            )
    elif ret.get("mode") != "snap_ledge":
        lines.append("- **螺柱数量**：0（该工程未检测到有效安装孔）")

    if report["cutouts"]:
        lines.append(f"- **接口开口数量**：{len(report['cutouts'])}")
        for c in report["cutouts"]:
            est_tag = " **[高度估算，需人工确认]**" if c.get("height_estimated") else ""
            lines.append(f"  - `{c['designator']}` ({c['category']}) → `{c['type']}`{est_tag}")
    else:
        lines.append("- **接口开口数量**：0")

    if report.get("header_slot_suggestions"):
        lines.extend(["", "## 4. 直插排针顶部开槽建议", ""])
        for sug in report["header_slot_suggestions"]:
            lines.append(f"- {sug['advice']}")

    pc = report.get("printability_check")
    if pc:
        wt = pc["min_wall_thickness_check"]
        bo = pc["bridging_overhang_check"]
        vb = pc["volume_and_bbox_check"]
        lines.extend([
            "",
            "## 5. FDM 3D 打印可制造性（DFM）数字体检",
            "",
            f"> **口径说明**：{pc['estimation_basis']}",
            "",
            f"- **最小壁厚检查**（参考 {pc['nozzle_diameter_mm']} mm 喷嘴，建议 ≥ {wt['recommended_min_wall_mm']} mm）："
            f"实测最小 `{wt['measured_min_wall_mm']} mm` → **{'PASS' if wt['pass'] else 'WARNING'}**",
        ])
        for w in wt["warnings"]:
            lines.append(f"  - 警告：{w}")

        lines.append(
            f"- **体积与耗材数字估算**：双壳水密总体积 `{vb['total_volume_mm3']} mm³`（`{vb['total_volume_cm3']} cm³`），"
            f"100% 实心上限 `{vb['solid_mass_upper_bound_g']} g`，2 圈壁厚 + 20% 填充切片近似 `{vb.get('estimated_mass_20pct_infill_g', vb['solid_mass_upper_bound_g'])} g`；"
            f"边界盒最大误差 `{vb['max_dim_error_mm']} mm`（常规 256 mm 热床可放：`{vb['fits_common_256mm_bed']}`）。"
        )
        lines.append(f"  - 估算假设：{vb['mass_estimation_assumption']}")

        mo = pc.get("mesh_overhang_check")
        if mo:
            bu = mo["bottom_shell_upright"]
            tu = mo["top_shell_upright"]
            ti = mo["top_shell_inverted_180"]
            lines.append(
                f"- **真实网格 >45° 悬垂分析（trimesh 三角面法向实算，已排除热床贴合底面）**："
                f"下壳正放 `{bu['overhang_area_ratio_pct']}%`（`{bu['overhang_area_mm2']} mm²`）；"
                f"上壳正放 `{tu['overhang_area_ratio_pct']}%`（`{tu['overhang_area_mm2']} mm²`） vs 倒扣 180° `{ti['overhang_area_ratio_pct']}%`（`{ti['overhang_area_mm2']} mm²`），"
                f"推荐上壳姿态 **`{mo['recommended_top_orientation']}`**（悬垂面积降幅 `{mo['top_overhang_area_reduction_pct']}%`）。"
            )

        if bo["cutout_checks"]:
            lines.append("- **接口开口桥接 / 悬垂风险评估**：")
            for item in bo["cutout_checks"]:
                lines.append(
                    f"  - `{item['designator']}`（`{item['cutout_type']}`，跨度 `{item['span_mm']} mm`，形态 `{item['geometry_type']}`，风险 `{item['risk_level']}`）：{item['advice']}"
                )
        if bo.get("counterbore_note"):
            lines.append(f"- **沉头孔提示**：{bo['counterbore_note']}")
        repairs = pc.get("auto_repairs_applied") or report.get("dfm_auto_repairs") or []
        if repairs:
            lines.append(f"- **已执行的 DFM 自动修复策略（{len(repairs)} 项）**：")
            for rep_item in repairs:
                lines.append(f"  - `{rep_item['strategy']}`：{rep_item['reason']}")

    lines.extend(["", "## 6. 器件高度估算提示（需人工核对）", ""])
    warnings = report.get("estimated_height_warnings", [])
    if warnings:
        lines.append("以下器件在工程元数据中无明确高度，已按封装类别采用默认值，**强烈建议核对实测高度并在配置中通过 `height_overrides_mm` 覆写**：")
        lines.append("")
        lines.append("| 位号 | 类别 | 使用高度 (mm) | 来源说明 |")
        lines.append("| --- | --- | ---: | --- |")
        for w in warnings:
            lines.append(f"| `{w['designator']}` | `{w['category']}` | {w['used_height_mm']} | {w['source']} |")
    else:
        lines.append("所有器件均具备明确高度或用户覆写值，无需额外估算确认。")

    advice = report["print_orientation_advice"]
    scp = report.get("suggested_config_patch")
    if scp and scp.get("actions"):
        lines.extend([
            "",
            "## 7. 自动收敛补丁建议（供 Agent / 二次迭代）",
            "",
            f"- **是否已零干涉且无阻塞 DFM 警告收敛**：`{scp['converged']}`",
        ])
        for act in scp["actions"]:
            lines.append(f"  - `[{act['severity']}] {act['code']}`：{act['reason']}")
        if scp.get("auto_applicable_patch"):
            lines.append(f"- **可直接应用的自动修复补丁**：`{scp['auto_applicable_patch']}`")

    lines.extend([
        "",
        "## 8. 打印方向建议（供切片参考）",
        "",
        f"- **下壳**：{advice['bottom_shell']}",
        f"- **上壳**：{advice['top_shell']}",
        "",
    ])
    return "\n".join(lines)
