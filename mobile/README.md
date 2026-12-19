# Noise Mapper Studio — Standalone Mobile App (Expo / React Native)

Thin cross-platform Android & iOS client powered by the Python FastAPI + QGIS spatial backend (`src/web_api.py`).

## Features
- **Map Tab (`MapScreen.tsx`):** Tap any location to automatically fetch OpenStreetMap roads & land-use zones (`POST /api/analyze-region`) with selectable radius (`500m`, `1km`, `2km`), time period (`Day`, `Evening`, `Night`), and traffic density (`Low`, `Moderate`, `Heavy`), or run GPS / synthetic demo surveys.
- **SPL Meter Tab (`FieldMeterScreen.tsx`):** Live mobile microphone dBA estimator (`expo-av`) with calibration offset (`-15` to `+15 dB`), GPS geo-tagging (`expo-location`), persistent offline field queue (`AsyncStorage`), and one-tap upload to `POST /api/analyze-inline`.
- **Interventions Tab (`InterventionsScreen.tsx`):** Ranked zone cards (`Critical`, `High`, `Medium`, `Compliant / Low`) with exceedance margins, exposure proxies, and actionable mitigation steps.
- **Exports & History Tab (`ExportsScreen.tsx`):** Configurable backend server URL, saved survey history (`GET /api/runs`), static map preview, and native OS share/save for `.qgz`, `.gpkg`, `.tif`, `.png`, `.json`, and `.md`.

## Setup (Requires Node.js >= 18)
1. Start the Python backend on your PC or cloud host:
   ```powershell
   # From project root (allow LAN connections from a physical phone)
   .\.venv\Scripts\python.exe app.py --host 0.0.0.0 --port 8000 --no-browser
   ```
2. Install mobile dependencies and launch Expo:
   ```bash
   cd mobile
   npm install
   npx expo start
   ```
3. Scan the QR code with **Expo Go** on Android/iOS (or press `a` for Android emulator).
4. In the **Exports & History** tab, enter your PC's LAN URL (e.g., `http://192.168.1.25:8000`) or deployed HTTPS URL and tap **Save & Test**.

> **Note:** Smartphone microphones vary across devices; calibrate the `dB` offset against a Class-1/2 sound level meter before using field captures for regulatory reporting.
