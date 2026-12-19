/* Mobile PWA controller matching mobile/ Expo client features */

let mMap = null;
const mLayers = {
  region: null,
  contours: null,
  zones: null,
  points: null,
};

let selRadius = 1000;
let selPeriod = "Day";
let selTraffic = "Moderate";
let currentRun = null;

// Live Mic Meter state
let audioCtx = null;
let micStream = null;
let analyser = null;
let meterTimer = null;
let calOffset = 0;
let currentDba = 58.0;
const QUEUE_KEY = "noise_mapper_pwa_queue_v1";
let fieldQueue = JSON.parse(localStorage.getItem(QUEUE_KEY) || "[]");

function esc(v) {
  return String(v ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function tierColor(tier) {
  if (tier === "Critical") return "#dc2626";
  if (tier === "High") return "#ea580c";
  if (tier === "Medium") return "#ca8a04";
  return "#16a34a";
}

function initNavigation() {
  document.querySelectorAll(".m-nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".m-nav-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".m-tab").forEach((t) => t.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(btn.dataset.tab).classList.add("active");
      if (btn.dataset.tab === "tab-map" && mMap) {
        setTimeout(() => mMap.invalidateSize(), 60);
      }
    });
  });

  document.querySelectorAll(".m-pill-group").forEach((grp) => {
    grp.querySelectorAll(".m-pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        grp.querySelectorAll(".m-pill").forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        if (grp.dataset.group === "radius") selRadius = Number(pill.dataset.val);
        if (grp.dataset.group === "period") selPeriod = pill.dataset.val;
        if (grp.dataset.group === "traffic") selTraffic = pill.dataset.val;
      });
    });
  });
}

function initMobileMap() {
  if (typeof L === "undefined") return;
  mMap = L.map("mMap", { zoomControl: false }).setView([12.2958, 76.6394], 14);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: "&copy; OpenStreetMap",
    maxZoom: 19,
  }).addTo(mMap);

  mLayers.region = L.layerGroup().addTo(mMap);
  mLayers.contours = L.layerGroup().addTo(mMap);
  mLayers.zones = L.layerGroup().addTo(mMap);
  mLayers.points = L.layerGroup().addTo(mMap);

  mMap.on("click", (ev) => {
    void analyzeRegionAt(ev.latlng.lat, ev.latlng.lng);
  });
}

function setMapBusy(busy) {
  document.getElementById("mLoading").classList.toggle("hidden", !busy);
}

