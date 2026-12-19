/* Frontend controller for Spatial Noise Mapper & Intervention Studio */

let mapInstance = null;
const layerGroups = {
  contours: null,
  zones: null,
  points: null,
  hotspots: null,
  draft: null,
  selection: null,
};

// Interactive zero-file builder state
let interactionMode = "analyze"; // "analyze" | "sensor" | "zone" | "study-polygon" | "pan"
let customSensors = [];
let customZones = [];
let draftZoneVertices = [];
let studyPolygonVertices = [];
let nextSensorCounter = 1;
let nextZoneCounter = 1;
let regionRequestInFlight = false;

const SAMPLE_PASTE_CSV = [
  "sensor_id,latitude,longitude,dBA,period,land_use,source_type",
  "LOC-01,45.5210,-122.6810,69.5,Day,Quiet/Sensitive,Arterial Road Traffic",
  "LOC-02,45.5222,-122.6795,62.0,Night,Quiet/Sensitive,HVAC / Mechanical",
  "LOC-03,45.5235,-122.6710,71.2,Evening,Residential,Construction Activity",
  "LOC-04,45.5242,-122.6680,53.5,Day,Residential,Local Street Traffic",
  "LOC-05,45.5160,-122.6650,74.8,Night,Commercial,Heavy Freight / Bus",
].join("\n");

const PRIORITY_BORDER = {
  Critical: "#dc2626",
  High: "#ea580c",
  Medium: "#ca8a04",
  "Compliant / Low": "#16a34a",
};

const ARTIFACT_LABELS = {
  "noise_assessment.qgz": ["QGIS Project (.qgz)", "QGIS"],
  "noise_assessment.gpkg": ["GeoPackage Layers (.gpkg)", "GIS"],
  "noise_surface.tif": ["IDW GeoTIFF Surface (.tif)", "RASTER"],
  "noise_map.png": ["Styled Map Image (.png)", "PNG"],
  "noise_map.pdf": ["Vector Map Layout (.pdf)", "PDF"],
  "intervention_assessment.json": ["Assessment Data (.json)", "JSON"],
  "intervention_report.md": ["Intervention Report (.md)", "MD"],
};

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function setLoading(active, message) {
  const overlay = document.getElementById("loadingOverlay");
  const txt = document.getElementById("loadingText");
  if (message) txt.textContent = message;
  overlay.classList.toggle("hidden", !active);
}

function showAlert(kind, message) {
  const el = document.getElementById("alertBanner");
  if (!message) {
    el.className = "alert hidden";
    el.textContent = "";
    return;
  }
  el.className = `alert ${kind}`;
  el.textContent = message;
}

function switchResultTab(tabId) {
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabId);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === tabId);
  });
  if (tabId === "tab-map" && mapInstance) {
    setTimeout(() => mapInstance.invalidateSize(), 60);
  }
}

function initTabs() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchResultTab(btn.dataset.tab));
  });

  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".mode-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".mode-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(btn.dataset.mode).classList.add("active");
      if (btn.dataset.mode === "mode-builder") {
        switchResultTab("tab-map");
      }
    });
  });
}

function updateInteractionMode(nextMode) {
  interactionMode = nextMode;
  const btnAnalyze = document.getElementById("btnToggleAnalyze");
  const btnSensor = document.getElementById("btnTogglePickSensor");
  const btnZone = document.getElementById("btnToggleDrawZone");
  const btnStudyPolygon = document.getElementById("btnToggleStudyPolygon");
  const hint = document.getElementById("mapModeHint");
  const mapEl = document.getElementById("leafletMap");

  btnAnalyze.classList.toggle("active", interactionMode === "analyze");
  btnSensor.classList.toggle("active", interactionMode === "sensor");
  btnZone.classList.toggle("active", interactionMode === "zone");
  btnStudyPolygon.classList.toggle("active", interactionMode === "study-polygon");
  mapEl.classList.toggle("crosshair-mode", interactionMode !== "pan");

  if (interactionMode === "analyze") {
    hint.textContent = `Click-to-Analyze: click the map to model a ${Number(document.getElementById("studyRadius").value) >= 1000 ? `${Number(document.getElementById("studyRadius").value) / 1000} km` : `${document.getElementById("studyRadius").value} m`} radius`;
    switchResultTab("tab-map");
  } else if (interactionMode === "sensor") {
    hint.textContent = "Map Click Mode: Adding Sensors (click anywhere on map)";
    switchResultTab("tab-map");
  } else if (interactionMode === "zone") {
    hint.textContent = "Zone Draw Mode: Click 3+ corners on map, then click Finish Zone";
    switchResultTab("tab-map");
  } else if (interactionMode === "study-polygon") {
    hint.textContent = "Study Polygon Mode: click 3+ corners, then Analyze Polygon";
    switchResultTab("tab-map");
  } else {
    hint.textContent = "Pan / Inspect Mode";
  }
}

