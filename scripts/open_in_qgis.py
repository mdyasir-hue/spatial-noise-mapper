"""Standalone PyQGIS / QGIS Processing entry point.

Usage options:
1. Inside QGIS Desktop Python Console:
       exec(open("scripts/open_in_qgis.py").read())
   This loads `outputs/noise_assessment.gpkg` and `outputs/noise_surface.tif`
   into the active QGIS canvas with acoustic color symbology.
2. Headless QGIS Python (OSGeo4W / `python-qgis.bat`):
       python-qgis.bat scripts/open_in_qgis.py --demo
   Runs the full pipeline forcing the native PyQGIS backend.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def load_outputs_into_qgis_desktop(output_dir: str | Path = "outputs") -> None:
    """Load generated GeoPackage and GeoTIFF layers into an active QGIS Desktop project."""
    from qgis.core import (  # type: ignore
        QgsCategorizedSymbolRenderer,
        QgsColorRampShader,
        QgsFillSymbol,
        QgsMarkerSymbol,
        QgsProject,
        QgsRasterLayer,
        QgsRasterShader,
        QgsRendererCategory,
        QgsSingleBandPseudoColorRenderer,
        QgsVectorLayer,
    )
    from qgis.PyQt.QtGui import QColor  # type: ignore

    from src.qgis_mapper import ACOUSTIC_BANDS

    out_path = Path(output_dir)
    gpkg = out_path / "noise_assessment.gpkg"
    tif = out_path / "noise_surface.tif"

    if not gpkg.exists():
        raise FileNotFoundError(f"GeoPackage not found at {gpkg}. Run main.py first.")

    project = QgsProject.instance()
    project.clear()

    if tif.exists():
        rlayer = QgsRasterLayer(str(tif), "IDW Noise Surface (dBA)")
        shader = QgsRasterShader()
        ramp = QgsColorRampShader()
        ramp.setColorRampType(QgsColorRampShader.Interpolated)
        ramp.setColorRampItemList([
            QgsColorRampShader.ColorRampItem(high, QColor(hex_c), label)
            for _, high, label, hex_c in ACOUSTIC_BANDS
        ])
        shader.setRasterShaderFunction(ramp)
        rlayer.setRenderer(QgsSingleBandPseudoColorRenderer(rlayer.dataProvider(), 1, shader))
        project.addMapLayer(rlayer)

    contours = QgsVectorLayer(f"{gpkg}|layername=noise_contours", "Acoustic Noise Contours (dBA)", "ogr")
    if contours.isValid():
        cats = []
        for _, _, label, hex_c in ACOUSTIC_BANDS:
            sym = QgsFillSymbol.createSimple({"color": hex_c, "outline_color": "#475569", "outline_width": "0.18"})
            sym.setOpacity(0.75)
            cats.append(QgsRendererCategory(label, sym, label))
        contours.setRenderer(QgsCategorizedSymbolRenderer("band_label", cats))
        project.addMapLayer(contours)

    zones = QgsVectorLayer(f"{gpkg}|layername=zones", "Management Zones", "ogr")
    if zones.isValid():
        z_sym = QgsFillSymbol.createSimple({"style": "no", "outline_color": "#0f172a", "outline_width": "0.55", "outline_style": "dash"})
        zones.renderer().setSymbol(z_sym)
        project.addMapLayer(zones)

    pts = QgsVectorLayer(f"{gpkg}|layername=noise_points", "Monitoring Sensors", "ogr")
    if pts.isValid():
        p_sym = QgsMarkerSymbol.createSimple({"color": "#1e293b", "outline_color": "#ffffff", "size": "2.6"})
        pts.renderer().setSymbol(p_sym)
        project.addMapLayer(pts)

    hotspots = QgsVectorLayer(f"{gpkg}|layername=hotspots", "Exceedance Hotspots", "ogr")
    if hotspots.isValid():
        h_sym = QgsMarkerSymbol.createSimple({"color": "#dc2626", "outline_color": "#ffffff", "size": "3.8"})
        hotspots.renderer().setSymbol(h_sym)
        project.addMapLayer(hotspots)

    qgz_out = out_path / "noise_assessment_desktop.qgz"
    project.write(str(qgz_out))
    print(f"Loaded acoustic layers into QGIS project and saved to {qgz_out}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Standalone PyQGIS runner and QGIS Desktop loader.")
    parser.add_argument("--load-only", action="store_true", help="Load existing outputs into active QGIS instance.")
    parser.add_argument("--demo", action="store_true", help="Run full demo pipeline using PyQGIS backend.")
    parser.add_argument("--output-dir", default=str(PROJECT_ROOT / "outputs"), help="Output directory.")
    args = parser.parse_args()

    if args.demo:
        from main import run_pipeline

        run_pipeline(
            demo=True,
            output_dir=args.output_dir,
            backend="pyqgis",
        )
    else:
        load_outputs_into_qgis_desktop(args.output_dir)


if __name__ == "__main__":
    # When executed via exec() inside QGIS Console, sys.argv has no flags -> loads outputs.
    main()
