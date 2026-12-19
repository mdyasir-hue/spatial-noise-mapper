import React, { useEffect, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  Image,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from "react-native";
import * as FileSystem from "expo-file-system";
import * as Sharing from "expo-sharing";

import type { NoiseApiClient } from "../api/client";
import type { RunHistoryItem, RunResponse } from "../types/noise";

interface ExportsScreenProps {
  apiClient: NoiseApiClient;
  serverUrl: string;
  onServerUrlChange: (nextUrl: string) => void;
  currentRun: RunResponse | null;
  onSelectRun: (run: RunResponse) => void;
}

export const ExportsScreen: React.FC<ExportsScreenProps> = ({
  apiClient,
  serverUrl,
  onServerUrlChange,
  currentRun,
  onSelectRun,
}) => {
  const [urlDraft, setUrlDraft] = useState(serverUrl);
  const [statusMsg, setStatusMsg] = useState<string>("Not tested yet");
  const [history, setHistory] = useState<RunHistoryItem[]>([]);
  const [busyFile, setBusyFile] = useState<string | null>(null);

  async function refreshHistory(): Promise<void> {
    try {
      const runs = await apiClient.listRuns(15);
      setHistory(runs);
    } catch {
      // Ignore if server offline
    }
  }

  useEffect(() => {
    void refreshHistory();
  }, [currentRun?.run_id]);

  async function testAndSaveUrl(): Promise<void> {
    const cleaned = urlDraft.trim().replace(/\/+$/, "");
    onServerUrlChange(cleaned);
    try {
      const health = await apiClient.checkHealth();
      setStatusMsg(
        health.pyqgis_available ? "Connected (PyQGIS Ready)" : "Connected (Python GIS Ready)"
      );
      await refreshHistory();
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : "Connection failed");
    }
  }

  async function downloadAndShare(filename: string, relUrl: string): Promise<void> {
    setBusyFile(filename);
    try {
      const fullUrl = apiClient.buildArtifactUrl(relUrl);
      const localPath = `${FileSystem.cacheDirectory}${filename}`;
      const res = await FileSystem.downloadAsync(fullUrl, localPath);
      if (await Sharing.isAvailableAsync()) {
        await Sharing.shareAsync(res.uri);
      } else {
        Alert.alert("Downloaded", `Saved to ${res.uri}`);
      }
    } catch (err) {
      Alert.alert("Export Failed", err instanceof Error ? err.message : "Download failed.");
    } finally {
      setBusyFile(null);
    }
  }

  async function loadHistoricalRun(runId: string): Promise<void> {
    try {
      const snap = await apiClient.getRunSnapshot(runId);
      onSelectRun(snap);
      Alert.alert("Run Loaded", `Loaded ${runId} onto Map & Actions tabs.`);
    } catch (err) {
      Alert.alert("Load Failed", err instanceof Error ? err.message : "Could not load run.");
    }
  }

  const pngRel = currentRun?.artifacts["noise_map.png"];

  return (
    <ScrollView style={styles.container} contentContainerStyle={styles.content}>
      <View style={styles.card}>
        <Text style={styles.cardTitle}>Backend API Server</Text>
        <TextInput
          style={styles.input}
          value={urlDraft}
          onChangeText={setUrlDraft}
          autoCapitalize="none"
          autoCorrect={false}
          placeholder="http://192.168.1.25:8000"
          placeholderTextColor="#64748b"
        />
        <View style={styles.rowBetween}>
          <Text style={styles.statusText}>{statusMsg}</Text>
          <TouchableOpacity style={styles.btn} onPress={() => void testAndSaveUrl()}>
            <Text style={styles.btnText}>Save &amp; Test</Text>
          </TouchableOpacity>
        </View>
      </View>

      {currentRun && (
        <View style={styles.card}>
          <Text style={styles.cardTitle}>QGIS &amp; Report Downloads ({currentRun.run_id})</Text>
          {pngRel && (
            <Image
              source={{ uri: apiClient.buildArtifactUrl(pngRel) }}
              style={styles.previewImg}
              resizeMode="contain"
            />
          )}
          <View style={styles.exportList}>
            {Object.entries(currentRun.artifacts).map(([fname, rel]) => (
              <TouchableOpacity
                key={fname}
                style={styles.exportRow}
                disabled={busyFile === fname}
                onPress={() => void downloadAndShare(fname, rel)}
              >
                <Text style={styles.exportName}>{fname}</Text>
                {busyFile === fname ? (
                  <ActivityIndicator size="small" color="#38bdf8" />
                ) : (
                  <Text style={styles.exportAction}>Share / Save</Text>
                )}
              </TouchableOpacity>
            ))}
          </View>
        </View>
      )}

      <View style={styles.card}>
        <View style={styles.rowBetween}>
          <Text style={styles.cardTitle}>Saved Survey History</Text>
          <TouchableOpacity onPress={() => void refreshHistory()}>
            <Text style={styles.exportAction}>Refresh</Text>
          </TouchableOpacity>
        </View>
        {history.length === 0 ? (
          <Text style={styles.statusText}>No saved server runs yet.</Text>
        ) : (
          history.map((item) => (
            <TouchableOpacity
              key={item.run_id}
              style={styles.historyRow}
              onPress={() => void loadHistoricalRun(item.run_id)}
            >
              <Text style={styles.exportName}>
                {item.run_id} · {item.overall_leq_dba ?? "--"} dBA
              </Text>
              <Text style={styles.statusText}>
                {item.total_exceeding_observations}/{item.total_observations} exceeding ·{" "}
                {item.top_zone_name || "Study Area"}
              </Text>
            </TouchableOpacity>
          ))
        )}
      </View>
    </ScrollView>
  );
};

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#0f172a" },
  content: { padding: 12, gap: 12 },
  card: {
    backgroundColor: "#111c33",
    borderRadius: 12,
    borderWidth: 1,
    borderColor: "#253659",
    padding: 14,
    gap: 10,
  },
  cardTitle: { color: "#f8fafc", fontSize: 14, fontWeight: "700" },
  input: {
    backgroundColor: "#182644",
    borderWidth: 1,
    borderColor: "#253659",
    borderRadius: 8,
    color: "#f8fafc",
    paddingHorizontal: 10,
    paddingVertical: 8,
    fontSize: 13,
  },
  rowBetween: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", gap: 8 },
  statusText: { color: "#94a3b8", fontSize: 12, flex: 1 },
  btn: {
    backgroundColor: "#0284c7",
    borderRadius: 8,
    paddingHorizontal: 14,
    paddingVertical: 8,
  },
  btnText: { color: "#ffffff", fontWeight: "700", fontSize: 12 },
  previewImg: { width: "100%", height: 190, borderRadius: 8, backgroundColor: "#0f172a" },
  exportList: { gap: 6 },
  exportRow: {
    backgroundColor: "#182644",
    borderRadius: 8,
    padding: 10,
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
  },
  exportName: { color: "#e2e8f0", fontSize: 13, fontWeight: "600" },
  exportAction: { color: "#38bdf8", fontSize: 12, fontWeight: "700" },
  historyRow: {
    backgroundColor: "#182644",
    borderRadius: 8,
    padding: 10,
    gap: 3,
  },
});