function renderRun(payload) {
  currentRun = payload;
  const s = payload.summary;
  const regionInfo = payload.region
    ? ` · ${payload.region.data_source} (${payload.region.roads_count} roads, ${payload.region.zones_count} zones)`
    : "";

  document.getElementById("mSubtitle").textContent = `L_eq ${Number(s.overall_leq_dba).toFixed(1)} dBA · ${s.total_exceeding_observations}/${s.total_observations} exceeding`;
  document.getElementById("mSummaryStrip").innerHTML =
    `<strong>L_eq: ${Number(s.overall_leq_dba).toFixed(1)} dBA</strong> · ` +
    `${s.total_exceeding_observations}/${s.total_observations} exceeding · ` +
    `${payload.zone_assessments.length} zones${esc(regionInfo)}`;

  if (mMap && typeof L !== "undefined") {
    mLayers.contours.clearLayers();
    mLayers.zones.clearLayers();
    mLayers.points.clearLayers();

    const fitTargets = [];
    if (payload.layers_geojson?.contours?.features?.length) {
      const cl = L.geoJSON(payload.layers_geojson.contours, {
        style: (f) => ({
          fillColor: f.properties.hex_color || "#fdae61",
          fillOpacity: 0.58,
          color: "#334155",
          weight: 0.6,
        }),
      }).addTo(mLayers.contours);
      fitTargets.push(cl);
    }
    if (payload.layers_geojson?.zones?.features?.length) {
      const zl = L.geoJSON(payload.layers_geojson.zones, {
        style: (f) => ({
          color: tierColor(f.properties.priority_tier),
          weight: 2,
          dashArray: "5 4",
          fillOpacity: 0.05,
        }),
        onEachFeature: (f, layer) => {
          const p = f.properties;
          layer.bindPopup(`<strong>${esc(p.zone_name)}</strong><br/>L_eq: ${Number(p.measured_leq_dba).toFixed(1)} dBA (${esc(p.priority_tier)})`);
        },
      }).addTo(mLayers.zones);
      fitTargets.push(zl);
    }
    if (payload.layers_geojson?.points?.features?.length) {
      const pl = L.geoJSON(payload.layers_geojson.points, {
        pointToLayer: (f, latlng) =>
          L.circleMarker(latlng, {
            radius: f.properties.is_exceeding ? 5 : 4,
            fillColor: f.properties.is_exceeding ? "#dc2626" : "#16a34a",
            color: "#fff",
            weight: 1.2,
            fillOpacity: 0.9,
          }),
        onEachFeature: (f, layer) => {
          const p = f.properties;
          layer.bindPopup(`<strong>${esc(p.sensor_id)}</strong>: ${Number(p.dba).toFixed(1)} dBA<br/>${esc(p.source_type)}`);
        },
      }).addTo(mLayers.points);
      fitTargets.push(pl);
    }
    if (fitTargets.length > 0) {
      mMap.fitBounds(L.featureGroup(fitTargets).getBounds().pad(0.08));
    }
  }

  // Interventions tab
  const actionsEl = document.getElementById("mActionsList");
  actionsEl.innerHTML = payload.zone_assessments
    .map((z) => {
      const col = tierColor(z.priority_tier);
      const sign = z.exceedance_margin_dba > 0 ? "+" : "";
      const acts = (z.recommended_interventions || [])
        .map((a) => `<div class="m-action"><strong>[${esc(a.category)}]</strong> ${esc(a.action)}<div class="m-muted-label">Expected ${esc(a.expected_reduction_dba)} · ${esc(a.timeframe)}</div></div>`)
        .join("");
      return `
        <div class="m-zone-card" style="border-left-color:${col}">
          <div class="m-zone-top">
            <span>${esc(z.zone_name)}</span>
            <span class="m-tier" style="background:${col}">${esc(z.priority_tier)}</span>
          </div>
          <div class="m-muted-label">${esc(z.land_use)} · L_eq ${Number(z.measured_leq_dba).toFixed(1)} dBA · ${esc(z.worst_period)} ${sign}${Number(z.exceedance_margin_dba).toFixed(1)} dBA · ${esc(z.primary_noise_driver)}</div>
          ${acts}
        </div>
      `;
    })
    .join("");

  // Exports tab
  const expEl = document.getElementById("mExportsBox");
  const pngUrl = payload.artifacts?.["noise_map.png"];
  const linksHtml = Object.entries(payload.artifacts || {})
    .map(([name, url]) => `<a class="m-list-row" href="${esc(url)}" download="${esc(name)}"><span>${esc(name)}</span><span style="color:#38bdf8;font-weight:700">Save</span></a>`)
    .join("");
  expEl.innerHTML = (pngUrl ? `<img class="m-preview-img" src="${esc(pngUrl)}?t=${Date.now()}" alt="Noise Map" />` : "") + linksHtml;

  void refreshHistory();
}

async function analyzeRegionAt(lat, lon) {
  if (mLayers.region && typeof L !== "undefined") {
    mLayers.region.clearLayers();
    L.circle([lat, lon], { radius: selRadius, color: "#38bdf8", weight: 2, fillOpacity: 0.1 }).addTo(mLayers.region);
  }
  setMapBusy(true);
  try {
    const resp = await fetch("/api/analyze-region", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        center_lat: lat,
        center_lon: lon,
        radius_m: selRadius,
        period: selPeriod,
        traffic_density: selTraffic,
        grid_resolution_m: 30,
      }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Region analysis failed.");
    renderRun(data);
  } catch (err) {
    document.getElementById("mSummaryStrip").textContent = `Error: ${err.message}`;
  } finally {
    setMapBusy(false);
  }
}