function renderStudyPolygonDraft() {
  if (!mapInstance || !layerGroups.selection || typeof L === "undefined") return;
  layerGroups.selection.clearLayers();
  const latlngs = studyPolygonVertices.map(([lon, lat]) => [lat, lon]);
  if (latlngs.length >= 2) {
    L.polyline(latlngs, { color: "#facc15", weight: 3, dashArray: "6 5" }).addTo(layerGroups.selection);
  }
  latlngs.forEach((point) => {
    L.circleMarker(point, {
      radius: 5,
      fillColor: "#facc15",
      color: "#0f172a",
      weight: 1.5,
      fillOpacity: 1,
    }).addTo(layerGroups.selection);
  });
}

function showStudySelection(region) {
  if (!mapInstance || !layerGroups.selection || typeof L === "undefined") return;
  layerGroups.selection.clearLayers();
  if (region.polygon_coordinates) {
    const latlngs = region.polygon_coordinates.map(([lon, lat]) => [lat, lon]);
    L.polygon(latlngs, {
      color: "#facc15",
      weight: 3,
      dashArray: "7 5",
      fillColor: "#facc15",
      fillOpacity: 0.12,
    }).addTo(layerGroups.selection);
  } else {
    L.circle([region.center_lat, region.center_lon], {
      radius: region.radius_m,
      color: "#facc15",
      weight: 3,
      dashArray: "7 5",
      fillColor: "#facc15",
      fillOpacity: 0.1,
    }).addTo(layerGroups.selection);
  }
}

function renderDraftOverlay() {
  if (!mapInstance || !layerGroups.draft || typeof L === "undefined") return;
  layerGroups.draft.clearLayers();

  customZones.forEach((z) => {
    const latlngs = z.coordinates.map(([lon, lat]) => [lat, lon]);
    L.polygon(latlngs, {
      color: "#38bdf8",
      weight: 2.2,
      dashArray: "5 4",
      fillOpacity: 0.14,
    })
      .bindPopup(`<strong>${escapeHtml(z.zone_name)}</strong> (${escapeHtml(z.land_use)})`)
      .addTo(layerGroups.draft);
  });

  if (draftZoneVertices.length > 0) {
    const latlngs = draftZoneVertices.map(([lon, lat]) => [lat, lon]);
    if (latlngs.length >= 2) {
      L.polyline(latlngs, { color: "#facc15", weight: 2, dashArray: "4 4" }).addTo(layerGroups.draft);
    }
    latlngs.forEach((pt) => {
      L.circleMarker(pt, {
        radius: 5,
        fillColor: "#facc15",
        color: "#0f172a",
        weight: 1.5,
        fillOpacity: 1,
      }).addTo(layerGroups.draft);
    });
  }

  customSensors.forEach((s) => {
    L.circleMarker([s.latitude, s.longitude], {
      radius: 6.5,
      fillColor: "#38bdf8",
      color: "#0f172a",
      weight: 1.5,
      fillOpacity: 0.95,
    })
      .bindPopup(
        `<strong>${escapeHtml(s.sensor_id)}</strong><br/>${s.dba} dBA (${escapeHtml(s.period)})<br/>${escapeHtml(s.land_use)} · ${escapeHtml(s.source_type)}`
      )
      .addTo(layerGroups.draft);
  });
}

