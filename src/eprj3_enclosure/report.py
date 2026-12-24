"""Assembly inspection report (Markdown) and 3D preview renderer."""

from __future__ import annotations

from pathlib import Path
from typing import Any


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
    status = "PASS（数字验证通过）" if report["digital_verification_pass"] else "FAIL（存在异常项）"

    lines = [
        f"# 装配检查与数字验证报告：{report.get('project_name', 'unknown')}",
        "",
        f"- **验证结论**：{status}",
        "- **验证方式**：纯数字验证（STL 水密/流形检测 + 外形尺寸核对 + CadQuery B-Rep 3D 布尔干涉检测；未进行 3D 打印实打）",
        f"- **板框形态**：`{dims.get('board_shape')}`（板角圆角 `{dims.get('board_corner_radius_mm')} mm`，外壳外圆角 `{dims.get('outer_corner_radius_mm')} mm`）",
        f"- **整壳外形**：`{dims['outer_w_mm']} × {dims['outer_h_mm']} × {dims['assembled_total_z_mm']} mm`（下壳高 `{dims['lower_z_mm']} mm`，上壳高 `{dims['upper_z_mm']} mm`）",
        f"- **预估耗材（PLA 1.24 g/cm³）**：`{report['total_estimated_pla_g']} g`",
        "",
        "## 1. 网格与尺寸核对",
        "",
        "| 壳体 | 三角面数 | 水密 (Watertight) | 法向一致 | 实测尺寸 (mm) | 期望尺寸 (mm) | 最大误差 (mm) | 预估耗材 (g) |",
        "| --- | ---: | :---: | :---: | --- | --- | ---: | ---: |",
    ]

    for key, label in (("bottom_shell", "下壳"), ("top_shell", "上壳")):
        m = meshes[key]
        lines.append(
            f"| {label} | {m['triangles']} | {m['is_watertight']} | {m['is_winding_consistent']} | "
            f"{m['measured_extents_mm']} | {m['expected_extents_mm']} | {m['max_dim_error_mm']} | {m['estimated_pla_g']} |"
        )

    lines.extend([
        "",
        "## 2. B-Rep 3D 干涉检查",
        "",
        f"- 下壳 vs PCB：`{inter['lower_vs_pcb_mm3']} mm³`",
        f"- 上壳 vs PCB：`{inter['upper_vs_pcb_mm3']} mm³`",
        f"- 下壳 vs 上壳：`{inter['lower_vs_upper_mm3']} mm³`",
        f"- 器件干涉数量：`{len(inter['components'])}`",
    ])
    for comp_err in inter["components"]:
        lines.append(
            f"  - 碰撞器件 `{comp_err['designator']}`：下壳 `{comp_err['lower_collision_mm3']} mm³`，上壳 `{comp_err['upper_collision_mm3']} mm³`"
        )

    lines.extend(["", "## 3. 螺柱与接口开口", ""])
    if report["bosses"]:
        lines.append(f"- **螺柱数量**：{len(report['bosses'])}")
        for b in report["bosses"]:
            lines.append(
                f"  - `{b['hole_name']}` @ `({b['x_mm']}, {b['y_mm']}) mm`：PCB 孔径 `{b['pcb_drill_mm']} mm`，螺柱外径 `{b['boss_od_mm']} mm`"
            )
    else:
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

    lines.extend(["", "## 5. 器件高度估算提示（需人工核对）", ""])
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
    lines.extend([
        "",
        "## 6. 打印方向建议（供切片参考）",
        "",
        f"- **下壳**：{advice['bottom_shell']}",
        f"- **上壳**：{advice['top_shell']}",
        "",
    ])
    return "\n".join(lines)