async function jumpLocation() {
  const q = document.getElementById("mLocInput").value.trim();
  if (!q || !mMap) return;
  const match = q.match(/^\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*$/);
  if (match) {
    const lat = Number(match[1]);
    const lon = Number(match[2]);
    mMap.setView([lat, lon], 14);
    await analyzeRegionAt(lat, lon);
    return;
  }
  try {
    const resp = await fetch(`https://nominatim.openstreetmap.org/search?format=json&limit=1&q=${encodeURIComponent(q)}`);
    const hits = await resp.json();
    if (hits.length) {
      const lat = Number(hits[0].lat);
      const lon = Number(hits[0].lon);
      mMap.setView([lat, lon], 14);
      await analyzeRegionAt(lat, lon);
    }
  } catch {
    document.getElementById("mSummaryStrip").textContent = "Place lookup failed offline; enter lat, lon directly.";
  }
}

function renderQueue() {
  localStorage.setItem(QUEUE_KEY, JSON.stringify(fieldQueue));
  document.getElementById("mQueueTitle").textContent = `Offline Queue (${fieldQueue.length})`;
  const el = document.getElementById("mQueueList");
  if (!fieldQueue.length) {
    el.innerHTML = '<div class="m-muted-label">No captured points yet.</div>';
    return;
  }
  el.innerHTML = fieldQueue
    .map(
      (q, i) => `
      <div class="m-list-row">
        <div>
          <strong>${esc(q.sensor_id)} · ${q.dba.toFixed(1)} dBA</strong>
          <div class="m-muted-label">${q.latitude.toFixed(4)}, ${q.longitude.toFixed(4)} · ${esc(q.land_use)}</div>
        </div>
        <button class="m-link-btn" data-rm="${i}" style="color:#fca5a5">Remove</button>
      </div>
    `
    )
    .join("");
  el.querySelectorAll("[data-rm]").forEach((btn) => {
    btn.addEventListener("click", () => {
      fieldQueue.splice(Number(btn.dataset.rm), 1);
      renderQueue();
    });
  });
}

async function toggleMic() {
  const btn = document.getElementById("mBtnMic");
  if (micStream) {
    clearInterval(meterTimer);
    micStream.getTracks().forEach((t) => t.stop());
    micStream = null;
    if (audioCtx) {
      await audioCtx.close();
      audioCtx = null;
    }
    btn.textContent = "Start Mic Meter";
    return;
  }
  try {
    micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    const src = audioCtx.createMediaStreamSource(micStream);
    analyser = audioCtx.createAnalyser();
    analyser.fftSize = 1024;
    src.connect(analyser);
    const buf = new Float32Array(analyser.fftSize);
    btn.textContent = "Stop Mic";
    meterTimer = setInterval(() => {
      analyser.getFloatTimeDomainData(buf);
      let sum = 0;
      for (let i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
      const rms = Math.sqrt(sum / buf.length);
      const dbfs = 20 * Math.log10(Math.max(rms, 1e-6));
      currentDba = Number(Math.max(30, Math.min(125, dbfs + 98 + calOffset)).toFixed(1));
      document.getElementById("mLiveDba").textContent = `${currentDba.toFixed(1)} dBA`;
    }, 220);
  } catch (err) {
    document.getElementById("mSubtitle").textContent = `Mic unavailable (${err.message}); use slider.`;
  }
}

async function captureFieldPoint() {
  const fallbackCenter = mMap ? mMap.getCenter() : { lat: 12.2958, lng: 76.6394 };
  const addPoint = (lat, lon) => {
    fieldQueue.unshift({
      sensor_id: `MOB-${String(fieldQueue.length + 1).padStart(3, "0")}`,
      latitude: Number(lat.toFixed(6)),
      longitude: Number(lon.toFixed(6)),
      dba: currentDba,
      period: selPeriod,
      land_use: document.getElementById("mMeterLandUse").value,
      source_type: document.getElementById("mMeterSource").value,
      timestamp: new Date().toISOString(),
    });
    renderQueue();
  };

  if (navigator.geolocation) {
    navigator.geolocation.getCurrentPosition(
      (pos) => addPoint(pos.coords.latitude, pos.coords.longitude),
      () => addPoint(fallbackCenter.lat, fallbackCenter.lng),
      { timeout: 3000 }
    );
  } else {
    addPoint(fallbackCenter.lat, fallbackCenter.lng);
  }
}

async function refreshHistory() {
  try {
    const resp = await fetch("/api/runs?limit=10");
    const data = await resp.json();
    const listEl = document.getElementById("mHistoryList");
    if (!data.runs?.length) {
      listEl.innerHTML = '<div class="m-muted-label">No saved runs yet.</div>';
      return;
    }
    listEl.innerHTML = data.runs
      .map(
        (r) => `
        <button class="m-list-row" data-load-run="${esc(r.run_id)}" style="text-align:left;cursor:pointer;">
          <div>
            <strong>${esc(r.run_id)} · ${r.overall_leq_dba ?? "--"} dBA</strong>
            <div class="m-muted-label">${r.total_exceeding_observations}/${r.total_observations} exceeding · ${esc(r.top_zone_name || "Study Area")}</div>
          </div>
          <span style="color:#38bdf8;font-weight:700">Load</span>
        </button>
      `
      )
      .join("");
    listEl.querySelectorAll("[data-load-run]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const respRun = await fetch(`/api/runs/${encodeURIComponent(btn.dataset.loadRun)}`);
        if (respRun.ok) {
          renderRun(await respRun.json());
          document.querySelector('[data-tab="tab-map"]').click();
        }
      });
    });
  } catch {
    // Ignore history error
  }
}

