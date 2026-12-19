# Spatial Noise Mapper & Intervention Assessment

A modular Python + QGIS (`PyQGIS` / `QGIS Processing`) application that ingests spatial acoustic measurements (`.csv`, `.geojson`, `.gpkg`), interpolates continuous noise surfaces and contour bands, produces QGIS-compatible project artifacts and styled cartographic maps, and generates prioritized urban noise intervention plans.

---

## Project Architecture

```text
spatial-noise-mapper/
├── app.py                        # Web server entry point (FastAPI + interactive Web GIS UI)
├── main.py                       # CLI entry point (--demo or custom datasets)
├── requirements.txt              # Python dependencies & PyQGIS setup notes
├── README.md
├── web/
│   ├── index.html                # Interactive Leaflet Web GIS & Intervention Dashboard
│   ├── styles.css
│   └── app.js
├── src/
│   ├── __init__.py
│   ├── noise_processor.py        # Validation, CRS normalization, L_eq acoustics, spatial joins, demo generator
│   ├── osm_data_fetcher.py       # Cached Overpass roads/land use + period/traffic-adjusted acoustic estimates
│   ├── qgis_mapper.py            # PyQGIS + Python geospatial fallback mapper (.png/.pdf, .gpkg, .qgz, .tif)
│   ├── intervention_engine.py    # Land-use/period exceedance scoring & action recommendations
│   └── web_api.py                # FastAPI REST endpoints & artifact download routes
├── scripts/
│   └── open_in_qgis.py           # Standalone PyQGIS runner & QGIS Desktop layer loader
└── tests/
    ├── test_pipeline.py          # Core geospatial & pipeline tests
    └── test_web_api.py           # Web API & upload/artifact tests
```

---

## Setup

### 1. Python Environment (Fallback & Core Geospatial Stack)
```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Optional Native PyQGIS Environment
`qgis.core` and `qgis.analysis` come bundled with QGIS Desktop / OSGeo4W rather than PyPI:
- **Windows:** Run scripts using `python-qgis.bat` (from `C:\Program Files\QGIS <ver>\bin\python-qgis.bat` or OSGeo4W Shell) with `--backend pyqgis` or `--backend auto`.
- **Linux (Ubuntu/Debian):** `sudo apt install qgis python3-qgis`
- **macOS:** `/Applications/QGIS.app/Contents/MacOS/bin/python3`

When PyQGIS is not on `PATH`, `--backend auto` gracefully uses the pure-Python geospatial stack (`geopandas`, `shapely`, `scipy`, `rasterio`, `matplotlib`) while still generating `.gpkg`, `.tif`, `.qgz`, and `.png` outputs.

---

## Running the Application

### Option A: Interactive Web Application (Recommended)
Launch the FastAPI + Leaflet Web GIS interface and open `http://127.0.0.1:8000` in your browser:
```bash
python app.py
```
From the web UI you can:
- Click **Click Map: Analyze Region** (enabled by default) to fetch OpenStreetMap roads, land use, and sensitive places for a 500 m, 1 km, or 2 km radius, then automatically model noise, assess interventions, and refresh the map and exports. Choose Day/Evening/Night and Low/Moderate/Heavy traffic before analyzing.
- Draw a custom study polygon and select **Analyze Polygon** to run the same workflow for a hand-drawn area. Manual sensor placement, pasted CSV, and file uploads remain available as fallbacks.
- Review the source status on the map toolbar. Overpass results are cached locally under `outputs/web_runs/osm_cache`; if Overpass is offline or rate-limited, the app clearly warns that it used synthetic local geometry instead.
- Click **Run Synthetic Demo** to explore interactive acoustic contours, zone boundaries, sensor popups, and ranked intervention cards.
- Upload your own `.csv`, `.geojson`, or `.gpkg` files with optional period filtering, grid resolution control, and custom `dBA` thresholds JSON.
- View both the interactive Leaflet map and the cartographic `noise_map.png` render, and download `.qgz`, `.gpkg`, `.tif`, `.png`/`.pdf`, `.json`, and `.md` artifacts directly.