function renderPlacedList() {
  document.getElementById("placedCounts").textContent =
    `${customSensors.length} sensor${customSensors.length === 1 ? "" : "s"} · ${customZones.length} zone${customZones.length === 1 ? "" : "s"}`;

  const container = document.getElementById("placedSensorsList");
  if (customSensors.length === 0 && customZones.length === 0) {
    container.innerHTML =
      '<div class="empty-mini">Click anywhere on the map (or "+ At Map Center") to place custom sensor readings.</div>';
    renderDraftOverlay();
    return;
  }

  const zoneItems = customZones
    .map(
      (z, idx) => `
      <div class="placed-item">
        <div class="placed-item-info">
          <strong>⬠ ${escapeHtml(z.zone_name)}</strong>
          <span class="placed-item-sub">${escapeHtml(z.land_use)} · ${z.coordinates.length} vertices</span>
        </div>
        <button type="button" class="btn-remove" data-remove-zone="${idx}" title="Remove zone">&times;</button>
      </div>
    `
    )
    .join("");

  const sensorItems = customSensors
    .map(
      (s, idx) => `
      <div class="placed-item">
        <div class="placed-item-info">
          <strong>${escapeHtml(s.sensor_id)}</strong>
          <span class="placed-item-sub">${s.latitude.toFixed(4)}, ${s.longitude.toFixed(4)} · ${escapeHtml(s.period)} · ${escapeHtml(s.land_use)}</span>
        </div>
        <div class="placed-item-controls">
          <input type="number" class="placed-dba-input" data-edit-dba="${idx}" value="${s.dba}" min="0" max="140" step="0.5" title="Edit dBA" />
          <button type="button" class="btn-remove" data-remove-sensor="${idx}" title="Remove sensor">&times;</button>
        </div>
      </div>
    `
    )
    .join("");

  container.innerHTML = zoneItems + sensorItems;

  container.querySelectorAll("[data-edit-dba]").forEach((inp) => {
    inp.addEventListener("change", (ev) => {
      const idx = Number(ev.target.dataset.editDba);
      const val = Number(ev.target.value);
      if (!Number.isNaN(val) && customSensors[idx]) {
        customSensors[idx].dba = val;
        renderDraftOverlay();
      }
    });
  });

  container.querySelectorAll("[data-remove-sensor]").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      customSensors.splice(Number(ev.target.dataset.removeSensor), 1);
      renderPlacedList();
    });
  });

  container.querySelectorAll("[data-remove-zone]").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      customZones.splice(Number(ev.target.dataset.removeZone), 1);
      renderPlacedList();
    });
  });

  renderDraftOverlay();
}

function addSensorAt(lat, lon) {
  const dba = Number(document.getElementById("brushDba").value);
  if (Number.isNaN(dba) || dba < 0 || dba > 140) {
    showAlert("error", "Sensor dBA must be between 0 and 140.");
    return;
  }
  showAlert(null, "");
  customSensors.push({
    sensor_id: `PT-${String(nextSensorCounter++).padStart(3, "0")}`,
    latitude: Number(lat.toFixed(6)),
    longitude: Number(lon.toFixed(6)),
    dba,
    period: document.getElementById("brushPeriod").value,
    land_use: document.getElementById("brushLandUse").value,
    source_type: document.getElementById("brushSource").value,
  });
  renderPlacedList();
}

function finishDraftZone() {
  if (draftZoneVertices.length < 3) {
    showAlert("error", "Click at least 3 points on the map to form a zone polygon.");
    return;
  }
  const name = document.getElementById("zoneBrushName").value.trim() || `Custom Zone ${nextZoneCounter}`;
  const landUse = document.getElementById("zoneBrushLandUse").value;
  customZones.push({
    zone_id: `CZ-${String(nextZoneCounter++).padStart(2, "0")}`,
    zone_name: name,
    land_use: landUse,
    coordinates: [...draftZoneVertices],
  });
  draftZoneVertices = [];
  document.getElementById("zoneVertexCount").textContent = "0";
  document.getElementById("btnFinishZone").classList.add("hidden");
  updateInteractionMode("analyze");
  renderPlacedList();
}

async function jumpToLocation() {
  const query = document.getElementById("locationQuery").value.trim();
  if (!query || !mapInstance) return;
  showAlert(null, "");

  // Direct "lat, lon" parsing
  const latLonMatch = query.match(/^\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*$/);
  if (latLonMatch) {
    const lat = Number(latLonMatch[1]);
    const lon = Number(latLonMatch[2]);
    if (lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180) {
      mapInstance.setView([lat, lon], 14);
      switchResultTab("tab-map");
      return;
    }
  }

  // Place / address lookup via OpenStreetMap Nominatim
  try {
    const url = `https://nominatim.openstreetmap.org/search?format=json&limit=1&q=${encodeURIComponent(query)}`;
    const resp = await fetch(url);
    const matches = await resp.json();
    if (!matches.length) {
      showAlert("warning", `Location "${query}" not found. Try "lat, lon" (e.g. 51.507, -0.127).`);
      return;
    }
    const hit = matches[0];
    mapInstance.setView([Number(hit.lat), Number(hit.lon)], 14);
    switchResultTab("tab-map");
  } catch {
    showAlert("warning", "Place search failed (offline). Enter coordinates as 'lat, lon' instead.");
  }
}