window.addEventListener("DOMContentLoaded", () => {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
  initNavigation();
  initMobileMap();
  renderQueue();
  void refreshHistory();

  document.getElementById("mBtnGo").addEventListener("click", () => void jumpLocation());
  document.getElementById("mBtnGps").addEventListener("click", () => {
    if (!navigator.geolocation || !mMap) return;
    navigator.geolocation.getCurrentPosition((pos) => {
      mMap.setView([pos.coords.latitude, pos.coords.longitude], 15);
      void analyzeRegionAt(pos.coords.latitude, pos.coords.longitude);
    });
  });

  document.getElementById("mBtnDemo").addEventListener("click", async () => {
    setMapBusy(true);
    try {
      const fd = new FormData();
      fd.append("grid_resolution_m", "30");
      const resp = await fetch("/api/run-demo", { method: "POST", body: fd });
      const data = await resp.json();
      if (resp.ok) renderRun(data);
    } finally {
      setMapBusy(false);
    }
  });

  document.getElementById("mManualDba").addEventListener("input", (ev) => {
    currentDba = Number(ev.target.value);
    document.getElementById("mLiveDba").textContent = `${currentDba.toFixed(1)} dBA`;
  });
  document.getElementById("mCalMinus").addEventListener("click", () => {
    calOffset = Math.max(-15, calOffset - 1);
    document.getElementById("mCalLabel").textContent = `Offset: ${calOffset >= 0 ? "+" : ""}${calOffset} dB`;
  });
  document.getElementById("mCalPlus").addEventListener("click", () => {
    calOffset = Math.min(15, calOffset + 1);
    document.getElementById("mCalLabel").textContent = `Offset: ${calOffset >= 0 ? "+" : ""}${calOffset} dB`;
  });

  document.getElementById("mBtnMic").addEventListener("click", () => void toggleMic());
  document.getElementById("mBtnCapture").addEventListener("click", () => void captureFieldPoint());
  document.getElementById("mBtnClearQueue").addEventListener("click", () => {
    fieldQueue = [];
    renderQueue();
  });
  document.getElementById("mBtnSubmitQueue").addEventListener("click", async () => {
    if (!fieldQueue.length) return;
    setMapBusy(true);
    try {
      const resp = await fetch("/api/analyze-inline", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ points: fieldQueue, grid_resolution_m: 25, on_invalid: "drop" }),
      });
      const data = await resp.json();
      if (resp.ok) {
        renderRun(data);
        document.querySelector('[data-tab="tab-map"]').click();
      }
    } finally {
      setMapBusy(false);
    }
  });
  document.getElementById("mBtnRefreshHistory").addEventListener("click", () => void refreshHistory());
});