### Option B: Standalone Mobile Platform (`mobile/` Expo App & `/mobile` PWA)
- **Native Mobile App (`mobile/`):** Cross-platform Expo / React Native TypeScript app (`MapScreen`, `FieldMeterScreen`, `InterventionsScreen`, `ExportsScreen`) with live microphone `dBA` metering, GPS geo-tagging, offline field queue, OSM region analysis, and QGIS file sharing. See [mobile/README.md](mobile/README.md) for setup (`npm install && npx expo start`).
- **Mobile Companion PWA (`/mobile`):** Open `http://<LAN-IP>:8000/mobile` on your phone browser (start backend with `python app.py --host 0.0.0.0 --port 8000 --no-browser`) for a touch-first 4-tab mobile UI with an installable PWA manifest.

### Option C: Command-Line Interface (CLI)
#### Run the Synthetic Urban Demo
Generates `data/sample_noise_points.csv` and `data/sample_zones.geojson`, then produces all map and report artifacts in `outputs/`:
```bash
python main.py --demo
```

### Run on Custom Location Data
Supply your own CSV (`latitude`, `longitude`, `dBA`, `timestamp`/`period`, optional `land_use`/`source_type`), GeoJSON, or GeoPackage:
```bash
python main.py \
  --points path/to/noise_points.csv \
  --zones path/to/zones.geojson \
  --output-dir outputs \
  --export-pdf
```

#### Useful CLI Flags
- `--period {Day,Evening,Night}` — Filter observations to a specific time-of-day window.
- `--on-invalid {raise,drop}` — Strictly fail on invalid coordinates/`dBA` (`raise`, default) or drop bad rows with warnings (`drop`).
- `--thresholds path/to/limits.json` — Override default WHO/municipal `dBA` limits per land use & period.
- `--backend {auto,pyqgis,fallback}` — Choose mapping backend (`auto` detects PyQGIS automatically).
- `--grid-resolution 20` — Set IDW interpolation cell size in meters.

---

## Generated Outputs

1. **Map & QGIS Artifacts (`outputs/`):**
   - `noise_map.png` (and optional `noise_map.pdf`) — Styled acoustic contour map with zone outlines, exceedance hotspots, scale bar, north arrow, and legend.
   - `noise_assessment.gpkg` — Multi-layer GeoPackage (`noise_contours`, `zones`, `noise_points`, `hotspots`).
   - `noise_surface.tif` — Georeferenced Float32 IDW `dBA` raster in auto-detected metric UTM CRS.
   - `noise_assessment.qgz` — Pre-styled QGIS project referencing the GeoPackage and GeoTIFF layers.
2. **Intervention Assessment (`outputs/`):**
   - `intervention_assessment.json` — Machine-readable summary of zone metrics, margins, drivers, and prioritized actions.
   - `intervention_report.md` — Human-readable assessment report and action plan.

Region analyses are available through `POST /api/analyze-region` with either `center_lat`, `center_lon`, and `radius_m`, or `polygon_coordinates` as `[longitude, latitude]` pairs. Requests may also specify `period`, `traffic_density`, grid resolution, custom thresholds, and PDF export.

---

## Opening Outputs in QGIS Desktop

1. **Direct Project Open:** Open QGIS Desktop and open `outputs/noise_assessment.qgz` (`Project -> Open...`). All layers (`Acoustic Noise Contours`, `Management Zones`, `Monitoring Sensors`, `Exceedance Hotspots`, `IDW Noise Surface`) load with pre-configured acoustic colors and extent.
2. **Via PyQGIS Console Script:** Inside QGIS Desktop (`Plugins -> Python Console`), run:
   ```python
   exec(open("scripts/open_in_qgis.py").read())
   ```
3. **Headless QGIS Execution:**
   ```bash
   python-qgis.bat scripts/open_in_qgis.py --demo
   ```

---

## Running Tests
```bash
pytest -v
```