function useBrowserGps() {
  if (!navigator.geolocation || !mapInstance) {
    showAlert("warning", "Browser GPS geolocation is unavailable; pan the map or enter 'lat, lon'.");
    return;
  }
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      mapInstance.setView([pos.coords.latitude, pos.coords.longitude], 15);
      switchResultTab("tab-map");
    },
    (err) => {
      showAlert("warning", `Could not access GPS location: ${err.message}`);
    },
    { enableHighAccuracy: true, timeout: 8000 }
  );
}

function initMap(acousticBands) {
  if (typeof L === "undefined") {
    document.getElementById("leafletMap").innerHTML =
      '<div style="padding:24px;color:#0f172a;">Leaflet CDN is unavailable offline. Use <strong>Paste CSV</strong> and inspect the <strong>Cartographic Map Render</strong> tab.</div>';
    return;
  }

  mapInstance = L.map("leafletMap", { zoomControl: true }).setView([45.52, -122.67], 13);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: "&copy; OpenStreetMap contributors",
    maxZoom: 19,
  }).addTo(mapInstance);

  layerGroups.contours = L.layerGroup().addTo(mapInstance);
  layerGroups.zones = L.layerGroup().addTo(mapInstance);
  layerGroups.points = L.layerGroup().addTo(mapInstance);
  layerGroups.hotspots = L.layerGroup().addTo(mapInstance);
  layerGroups.draft = L.layerGroup().addTo(mapInstance);
  layerGroups.selection = L.layerGroup().addTo(mapInstance);

  mapInstance.on("click", (ev) => {
    if (interactionMode === "analyze") {
      const region = {
        center_lat: ev.latlng.lat,
        center_lon: ev.latlng.lng,
        radius_m: Number(document.getElementById("studyRadius").value),
      };
      showStudySelection(region);
      runRegionAnalysis(region);
    } else if (interactionMode === "study-polygon") {
      studyPolygonVertices.push([Number(ev.latlng.lng.toFixed(6)), Number(ev.latlng.lat.toFixed(6))]);
      document.getElementById("studyVertexCount").textContent = String(studyPolygonVertices.length);
      document.getElementById("btnFinishStudyPolygon").classList.remove("hidden");
      renderStudyPolygonDraft();
    } else if (interactionMode === "sensor") {
      addSensorAt(ev.latlng.lat, ev.latlng.lng);
    } else if (interactionMode === "zone") {
      draftZoneVertices.push([Number(ev.latlng.lng.toFixed(6)), Number(ev.latlng.lat.toFixed(6))]);
      document.getElementById("zoneVertexCount").textContent = String(draftZoneVertices.length);
      document.getElementById("btnFinishZone").classList.remove("hidden");
      renderDraftOverlay();
    }
  });

  const legend = document.getElementById("mapLegend");
  legend.innerHTML = (acousticBands || [])
    .map(
      (b) =>
        `<div class="legend-item"><span class="legend-swatch" style="background:${escapeHtml(b.color)}"></span><span>${escapeHtml(b.label)}</span></div>`
    )
    .join("");

  const toggleMap = {
    chkContours: "contours",
    chkZones: "zones",
    chkPoints: "points",
    chkHotspots: "hotspots",
  };
  Object.entries(toggleMap).forEach(([chkId, key]) => {
    document.getElementById(chkId).addEventListener("change", (ev) => {
      if (!mapInstance || !layerGroups[key]) return;
      if (ev.target.checked) {
        layerGroups[key].addTo(mapInstance);
      } else {
        mapInstance.removeLayer(layerGroups[key]);
      }
    });
  });

  updateInteractionMode("analyze");
}

