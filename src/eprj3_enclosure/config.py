"""Configuration loading and error types for eprj3-enclosure.

All environment-dependent paths and CLI binary locations come from CLI flags,
config files, or environment variables — never hardcoded host paths.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any


class EnclosureError(Exception):
    """Base error for eprj3-enclosure."""


class UnsupportedBoardError(EnclosureError):
    """Raised when PCB board outline is not supported in v1 (e.g. non-rectangular/complex polygon)."""


class ProjectParseError(EnclosureError):
    """Raised when an .eprj3 / .epro2 / .epcb2 project cannot be parsed."""


class CliWritebackError(EnclosureError):
    """Raised when JLCEDA Pro CLI Keepout write-back or verification fails."""


FASTENER_PRESETS: dict[str, dict[str, float]] = {
    "M2": {
        "boss_od_mm": 4.6,
        "boss_bottom_hole_d_mm": 1.8,
        "boss_top_hole_d_mm": 2.3,
        "boss_top_cbore_d_mm": 4.2,
        "boss_top_cbore_depth_mm": 1.0,
    },
    "M2.5": {
        "boss_od_mm": 5.4,
        "boss_bottom_hole_d_mm": 2.2,
        "boss_top_hole_d_mm": 2.8,
        "boss_top_cbore_d_mm": 5.0,
        "boss_top_cbore_depth_mm": 1.1,
    },
    "M3": {
        "boss_od_mm": 6.4,
        "boss_bottom_hole_d_mm": 2.8,
        "boss_top_hole_d_mm": 3.4,
        "boss_top_cbore_d_mm": 6.0,
        "boss_top_cbore_depth_mm": 1.2,
    },
    "M2_heatset": {
        "boss_od_mm": 5.6,
        "boss_bottom_hole_d_mm": 3.2,
        "boss_top_hole_d_mm": 2.3,
        "boss_top_cbore_d_mm": 4.2,
        "boss_top_cbore_depth_mm": 1.0,
    },
    "M2.5_heatset": {
        "boss_od_mm": 6.4,
        "boss_bottom_hole_d_mm": 4.0,
        "boss_top_hole_d_mm": 2.8,
        "boss_top_cbore_d_mm": 5.0,
        "boss_top_cbore_depth_mm": 1.1,
    },
    "M3_heatset": {
        "boss_od_mm": 7.4,
        "boss_bottom_hole_d_mm": 4.6,
        "boss_top_hole_d_mm": 3.4,
        "boss_top_cbore_d_mm": 6.0,
        "boss_top_cbore_depth_mm": 1.2,
    },
}


@dataclass
class EnclosureConfig:
    """Parametric enclosure & Keepout settings (all dimensions in mm)."""

    wall_thickness_mm: float = 2.0
    top_bottom_thickness_mm: float = 2.0
    xy_clearance_mm: float = 0.5
    min_bottom_clearance_mm: float = 3.0
    top_component_margin_mm: float = 2.0
    corner_fillet_mm: float = 2.0

    # Mounting & retention strategy:
    # - "auto": bosses when mounting_holes > 0, else snap_ledge (PCB ledge + hold-down ribs + snap-fit clips)
    # - "bosses": screw bosses only
    # - "snap_ledge": force holeless retention (PCB ledge + upper hold-down ribs + snap-fit clips)
    retention_mode: str = "auto"
    fastener_preset: str = "custom"  # custom | M2 | M2.5 | M3 | M2_heatset | M2.5_heatset | M3_heatset

    # Mounting boss parameters (default sized for M3 hardware; overridden by fastener_preset when != "custom")
    boss_od_mm: float = 6.4
    boss_bottom_hole_d_mm: float = 2.8
    boss_top_hole_d_mm: float = 3.4
    boss_top_cbore_d_mm: float = 6.0
    boss_top_cbore_depth_mm: float = 1.2

    # Holeless board retention parameters (PCB corner ledge + upper hold-down ribs + perimeter snap clips)
    pcb_ledge_inward_mm: float = 1.2
    pcb_ledge_length_mm: float = 4.5
    enable_snap_clips: bool = True
    snap_clip_width_mm: float = 8.0
    snap_clip_thickness_mm: float = 1.4
    snap_clip_drop_mm: float = 3.2
    snap_clip_clearance_mm: float = 0.2

    # Interface opening clearances
    port_clearance_xy_mm: float = 0.8
    port_clearance_z_top_mm: float = 0.8
    port_clearance_z_bot_mm: float = 0.3
    button_window_margin_mm: float = 0.8
    led_window_diameter_mm: float = 2.6

    # DFM auto-repair strategies
    dfm_auto_downgrade_bridges: bool = True
    dfm_bridge_warn_mm: float = 10.0
    dfm_port_plug_relief_mm: float = 0.8
    dfm_auto_thicken_walls: bool = False
    dfm_min_wall_mm: float = 1.2

    # Optional features
    enable_header_top_slots: bool = False
    header_slot_margin_mm: float = 0.8
    enable_vents: bool = False
    vent_slot_length_mm: float = 8.0
    vent_slot_width_mm: float = 1.8
    vent_slot_pitch_mm: float = 3.6
    vent_slot_count: int = 3

    # Keepout write-back parameters
    boss_keepout_margin_mm: float = 0.5
    wall_keepout_inset_mm: float = 1.2

    # Digital verification & filament estimation
    dim_tolerance_mm: float = 0.05
    pla_density_g_per_cm3: float = 1.24

    # Optional board thickness override in mm (None = use parsed LAYER_PHYS thickness)
    board_thickness_override_mm: float | None = None

    # Per-component manual height overrides: {"J1": 3.26, "H1": 8.5}
    height_overrides_mm: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.retention_mode not in ("auto", "bosses", "snap_ledge"):
            raise ValueError(f"Unsupported retention_mode: {self.retention_mode!r} (expected auto|bosses|snap_ledge)")
        if self.fastener_preset != "custom":
            if self.fastener_preset not in FASTENER_PRESETS:
                valid = ", ".join(sorted(FASTENER_PRESETS.keys()))
                raise ValueError(f"Unsupported fastener_preset: {self.fastener_preset!r} (valid: custom, {valid})")
            preset_vals = FASTENER_PRESETS[self.fastener_preset]
            # Apply preset values only where the field is still at its class default
            defaults = {
                "boss_od_mm": 6.4,
                "boss_bottom_hole_d_mm": 2.8,
                "boss_top_hole_d_mm": 3.4,
                "boss_top_cbore_d_mm": 6.0,
                "boss_top_cbore_depth_mm": 1.2,
            }
            for k, v in preset_vals.items():
                if getattr(self, k) == defaults[k]:
                    setattr(self, k, v)
        if self.board_thickness_override_mm is not None:
            val = float(self.board_thickness_override_mm)
            if val <= 0.0:
                raise ValueError(f"board_thickness_override_mm must be > 0, got {self.board_thickness_override_mm}")
            self.board_thickness_override_mm = val
        if self.pla_density_g_per_cm3 <= 0.0:
            raise ValueError(f"pla_density_g_per_cm3 must be > 0, got {self.pla_density_g_per_cm3}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_file(cls, path: str | Path | None) -> "EnclosureConfig":
        if not path:
            return cls()
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        valid_fields = set(cls.__dataclass_fields__.keys())
        unknown = sorted(set(raw.keys()) - valid_fields)
        if unknown:
            raise ValueError(f"Unknown config parameter(s): {', '.join(unknown)}")
        return cls(**raw)


def get_cli_binary(explicit: str | None = None) -> str:
    """Resolve JLCEDA Pro CLI executable from arg or environment variable."""
    return explicit or os.environ.get("LCEDA_CLI_BIN") or "lceda-pro"
