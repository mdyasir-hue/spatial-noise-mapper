import React, { useEffect, useRef, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  FlatList,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from "react-native";
import { Audio } from "expo-av";
import * as Location from "expo-location";
import AsyncStorage from "@react-native-async-storage/async-storage";

import type { NoiseApiClient } from "../api/client";
import type {
  CapturedReading,
  LandUseCategory,
  RunResponse,
  TimePeriod,
} from "../types/noise";
import {
  computeLeq,
  dbfsToEstimatedDba,
  inferCurrentPeriod,
} from "../utils/acoustics";

interface FieldMeterScreenProps {
  apiClient: NoiseApiClient;
  onRunComplete: (result: RunResponse) => void;
}

const STORAGE_KEY = "noise_mapper_field_queue_v1";
const LAND_USES: LandUseCategory[] = [
  "Quiet/Sensitive",
  "Residential",
  "Commercial",
  "Industrial",
];
const SOURCES = [
  "Arterial Road Traffic",
  "Heavy Freight / Bus",
  "Construction Activity",
  "HVAC / Mechanical",
  "Nightlife / Delivery",
];

export const FieldMeterScreen: React.FC<FieldMeterScreenProps> = ({
  apiClient,
  onRunComplete,
}) => {
  const recordingRef = useRef<Audio.Recording | null>(null);
  const [isMetering, setIsMetering] = useState(false);
  const [liveDba, setLiveDba] = useState<number>(58.0);
  const [peakDba, setPeakDba] = useState<number>(58.0);
  const [calibrationOffset, setCalibrationOffset] = useState<number>(0);
  const [landUse, setLandUse] = useState<LandUseCategory>("Residential");
  const [sourceType, setSourceType] = useState<string>(SOURCES[0]);
  const [period, setPeriod] = useState<TimePeriod>(inferCurrentPeriod());
  const [queue, setQueue] = useState<CapturedReading[]>([]);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    void AsyncStorage.getItem(STORAGE_KEY).then((raw) => {
      if (raw) {
        try {
          setQueue(JSON.parse(raw) as CapturedReading[]);
        } catch {
          // Ignore malformed storage
        }
      }
    });
    return () => {
      void stopMeter();
    };
  }, []);

  async function persistQueue(next: CapturedReading[]): Promise<void> {
    setQueue(next);
    await AsyncStorage.setItem(STORAGE_KEY, JSON.stringify(next));
  }

  async function startMeter(): Promise<void> {
    const perm = await Audio.requestPermissionsAsync();
    if (!perm.granted) {
      Alert.alert("Microphone Permission", "Grant audio permission to sample live sound levels.");
      return;
    }

    await Audio.setAudioModeAsync({
      allowsRecordingIOS: true,
      playsInSilentModeIOS: true,
    });

    const recording = new Audio.Recording();
    await recording.prepareToRecordAsync({
      ...Audio.RecordingOptionsPresets.LOW_QUALITY,
      isMeteringEnabled: true,
    });

    recording.setProgressUpdateInterval(250);
    recording.setOnRecordingStatusUpdate((status) => {
      if (status.isRecording && typeof status.metering === "number") {
        const est = dbfsToEstimatedDba(status.metering, calibrationOffset);
        setLiveDba(est);
        setPeakDba((prev) => Math.max(prev, est));
      }
    });

    await recording.startAsync();
    recordingRef.current = recording;
    setPeakDba(liveDba);
    setIsMetering(true);
  }

  async function stopMeter(): Promise<void> {
    if (!recordingRef.current) return;
    try {
      await recordingRef.current.stopAndUnloadAsync();
    } catch {
      // Already unloaded
    }
    recordingRef.current = null;
    setIsMetering(false);
  }

  async function captureGpsSample(): Promise<void> {
    const { status } = await Location.requestForegroundPermissionsAsync();
    if (status !== "granted") {
      Alert.alert("GPS Required", "Grant location permission to geo-tag this dBA reading.");
      return;
    }

    const pos = await Location.getCurrentPositionAsync({
      accuracy: Location.Accuracy.High,
    });
    const nextItem: CapturedReading = {
      sensor_id: `MOB-${String(queue.length + 1).padStart(3, "0")}`,
      latitude: Number(pos.coords.latitude.toFixed(6)),
      longitude: Number(pos.coords.longitude.toFixed(6)),
      dba: liveDba,
      period,
      land_use: landUse,
      source_type: sourceType,
      timestamp: new Date().toISOString(),
    };
    await persistQueue([nextItem, ...queue]);
  }

  async function submitSurvey(): Promise<void> {
    if (queue.length === 0) {
      Alert.alert("No Readings", "Capture at least one GPS-tagged dBA reading first.");
      return;
    }
    setSubmitting(true);
    try {
      const result = await apiClient.analyzeCapturedReadings(queue);
      onRunComplete(result);
      Alert.alert("Survey Analyzed", "Check Map and Actions tabs for contours & interventions.");
    } catch (err) {
      Alert.alert(
        "Upload Failed",
        err instanceof Error ? err.message : "Could not reach backend server."
      );
    } finally {
      setSubmitting(false);
    }
  }

  const queueLeq = computeLeq(queue.map((q) => q.dba));

  return (
    <View style={styles.container}>
      <View style={styles.meterCard}>
        <Text style={styles.meterTitle}>Live Mobile SPL Meter (Calibrated Estimate)</Text>
        <Text style={styles.dbaReadout}>{liveDba.toFixed(1)} dBA</Text>
        <Text style={styles.meterMeta}>
          Peak: {peakDba.toFixed(1)} dBA · Calibration Offset: {calibrationOffset >= 0 ? "+" : ""}
          {calibrationOffset} dB
        </Text>

        <View style={styles.rowGap}>
          <TouchableOpacity
            style={styles.smallBtn}
            onPress={() => setCalibrationOffset((v) => Math.max(-15, v - 1))}
          >
            <Text style={styles.smallBtnText}>-1 dB</Text>
          </TouchableOpacity>
          <TouchableOpacity
            style={[styles.primaryBtn, isMetering && styles.stopBtn]}
            onPress={() => void (isMetering ? stopMeter() : startMeter())}
          >
            <Text style={styles.btnText}>{isMetering ? "Stop Mic" : "Start Mic"}</Text>
          </TouchableOpacity>
          <TouchableOpacity
            style={styles.smallBtn}
            onPress={() => setCalibrationOffset((v) => Math.min(15, v + 1))}
          >
            <Text style={styles.smallBtnText}>+1 dB</Text>
          </TouchableOpacity>
        </View>

        <View style={styles.pillRow}>
          {LAND_USES.map((lu) => (
            <TouchableOpacity
              key={lu}
              style={[styles.pill, landUse === lu && styles.pillActive]}
              onPress={() => setLandUse(lu)}
            >
              <Text style={styles.pillText}>{lu}</Text>
            </TouchableOpacity>
          ))}
        </View>

        <View style={styles.pillRow}>
          {(["Day", "Evening", "Night"] as TimePeriod[]).map((p) => (
            <TouchableOpacity
              key={p}
              style={[styles.pill, period === p && styles.pillActive]}
              onPress={() => setPeriod(p)}
            >
              <Text style={styles.pillText}>{p}</Text>
            </TouchableOpacity>
          ))}
        </View>

        <View style={styles.pillRow}>
          {SOURCES.map((src) => (
            <TouchableOpacity
              key={src}
              style={[styles.pill, sourceType === src && styles.pillActive]}
              onPress={() => setSourceType(src)}
            >
              <Text style={styles.pillText}>{src}</Text>
            </TouchableOpacity>
          ))}
        </View>

        <TouchableOpacity style={styles.captureBtn} onPress={() => void captureGpsSample()}>
          <Text style={styles.captureText}>Capture GPS Reading ({liveDba.toFixed(1)} dBA)</Text>
        </TouchableOpacity>
      </View>

      <View style={styles.queueHeader}>
        <Text style={styles.queueTitle}>
          Offline Field Queue ({queue.length}) · Queue L_eq: {queueLeq.toFixed(1)} dBA
        </Text>
        <TouchableOpacity onPress={() => void persistQueue([])}>
          <Text style={styles.clearText}>Clear</Text>
        </TouchableOpacity>
      </View>

      <FlatList
        data={queue}
        keyExtractor={(item, idx) => `${item.sensor_id}-${idx}`}
        contentContainerStyle={styles.listContent}
        ListEmptyComponent={
          <Text style={styles.emptyText}>
            No readings captured yet. Start the mic (or adjust calibration) and tap Capture GPS Reading.
          </Text>
        }
        renderItem={({ item, index }) => (
          <View style={styles.queueItem}>
            <View style={{ flex: 1 }}>
              <Text style={styles.itemTitle}>
                {item.sensor_id} · {item.dba.toFixed(1)} dBA ({item.period})
              </Text>
              <Text style={styles.itemSub}>
                {item.latitude.toFixed(4)}, {item.longitude.toFixed(4)} · {item.land_use} ·{" "}
                {item.source_type}
              </Text>
            </View>
            <TouchableOpacity
              onPress={() => {
                const next = [...queue];
                next.splice(index, 1);
                void persistQueue(next);
              }}
            >
              <Text style={styles.removeBtn}>×</Text>
            </TouchableOpacity>
          </View>
        )}
      />

      <TouchableOpacity
        style={[styles.analyzeBtn, submitting && { opacity: 0.65 }]}
        disabled={submitting}
        onPress={() => void submitSurvey()}
      >
        {submitting ? (
          <ActivityIndicator color="#08101f" />
        ) : (
          <Text style={styles.analyzeText}>Analyze Field Survey &amp; Build QGIS Map</Text>
        )}
      </TouchableOpacity>
    </View>
  );
};

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#0f172a", padding: 12 },
  meterCard: {
    backgroundColor: "#111c33",
    borderRadius: 12,
    padding: 14,
    borderWidth: 1,
    borderColor: "#253659",
    gap: 8,
  },
  meterTitle: { color: "#94a3b8", fontSize: 12, fontWeight: "600", textAlign: "center" },
  dbaReadout: { color: "#38bdf8", fontSize: 38, fontWeight: "800", textAlign: "center" },
  meterMeta: { color: "#cbd5e1", fontSize: 12, textAlign: "center" },
  rowGap: { flexDirection: "row", justifyContent: "center", gap: 10, marginVertical: 4 },
  smallBtn: {
    backgroundColor: "#182644",
    borderColor: "#253659",
    borderWidth: 1,
    borderRadius: 8,
    paddingHorizontal: 12,
    paddingVertical: 9,
  },
  smallBtnText: { color: "#e2e8f0", fontWeight: "700", fontSize: 12 },
  primaryBtn: {
    backgroundColor: "#0284c7",
    borderRadius: 8,
    paddingHorizontal: 22,
    paddingVertical: 9,
  },
  stopBtn: { backgroundColor: "#dc2626" },
  btnText: { color: "#ffffff", fontWeight: "700", fontSize: 13 },
  pillRow: { flexDirection: "row", flexWrap: "wrap", gap: 5 },
  pill: {
    backgroundColor: "#182644",
    borderColor: "#253659",
    borderWidth: 1,
    borderRadius: 999,
    paddingHorizontal: 9,
    paddingVertical: 4,
  },
  pillActive: { backgroundColor: "#0284c7", borderColor: "#38bdf8" },
  pillText: { color: "#e2e8f0", fontSize: 11 },
  captureBtn: {
    backgroundColor: "#10b981",
    borderRadius: 8,
    paddingVertical: 11,
    alignItems: "center",
    marginTop: 4,
  },
  captureText: { color: "#06221b", fontWeight: "800", fontSize: 13 },
  queueHeader: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginTop: 12,
    marginBottom: 6,
  },
  queueTitle: { color: "#e2e8f0", fontSize: 13, fontWeight: "700" },
  clearText: { color: "#38bdf8", fontSize: 12, fontWeight: "600" },
  listContent: { gap: 6, paddingBottom: 12 },
  emptyText: { color: "#94a3b8", fontSize: 12, textAlign: "center", marginTop: 16 },
  queueItem: {
    backgroundColor: "#111c33",
    borderRadius: 8,
    borderWidth: 1,
    borderColor: "#253659",
    padding: 10,
    flexDirection: "row",
    alignItems: "center",
  },
  itemTitle: { color: "#f8fafc", fontSize: 13, fontWeight: "700" },
  itemSub: { color: "#94a3b8", fontSize: 11, marginTop: 2 },
  removeBtn: { color: "#fca5a5", fontSize: 20, fontWeight: "700", paddingHorizontal: 8 },
  analyzeBtn: {
    backgroundColor: "#38bdf8",
    borderRadius: 10,
    paddingVertical: 13,
    alignItems: "center",
  },
  analyzeText: { color: "#08101f", fontWeight: "800", fontSize: 14 },
});