function renderMapLayers(layersGeoJson, zoneAssessments = []) {
  if (!mapInstance || typeof L === "undefined") return;

  ["contours", "zones", "points", "hotspots"].forEach((key) => layerGroups[key].clearLayers());
  const assessmentsByZone = new Map(zoneAssessments.map((zone) => [String(zone.zone_id), zone]));
  const recommendationPopup = (zoneId) => {
    const zone = assessmentsByZone.get(String(zoneId));
    const action = zone?.recommended_interventions?.[0]?.action;
    return action ? `<br/>Recommended: ${escapeHtml(action)}` : "";
  };
  const boundsLayers = [];

  if (layersGeoJson.contours?.features?.length) {
    const contourLayer = L.geoJSON(layersGeoJson.contours, {
      style: (feat) => ({
        fillColor: feat.properties.hex_color || "#fdae61",
        fillOpacity: 0.62,
        color: "#334155",
        weight: 0.6,
      }),
      onEachFeature: (feat, layer) => {
        layer.bindPopup(
          `<strong>${escapeHtml(feat.properties.band_label)}</strong><br/>Area: ${feat.properties.area_km2} km²`
        );
      },
    });
    contourLayer.addTo(layerGroups.contours);
    boundsLayers.push(contourLayer);
  }

  if (layersGeoJson.zones?.features?.length) {
    const zoneLayer = L.geoJSON(layersGeoJson.zones, {
      style: (feat) => ({
        color: PRIORITY_BORDER[feat.properties.priority_tier] || "#0f172a",
        weight: 2.4,
        dashArray: "6 4",
        fillOpacity: 0.05,
      }),
      onEachFeature: (feat, layer) => {
        const p = feat.properties;
        const sign = p.exceedance_margin_dba > 0 ? "+" : "";
        layer.bindPopup(
          `<strong>${escapeHtml(p.zone_name)}</strong> (${escapeHtml(p.land_use)})<br/>` +
            `Measured L_eq: <b>${Number(p.measured_leq_dba).toFixed(1)} dBA</b><br/>` +
            `Limit Margin: <b>${sign}${Number(p.exceedance_margin_dba).toFixed(1)} dBA</b><br/>` +
            `Priority: <b>${escapeHtml(p.priority_tier)}</b><br/>` +
            `Driver: ${escapeHtml(p.primary_driver)}` +
            recommendationPopup(p.zone_id)
        );
      },
    });
    zoneLayer.addTo(layerGroups.zones);
    boundsLayers.push(zoneLayer);
  }

  if (layersGeoJson.points?.features?.length) {
    const ptLayer = L.geoJSON(layersGeoJson.points, {
      pointToLayer: (feat, latlng) => {
        const exceeding = Boolean(feat.properties.is_exceeding);
        return L.circleMarker(latlng, {
          radius: exceeding ? 5 : 4,
          fillColor: exceeding ? "#dc2626" : "#1e293b",
          color: "#ffffff",
          weight: 1.2,
          fillOpacity: 0.9,
        });
      },
      onEachFeature: (feat, layer) => {
        const p = feat.properties;
        const sign = p.exceedance_dba > 0 ? "+" : "";
        layer.bindPopup(
          `<strong>${escapeHtml(p.sensor_id)}</strong> — ${escapeHtml(p.zone_name)}<br/>` +
            `Measured: <b>${Number(p.dba).toFixed(1)} dBA</b> (Limit: ${Number(p.threshold_dba).toFixed(1)} dBA, ${sign}${Number(p.exceedance_dba).toFixed(1)})<br/>` +
            `Period: ${escapeHtml(p.period)} | Source: ${escapeHtml(p.source_type)}` +
            recommendationPopup(p.zone_id)
        );
      },
    });
    ptLayer.addTo(layerGroups.points);
    boundsLayers.push(ptLayer);
  }

  if (layersGeoJson.hotspots?.features?.length) {
    const hsLayer = L.geoJSON(layersGeoJson.hotspots, {
      pointToLayer: (feat, latlng) =>
        L.circleMarker(latlng, {
          radius: 8,
          fillColor: "transparent",
          color: "#991b1b",
          weight: 2,
        }),
    });
    hsLayer.addTo(layerGroups.hotspots);
  }

  if (boundsLayers.length > 0) {
    const group = L.featureGroup(boundsLayers);
    mapInstance.fitBounds(group.getBounds().pad(0.08));
  }
}

