"""Lightweight MCP server for eprj3-enclosure (stdio transport).

Exposes deterministic tools for AI coding/EDA agents:
- parse_eprj3: offline parse .eprj3/.epro2/.epcb2 -> board_geometry.json
- generate_enclosure: board_geometry.json -> STL/STEP + digital verification report
- writeback_keepouts: write screw-boss & inner-wall Keepouts to an .eprj3 copy via CLI
- get_default_config: inspect available parametric configuration & height-override keys
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:  # mcp 1.x compatibility
    from mcp.server.fastmcp import FastMCP as _MCPServer

from .config import EnclosureConfig
from .parser import parse_project

mcp = _MCPServer("eprj3-enclosure")


@mcp.tool()
def get_default_config() -> dict[str, Any]:
    """Return the default EnclosureConfig parameters and supported override keys."""
    return {
        "default_config": EnclosureConfig().to_dict(),
        "notes": {
            "height_overrides_mm": "Dict mapping component designator to verified height in mm, e.g. {'J1': 3.26}.",
            "enable_header_top_slots": "Set true to cut top slots over vertical pin headers and reduce overall height.",
            "enable_vents": "Set true to cut top-face cooling vent slots away from bosses and windows.",
        },
    }


@mcp.tool()
def parse_eprj3(input_path: str, output_json_path: str = "") -> dict[str, Any]:
    """Parse a JLCEDA Pro .eprj3 directory/file, .epro2 archive, or .epcb2 file into board_geometry.json."""
    geom = parse_project(input_path)
    saved_to = None
    if output_json_path:
        out = Path(output_json_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(geom, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        saved_to = str(out)
    return {
        "saved_to": saved_to,
        "board": geom["board"],
        "summary": geom["summary"],
        "mounting_holes": geom["mounting_holes"],
        "interfaces": [
            {
                "designator": c["designator"],
                "category": c["category"],
                "side": c["side"],
                "facing_edge": c["facing_edge"],
                "height": c["height"],
            }
            for c in geom["components"]
            if c["category"] in ("usb_c", "usb", "button", "led", "header", "connector")
        ],
    }


@mcp.tool()
def generate_enclosure(
    geometry_json_path: str,
    outdir: str,
    config_json_path: str = "",
    render_preview: bool = True,
) -> dict[str, Any]:
    """Generate parametric bottom & top STL/STEP shells and digital verification report from board_geometry.json."""
    from .generator import generate_enclosure_artifacts

    geom = json.loads(Path(geometry_json_path).read_text(encoding="utf-8"))
    cfg = EnclosureConfig.from_file(config_json_path or None)
    return generate_enclosure_artifacts(geom, outdir=outdir, cfg=cfg, render_preview=render_preview)


@mcp.tool()
def writeback_keepouts(
    geometry_json_path: str,
    project_dir: str,
    copy_dir: str,
    config_json_path: str = "",
    cli_bin: str = "",
    verify_reopen: bool = True,
) -> dict[str, Any]:
    """Write screw-boss & inner-wall Keepouts into a copy of an .eprj3 project via JLCEDA Pro CLI."""
    from .writeback import writeback_keepouts_to_copy

    geom = json.loads(Path(geometry_json_path).read_text(encoding="utf-8"))
    cfg = EnclosureConfig.from_file(config_json_path or None)
    return writeback_keepouts_to_copy(
        geom=geom,
        project_dir=project_dir,
        copy_dir=copy_dir,
        cfg=cfg,
        cli_bin=cli_bin or None,
        verify_reopen=verify_reopen,
    )


def run_stdio_server() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    run_stdio_server()
