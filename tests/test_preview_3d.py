"""Unit tests for standalone offline interactive 3D HTML assembly preview."""

from __future__ import annotations

import json
import re
from pathlib import Path

from eprj3_enclosure.generator import generate_enclosure_artifacts
from eprj3_enclosure.parser import parse_project

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def test_preview_3d_html_offline_structure_and_embedded_scene(tmp_path: Path):
    geom = parse_project(FIXTURES / "rounded_rect_m3")
    report = generate_enclosure_artifacts(geom, outdir=tmp_path / "out", render_preview=False)

    assert report["artifacts"]["preview_3d_html"] == "preview_3d.html"
    html_path = tmp_path / "out" / "preview_3d.html"
    assert html_path.exists()
    html = html_path.read_text(encoding="utf-8")
    assert len(html) > 10_000

    # HTML5 structure & interactive controls
    assert html.startswith("<!DOCTYPE html>")
    assert "</html>" in html
    assert '<canvas id="canvas"></canvas>' in html
    assert 'id="explode-slider"' in html
    assert 'id="btn-print-bed"' in html
    for toggle_id in ("ly-pcb", "ly-comp-ok", "ly-comp-est", "ly-upper", "ly-lower", "ly-keepout", "ly-highlights"):
        assert f'id="{toggle_id}"' in html

    # Strictly offline-safe: zero CDN URLs and zero fetch() calls that fail under file:// CORS
    assert "http://" not in html
    assert "https://" not in html
    assert "fetch(" not in html

    # Extract and validate embedded scene JSON payload
    m = re.search(r'<script id="scene-data" type="application/json">(.*?)</script>', html, re.S)
    assert m is not None
    scene = json.loads(m.group(1).replace("<\\/", "</"))

    assert scene["project_name"] == "rounded_rect_m3"
    assert scene["verification_mode"] == "digital_only"
    assert scene["digital_verification_pass"] is True
    assert scene["board"]["w"] == 60.0
    assert scene["board"]["h"] == 40.0
    assert scene["board"]["corner_r"] == 3.0
    assert len(scene["mounting_holes"]) == 4
    assert len(scene["keepouts"]) == 8  # 4 bosses + 4 wall strips
    assert scene["verified_height_count"] == 2
    assert scene["estimated_height_count"] == 2
    assert len(scene["lower_shell"]["faces"]) > 100
    assert len(scene["upper_shell"]["faces"]) > 100
    assert scene["mesh_overhang_check"]["recommended_top_orientation"] == "inverted_180"
    assert any(h["kind"] == "plug_relief" for h in scene["feature_highlights"])