function renderResults(payload) {
  const s = payload.summary;
  const criticalOrHigh = payload.zone_assessments.filter(
    (z) => z.priority_tier === "Critical" || z.priority_tier === "High"
  ).length;

  document.getElementById("kpiLeq").textContent = `${Number(s.overall_leq_dba).toFixed(1)} dBA`;
  document.getElementById("kpiExceeding").textContent = `${s.total_exceeding_observations} / ${s.total_observations}`;
  document.getElementById("kpiCritical").textContent = `${criticalOrHigh} / ${payload.zone_assessments.length}`;
  document.getElementById("kpiEngine").textContent = `${s.metric_crs} · ${
    s.backend_used === "pyqgis" ? "PyQGIS" : "Python GIS"
  }`;

  if (payload.region) {
    const sourceLabel = payload.region.data_source.replaceAll("_", " ");
    document.getElementById("mapModeHint").textContent =
      `OSM ${sourceLabel}: ${payload.region.roads_count} roads · ${payload.region.railways_count} railways · ${payload.region.zones_count} zones · ${payload.region.points_count} modeled points`;
  }

  if (s.warnings && s.warnings.length > 0) {
    showAlert("warning", `Validation warnings: ${s.warnings.join(" | ")}`);
  } else {
    showAlert(null, "");
  }

  const exportList = document.getElementById("exportList");
  const artifactEntries = Object.entries(payload.artifacts || {});
  if (artifactEntries.length === 0) {
    exportList.innerHTML = '<div class="empty-state">No export files generated.</div>';
  } else {
    exportList.innerHTML = artifactEntries
      .map(([fname, url]) => {
        const [label, tag] = ARTIFACT_LABELS[fname] || [fname, "FILE"];
        return `<a class="export-link" href="${escapeHtml(url)}" download="${escapeHtml(fname)}"><span>${escapeHtml(label)}</span><span class="export-tag">${escapeHtml(tag)}</span></a>`;
      })
      .join("");
  }

  const pngUrl = payload.artifacts?.["noise_map.png"];
  const staticWrap = document.getElementById("staticMapWrap");
  if (pngUrl) {
    staticWrap.innerHTML = `<img src="${escapeHtml(pngUrl)}?t=${Date.now()}" alt="Generated Spatial Noise Map" />`;
  }

  const zonesContainer = document.getElementById("zonesContainer");
  if (!payload.zone_assessments.length) {
    zonesContainer.innerHTML = '<div class="empty-state">No zones assessed.</div>';
  } else {
    zonesContainer.innerHTML = payload.zone_assessments
      .map((z) => {
        const tierKey = z.priority_tier.startsWith("Compliant") ? "Compliant" : z.priority_tier;
        const sign = z.exceedance_margin_dba > 0 ? "+" : "";
        const actionsHtml = (z.recommended_interventions || [])
          .map(
            (act) => `
              <div class="action-item">
                <strong>[${escapeHtml(act.category)}]</strong> ${escapeHtml(act.action)}
                <div class="action-meta">
                  Expected: ${escapeHtml(act.expected_reduction_dba)} · Complexity: ${escapeHtml(act.implementation_complexity)} · Timeframe: ${escapeHtml(act.timeframe)}
                </div>
              </div>
            `
          )
          .join("");

        return `
          <article class="zone-card tier-${escapeHtml(tierKey)}">
            <div class="zone-header">
              <span class="zone-title">${escapeHtml(z.zone_name)} <small>(${escapeHtml(z.land_use)})</small></span>
              <span class="tier-badge tier-bg-${escapeHtml(tierKey)}">${escapeHtml(z.priority_tier)} · Score ${z.priority_score}</span>
            </div>
            <div class="zone-metrics">
              <span>L_eq: <strong>${Number(z.measured_leq_dba).toFixed(1)} dBA</strong></span>
              <span>Worst Period: <strong>${escapeHtml(z.worst_period)} (${sign}${Number(z.exceedance_margin_dba).toFixed(1)} dBA vs ${Number(z.applicable_threshold_dba).toFixed(1)})</strong></span>
              <span>Area: <strong>${z.affected_area_km2} km²</strong></span>
              <span>Est. Affected Pop.: <strong>${Number(z.affected_population_proxy).toLocaleString()}</strong></span>
              <span>Driver: <strong>${escapeHtml(z.primary_noise_driver)}</strong></span>
            </div>
            <div class="action-list">${actionsHtml}</div>
          </article>
        `;
      })
      .join("");
  }

  const tbody = document.querySelector("#hotspotsTable tbody");
  if (!payload.top_point_hotspots?.length) {
    tbody.innerHTML = '<tr><td colspan="7" class="empty-cell">No exceeding point hotspots detected.</td></tr>';
  } else {
    tbody.innerHTML = payload.top_point_hotspots
      .map(
        (h) => `
        <tr>
          <td><code>${escapeHtml(h.sensor_id)}</code></td>
          <td>${escapeHtml(h.zone_name)}</td>
          <td>${escapeHtml(h.period)}</td>
          <td>${Number(h.measured_dba).toFixed(1)} dBA</td>
          <td>${Number(h.threshold_dba).toFixed(1)} dBA</td>
          <td><strong>+${Number(h.exceedance_dba).toFixed(1)} dBA</strong></td>
          <td>${escapeHtml(h.source_type)}</td>
        </tr>
      `
      )
      .join("");
  }

  document.getElementById("reportPreview").textContent = payload.report_markdown || "";
  renderMapLayers(payload.layers_geojson || {}, payload.zone_assessments || []);
}

