import React, { useMemo, useState } from "react";
import { NavigationContainer } from "@react-navigation/native";
import { createBottomTabNavigator } from "@react-navigation/bottom-tabs";
import { StatusBar } from "expo-status-bar";
import { Platform, Text } from "react-native";

import { NoiseApiClient } from "./src/api/client";
import { ExportsScreen } from "./src/screens/ExportsScreen";
import { FieldMeterScreen } from "./src/screens/FieldMeterScreen";
import { InterventionsScreen } from "./src/screens/InterventionsScreen";
import { MapScreen } from "./src/screens/MapScreen";
import type { RunResponse } from "./src/types/noise";

const Tab = createBottomTabNavigator();

// Android Emulator maps host localhost to 10.0.2.2; physical phones use your LAN/HTTPS URL.
const DEFAULT_SERVER_URL =
  Platform.OS === "android" ? "http://10.0.2.2:8000" : "http://127.0.0.1:8000";

export default function App() {
  const [serverUrl, setServerUrl] = useState<string>(DEFAULT_SERVER_URL);
  const [currentRun, setCurrentRun] = useState<RunResponse | null>(null);

  const apiClient = useMemo(() => new NoiseApiClient(serverUrl), [serverUrl]);

  return (
    <NavigationContainer>
      <StatusBar style="light" />
      <Tab.Navigator
        screenOptions={{
          headerStyle: { backgroundColor: "#111c33" },
          headerTintColor: "#f8fafc",
          tabBarStyle: {
            backgroundColor: "#111c33",
            borderTopColor: "#253659",
          },
          tabBarActiveTintColor: "#38bdf8",
          tabBarInactiveTintColor: "#94a3b8",
        }}
      >
        <Tab.Screen
          name="Map"
          options={{
            title: "Noise Map",
            tabBarIcon: ({ color }) => <Text style={{ color, fontSize: 16 }}>🗺</Text>,
          }}
        >
          {() => (
            <MapScreen
              apiClient={apiClient}
              currentRun={currentRun}
              onRunComplete={setCurrentRun}
            />
          )}
        </Tab.Screen>

        <Tab.Screen
          name="Meter"
          options={{
            title: "SPL Meter",
            tabBarIcon: ({ color }) => <Text style={{ color, fontSize: 16 }}>🎙</Text>,
          }}
        >
          {() => (
            <FieldMeterScreen
              apiClient={apiClient}
              onRunComplete={setCurrentRun}
            />
          )}
        </Tab.Screen>

        <Tab.Screen
          name="Actions"
          options={{
            title: "Interventions",
            tabBarIcon: ({ color }) => <Text style={{ color, fontSize: 16 }}>📋</Text>,
          }}
        >
          {() => <InterventionsScreen currentRun={currentRun} />}
        </Tab.Screen>

        <Tab.Screen
          name="Exports"
          options={{
            title: "Exports & History",
            tabBarIcon: ({ color }) => <Text style={{ color, fontSize: 16 }}>📦</Text>,
          }}
        >
          {() => (
            <ExportsScreen
              apiClient={apiClient}
              serverUrl={serverUrl}
              onServerUrlChange={(next) => {
                setServerUrl(next);
                apiClient.setBaseUrl(next);
              }}
              currentRun={currentRun}
              onSelectRun={setCurrentRun}
            />
          )}
        </Tab.Screen>
      </Tab.Navigator>
    </NavigationContainer>
  );
}
