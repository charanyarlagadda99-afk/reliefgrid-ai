import React, { Suspense, lazy } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AppLayout } from "@/components/Layout";
import { StatePanel } from "@/components/ui/primitives";
import { OperationalProvider } from "@/context/OperationalContext";

const CommandCentrePage = lazy(() =>
  import("@/pages/CommandCentrePage").then((m) => ({ default: m.CommandCentrePage }))
);
const LiveMapPage = lazy(() => import("@/pages/LiveMapPage").then((m) => ({ default: m.LiveMapPage })));
const IncidentsNeedsPage = lazy(() =>
  import("@/pages/IncidentsNeedsPage").then((m) => ({ default: m.IncidentsNeedsPage }))
);
const SuppliersInventoryPage = lazy(() =>
  import("@/pages/SuppliersInventoryPage").then((m) => ({ default: m.SuppliersInventoryPage }))
);
const AllocationOptimisationPage = lazy(() =>
  import("@/pages/AllocationOptimisationPage").then((m) => ({ default: m.AllocationOptimisationPage }))
);
const FleetMissionsPage = lazy(() =>
  import("@/pages/FleetMissionsPage").then((m) => ({ default: m.FleetMissionsPage }))
);
const AgentTracePage = lazy(() => import("@/pages/AgentTracePage").then((m) => ({ default: m.AgentTracePage })));
const SimulationLabPage = lazy(() =>
  import("@/pages/SimulationLabPage").then((m) => ({ default: m.SimulationLabPage }))
);
const AnalyticsReportsPage = lazy(() =>
  import("@/pages/AnalyticsReportsPage").then((m) => ({ default: m.AnalyticsReportsPage }))
);

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 4000,
      retry: 1,
    },
  },
});

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <OperationalProvider>
        <BrowserRouter>
          <AppLayout>
            <Suspense fallback={<StatePanel loading={true}>Loading workspace…</StatePanel>}>
              <Routes>
                <Route path="/" element={<CommandCentrePage />} />
                <Route path="/map" element={<LiveMapPage />} />
                <Route path="/incidents" element={<IncidentsNeedsPage />} />
                <Route path="/suppliers" element={<SuppliersInventoryPage />} />
                <Route path="/allocations" element={<AllocationOptimisationPage />} />
                <Route path="/fleet" element={<FleetMissionsPage />} />
                <Route path="/agents" element={<AgentTracePage />} />
                <Route path="/simulation" element={<SimulationLabPage />} />
                <Route path="/analytics" element={<AnalyticsReportsPage />} />
                <Route path="*" element={<Navigate to="/" replace />} />
              </Routes>
            </Suspense>
          </AppLayout>
        </BrowserRouter>
      </OperationalProvider>
    </QueryClientProvider>
  );
}

export default App;