function getSharedOptions() {
  return {
    input_crs: document.getElementById("inputCrs").value,
    period_filter: document.getElementById("periodFilter").value,
    on_invalid: document.getElementById("onInvalid").value,
    grid_resolution_m: Number(document.getElementById("gridResolution").value),
    thresholds_json: document.getElementById("thresholdsJson").value,
    export_pdf: document.getElementById("exportPdf").checked,
  };
}

async function runRegionAnalysis(region) {
  if (regionRequestInFlight) return;
  regionRequestInFlight = true;
  setLoading(true, "Fetching OpenStreetMap roads and zones, modeling sound levels, and generating reports...");
  showAlert(null, "");
  try {
    const opts = getSharedOptions();
    const resp = await fetch("/api/analyze-region", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...region,
        period: document.getElementById("studyPeriod").value,
        traffic_density: document.getElementById("trafficDensity").value,
        grid_resolution_m: opts.grid_resolution_m,
        thresholds_json: opts.thresholds_json,
        export_pdf: opts.export_pdf,
        backend: "auto",
      }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Region analysis failed.");
    renderResults(data);
  } catch (err) {
    showAlert("error", err.message);
    document.getElementById("mapModeHint").textContent = "Region analysis failed; adjust the selection and try again.";
  } finally {
    regionRequestInFlight = false;
    setLoading(false);
  }
}

function finishStudyPolygon() {
  if (studyPolygonVertices.length < 3) {
    showAlert("error", "Click at least 3 points on the map to define a study polygon.");
    return;
  }
  const region = { polygon_coordinates: [...studyPolygonVertices] };
  showStudySelection(region);
  studyPolygonVertices = [];
  document.getElementById("studyVertexCount").textContent = "0";
  document.getElementById("btnFinishStudyPolygon").classList.add("hidden");
  updateInteractionMode("analyze");
  runRegionAnalysis(region);
}

async function runDemo() {
  setLoading(true, "Generating synthetic urban noise data & computing contours...");
  showAlert(null, "");
  try {
    const opts = getSharedOptions();
    const fd = new FormData();
    fd.append("period_filter", opts.period_filter);
    fd.append("grid_resolution_m", String(opts.grid_resolution_m));
    fd.append("thresholds_json", opts.thresholds_json);
    fd.append("export_pdf", opts.export_pdf ? "true" : "false");

    const resp = await fetch("/api/run-demo", { method: "POST", body: fd });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Demo execution failed.");
    renderResults(data);
  } catch (err) {
    showAlert("error", err.message);
  } finally {
    setLoading(false);
  }
}

async function runBuilderAnalysis() {
  if (customSensors.length === 0) {
    showAlert("error", "Place at least one sensor on the map (or click '+ At Map Center') first.");
    return;
  }
  setLoading(true, "Interpolating custom location surface & scoring interventions...");
  showAlert(null, "");
  try {
    const opts = getSharedOptions();
    const resp = await fetch("/api/analyze-inline", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        points: customSensors,
        zones: customZones,
        ...opts,
      }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Custom location analysis failed.");
    renderResults(data);
  } catch (err) {
    showAlert("error", err.message);
  } finally {
    setLoading(false);
  }
}

async function runPasteAnalysis() {
  const csvText = document.getElementById("pasteCsvText").value.trim();
  if (!csvText) {
    showAlert("error", "Paste or enter CSV noise rows before analyzing.");
    return;
  }
  setLoading(true, "Validating pasted readings & computing noise contours...");
  showAlert(null, "");
  try {
    const opts = getSharedOptions();
    const resp = await fetch("/api/analyze-inline", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        csv_text: csvText,
        zones_geojson: document.getElementById("pasteZonesGeojson").value.trim(),
        ...opts,
      }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Pasted CSV analysis failed.");
    renderResults(data);
  } catch (err) {
    showAlert("error", err.message);
  } finally {
    setLoading(false);
  }
}

