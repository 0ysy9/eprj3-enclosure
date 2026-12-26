"""Tests for CLI entry points, Keepout spec builder, and lightweight MCP server tools."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from eprj3_enclosure import mcp_server
from eprj3_enclosure.parser import parse_project
from eprj3_enclosure.writeback import build_keepout_specs

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def test_keepout_spec_builder():
    geom = parse_project(FIXTURES / "rounded_rect_m3")
    specs = build_keepout_specs(geom)
    assert len(specs) == 8  # 4 screw bosses + 4 wall strips
    boss_specs = [s for s in specs if s["layer"] == 12]
    wall_specs = [s for s in specs if s["layer"] == 1]
    assert len(boss_specs) == 4
    assert len(wall_specs) == 4
    assert all(s["ruleType"] == [2, 5] for s in boss_specs)
    assert all(s["ruleType"] == [2] for s in wall_specs)


def test_cli_non_rect_exits_with_code_2(tmp_path: Path):
    proc = subprocess.run(
        [sys.executable, "-m", "eprj3_enclosure.cli", "run", "-i", str(FIXTURES / "non_rect_lshape"), "-o", str(tmp_path / "out")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    err = json.loads(proc.stderr.strip())
    assert err["ok"] is False
    assert err["error_type"] == "UnsupportedBoardError"


def test_cli_run_rounded_rect(tmp_path: Path):
    outdir = tmp_path / "run_out"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "eprj3_enclosure.cli",
            "run",
            "-i",
            str(FIXTURES / "rounded_rect_m3"),
            "-o",
            str(outdir),
            "--no-preview",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["digital_verification_pass"] is True
    assert (outdir / "board_geometry.json").exists()
    assert (outdir / "bottom_shell.stl").exists()
    assert (outdir / "top_shell.stl").exists()
    assert (outdir / "assembly_report.md").exists()


def test_mcp_server_tools(tmp_path: Path):
    assert mcp_server.mcp.name == "eprj3-enclosure"
    cfg_res = mcp_server.get_default_config()
    assert "default_config" in cfg_res
    assert "enable_header_top_slots" in cfg_res["default_config"]

    geom_path = tmp_path / "geom.json"
    parse_res = mcp_server.parse_eprj3(str(FIXTURES / "rounded_rect_m3"), str(geom_path))
    assert parse_res["board"]["shape"] == "rounded_rectangle"
    assert geom_path.exists()

    gen_res = mcp_server.generate_enclosure(str(geom_path), str(tmp_path / "mcp_out"), render_preview=False)
    assert gen_res["digital_verification_pass"] is True
    assert "suggested_config_patch" in gen_res


def test_mcp_diagnose_patch_converge_single_round(tmp_path: Path):
    """Agent loop: thin-wall + enclosed-bridge failure -> plan_enclosure_fixes -> re-generate converges in 1 round."""
    geom_path = tmp_path / "double_sided_geom.json"
    mcp_server.parse_eprj3(str(FIXTURES / "regression" / "double_sided_sensor"), str(geom_path))

    # Deliberately start with a bad config: thin walls (0.85mm) + bridge auto-downgrade disabled
    bad_cfg = tmp_path / "bad_cfg.json"
    bad_cfg.write_text(
        json.dumps({
            "wall_thickness_mm": 0.85,
            "top_bottom_thickness_mm": 0.9,
            "corner_fillet_mm": 0.8,
            "dfm_auto_downgrade_bridges": False,
            "dfm_auto_thicken_walls": False,
        }),
        encoding="utf-8",
    )

    out1 = tmp_path / "round1"
    rep1 = mcp_server.generate_enclosure(str(geom_path), str(out1), config_json_path=str(bad_cfg), render_preview=False)
    assert rep1["suggested_config_patch"]["converged"] is False
    assert rep1["suggested_config_patch"]["auto_applicable_patch"]["dfm_auto_thicken_walls"] is True
    assert rep1["suggested_config_patch"]["auto_applicable_patch"]["dfm_auto_downgrade_bridges"] is True

    # Agent calls plan_enclosure_fixes without guessing any parameters
    fixed_cfg = tmp_path / "fixed_cfg.json"
    plan = mcp_server.plan_enclosure_fixes(
        report_json_path=str(out1 / "assembly_report.json"),
        config_json_path=str(bad_cfg),
        output_config_path=str(fixed_cfg),
    )
    assert plan["converged"] is False
    assert fixed_cfg.exists()
    assert plan["applied_patch"]["dfm_auto_thicken_walls"] is True
    assert plan["applied_patch"]["dfm_auto_downgrade_bridges"] is True

    # Round 2 with planned config -> zero interference, zero DFM warnings, converged == True!
    out2 = tmp_path / "round2"
    rep2 = mcp_server.generate_enclosure(str(geom_path), str(out2), config_json_path=str(fixed_cfg), render_preview=False)
    assert rep2["digital_verification_pass"] is True
    assert rep2["printability_check"]["min_wall_thickness_check"]["pass"] is True
    assert rep2["suggested_config_patch"]["converged"] is True
    assert rep2["suggested_config_patch"]["auto_applicable_patch"] == {}