async function runCustomUpload(ev) {
  ev.preventDefault();
  const pointsInput = document.getElementById("pointsFile");
  if (!pointsInput.files.length) {
    showAlert("error", "Please select a noise points file (.csv, .geojson, or .gpkg).");
    return;
  }

  setLoading(true, "Validating uploaded dataset, interpolating IDW surface & scoring interventions...");
  showAlert(null, "");
  try {
    const opts = getSharedOptions();
    const fd = new FormData(ev.target);
    fd.set("input_crs", opts.input_crs);
    fd.set("period_filter", opts.period_filter);
    fd.set("on_invalid", opts.on_invalid);
    fd.set("grid_resolution_m", String(opts.grid_resolution_m));
    fd.set("thresholds_json", opts.thresholds_json);
    fd.set("export_pdf", opts.export_pdf ? "true" : "false");

    const resp = await fetch("/api/analyze", { method: "POST", body: fd });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Analysis failed.");
    renderResults(data);
  } catch (err) {
    showAlert("error", err.message);
  } finally {
    setLoading(false);
  }
}

async function bootstrap() {
  initTabs();
  const slider = document.getElementById("gridResolution");
  const sliderLabel = document.getElementById("gridResVal");
  slider.addEventListener("input", () => {
    sliderLabel.textContent = slider.value;
  });

  document.getElementById("pasteCsvText").value = SAMPLE_PASTE_CSV;
  document.getElementById("btnLoadSampleCsv").addEventListener("click", () => {
    document.getElementById("pasteCsvText").value = SAMPLE_PASTE_CSV;
  });

  document.getElementById("btnGoLocation").addEventListener("click", jumpToLocation);
  document.getElementById("locationQuery").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      jumpToLocation();
    }
  });
  document.getElementById("btnUseGps").addEventListener("click", useBrowserGps);

  document.getElementById("btnToggleAnalyze").addEventListener("click", () => {
    updateInteractionMode(interactionMode === "analyze" ? "pan" : "analyze");
  });
  document.getElementById("btnTogglePickSensor").addEventListener("click", () => {
    updateInteractionMode(interactionMode === "sensor" ? "analyze" : "sensor");
  });
  document.getElementById("studyRadius").addEventListener("change", () => {
    if (interactionMode === "analyze") updateInteractionMode("analyze");
  });
  document.getElementById("btnAddCenterSensor").addEventListener("click", () => {
    if (!mapInstance) return;
    const center = mapInstance.getCenter();
    addSensorAt(center.lat, center.lng);
  });

  document.getElementById("btnToggleDrawZone").addEventListener("click", () => {
    if (interactionMode === "zone") {
      draftZoneVertices = [];
      document.getElementById("zoneVertexCount").textContent = "0";
      document.getElementById("btnFinishZone").classList.add("hidden");
      updateInteractionMode("analyze");
      renderDraftOverlay();
    } else {
      updateInteractionMode("zone");
    }
  });
  document.getElementById("btnFinishZone").addEventListener("click", finishDraftZone);

  document.getElementById("btnToggleStudyPolygon").addEventListener("click", () => {
    if (interactionMode === "study-polygon") {
      studyPolygonVertices = [];
      document.getElementById("studyVertexCount").textContent = "0";
      document.getElementById("btnFinishStudyPolygon").classList.add("hidden");
      layerGroups.selection?.clearLayers();
      updateInteractionMode("analyze");
    } else {
      studyPolygonVertices = [];
      document.getElementById("studyVertexCount").textContent = "0";
      document.getElementById("btnFinishStudyPolygon").classList.add("hidden");
      updateInteractionMode("study-polygon");
      renderStudyPolygonDraft();
    }
  });
  document.getElementById("btnFinishStudyPolygon").addEventListener("click", finishStudyPolygon);

  document.getElementById("btnClearPlaced").addEventListener("click", () => {
    customSensors = [];
    customZones = [];
    draftZoneVertices = [];
    nextSensorCounter = 1;
    nextZoneCounter = 1;
    document.getElementById("zoneVertexCount").textContent = "0";
    document.getElementById("btnFinishZone").classList.add("hidden");
    renderPlacedList();
  });

  try {
    const resp = await fetch("/api/health");
    const health = await resp.json();
    const badge = document.getElementById("backendStatus");
    badge.textContent = health.pyqgis_available
      ? "PyQGIS + Web GIS Ready"
      : "Python Geospatial Engine Ready";
    initMap(health.acoustic_bands);
  } catch {
    document.getElementById("backendStatus").textContent = "Backend Offline";
    initMap([]);
  }

  document.getElementById("btnRunDemo").addEventListener("click", runDemo);
  document.getElementById("btnAnalyzeBuilder").addEventListener("click", runBuilderAnalysis);
  document.getElementById("btnAnalyzePaste").addEventListener("click", runPasteAnalysis);
  document.getElementById("uploadForm").addEventListener("submit", runCustomUpload);
}

window.addEventListener("DOMContentLoaded", bootstrap);
