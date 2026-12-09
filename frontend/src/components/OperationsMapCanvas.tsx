import React from "react";
import { CircleMarker, MapContainer, Polyline, Popup, TileLayer } from "react-leaflet";
import {
  DeliveryMissionRecord,
  ReliefCentreRecord,
  RoadNetworkData,
  SupplierRecord,
  VehicleRecord,
} from "@/api/client";

const TILE_URL =
  (import.meta.env.VITE_OSM_TILE_URL as string | undefined) || "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const TILE_ATTR =
  (import.meta.env.VITE_OSM_ATTRIBUTION as string | undefined) || "&copy; OpenStreetMap contributors";

function edgeStroke(edge: RoadNetworkData["edges"][number]): string {
  if (edge.is_closed) return "#B75449"; // terracotta closure
  if (edge.road_type === "waterway") return "#527B94"; // info waterway
  if (edge.hazard_level === "high" || edge.hazard_level === "critical") return "#B9864D"; // muted amber
  if (edge.hazard_level === "moderate" || edge.condition_status === "unknown_unverified") return "#B9864D";
  if (edge.hazard_level === "low") return "#8B9291";
  return "#657177";
}

export interface MapLayerVisibility {
  roads: boolean;
  routes: boolean;
  suppliers: boolean;
  centres: boolean;
  vehicles: boolean;
}

export interface SelectedMapEntity {
  kind: string;
  title: string;
  subtitle: string;
  details: Record<string, string | number>;
}

interface OperationsMapCanvasProps {
  edges: RoadNetworkData["edges"];
  centres: ReliefCentreRecord[];
  suppliers: SupplierRecord[];
  missions: DeliveryMissionRecord[];
  vehicles: VehicleRecord[];
  previewCoords?: [number, number][];
  heightClass?: string;
  layers?: MapLayerVisibility;
  onSelectEntity?: (entity: SelectedMapEntity) => void;
}

export const OperationsMapCanvas: React.FC<OperationsMapCanvasProps> = ({
  edges,
  centres,
  suppliers,
  missions,
  vehicles,
  previewCoords,
  heightClass = "h-[480px]",
  layers = { roads: true, routes: true, suppliers: true, centres: true, vehicles: true },
  onSelectEntity,
}) => {
  const activeMissions = missions.filter((m) => !["cancelled", "failed", "delivered"].includes(m.mission_status));
  const closedCorridorCount = new Set(edges.filter((e) => e.is_closed).map((e) => e.code)).size;

  return (
    <div
      role="region"
      aria-label={`Operational geospatial map showing ${centres.length} relief centres, ${suppliers.length} suppliers, ${activeMissions.length} active missions, and ${closedCorridorCount} closed road segments`}
      className={`${heightClass} w-full rounded-[var(--rg-radius-md)] overflow-hidden border border-[var(--rg-border-default)]`}
    >
      <p className="sr-only">
        Interactive emergency logistics map displaying {centres.length} relief centres, {suppliers.length} suppliers,{" "}
        {activeMissions.length} active simulated delivery missions, and {closedCorridorCount} closed road segments. Use
        tabular views on Supply Network, Allocation, and Fleet pages for keyboard-accessible full details.
      </p>
      <MapContainer center={[26.72, 92.95]} zoom={7} scrollWheelZoom={true}>
        <TileLayer attribution={TILE_ATTR} url={TILE_URL} />

        {/* Road & Waterway Network */}
        {layers.roads &&
          edges.map((edge) => (
            <Polyline
              key={edge.id}
              positions={[edge.from_coords, edge.to_coords]}
              eventHandlers={
                onSelectEntity
                  ? {
                      click: () =>
                        onSelectEntity({
                          kind: edge.is_closed ? "Closed Corridor" : "Road / Waterway Edge",
                          title: edge.name,
                          subtitle: edge.code,
                          details: {
                            Distance: `${edge.distance_km} km`,
                            TravelTime: `${edge.base_travel_time_min} min`,
                            Condition: edge.condition_status,
                            Hazard: `${edge.hazard_level} (${edge.weather_caution_factor}x)`,
                            Status: edge.is_closed ? edge.closure_reason || "Confirmed Closed" : "Open",
                          },
                        }),
                    }
                  : undefined
              }
              pathOptions={{
                color: edgeStroke(edge),
                weight: edge.is_closed ? 4 : 2.5,
                dashArray: edge.is_closed ? "8 6" : edge.road_type === "waterway" ? "4 6" : undefined,
                opacity: edge.is_closed ? 0.95 : 0.72,
              }}
            >
              <Popup>
                <div className="text-xs space-y-1">
                  <div className="font-semibold">{edge.name}</div>
                  <div className="font-mono">{edge.code}</div>
                  <div>
                    {edge.distance_km} km · {edge.base_travel_time_min} min · {edge.road_type}
                  </div>
                  <div>Condition: {edge.condition_status}</div>
                  <div>
                    Hazard: {edge.hazard_level} (weather factor {edge.weather_caution_factor}x)
                  </div>
                  {edge.is_closed && <div className="font-semibold text-[#B75449]">CLOSED: {edge.closure_reason}</div>}
                </div>
              </Popup>
            </Polyline>
          ))}

        {/* Active Mission Routes in Mineral Slate */}
        {layers.routes &&
          activeMissions.map((m) =>
            m.route_coordinates.length > 1 ? (
              <Polyline
                key={`route-${m.id}`}
                positions={m.route_coordinates}
                eventHandlers={
                  onSelectEntity
                    ? {
                        click: () =>
                          onSelectEntity({
                            kind: "Delivery Mission Route",
                            title: m.mission_code,
                            subtitle: `${m.origin_supplier_code} → ${m.destination_centre_code}`,
                            details: {
                              Status: `${m.mission_status} (${m.progress_pct}%)`,
                              Vehicle: m.vehicle_registration ?? "Unassigned",
                              Distance: `${m.estimated_distance_km} km`,
                              RiskScore: `${m.route_risk_score}/100`,
                            },
                          }),
                      }
                    : undefined
                }
                pathOptions={{
                  color: m.mission_status === "rerouted" ? "#B9864D" : "#344F5B",
                  weight: 4.5,
                  opacity: 0.85,
                  className: "rg-route-transition",
                }}
              >
                <Popup>
                  <div className="text-xs space-y-1">
                    <div className="font-semibold">{m.mission_code}</div>
                    <div>
                      {m.origin_supplier_code} → {m.destination_centre_code}
                    </div>
                    <div>
                      Status: {m.mission_status} ({m.progress_pct}%)
                    </div>
                    <div>Vehicle: {m.vehicle_registration ?? "Unassigned (Planned)"}</div>
                  </div>
                </Popup>
              </Polyline>
            ) : null
          )}

        {/* Queried Route Preview */}
        {previewCoords && previewCoords.length > 1 ? (
          <Polyline
            positions={previewCoords}
            pathOptions={{ color: "#4D766B", weight: 5.5, dashArray: "10 4", className: "rg-route-transition" }}
          />
        ) : null}

        {/* Suppliers */}
        {layers.suppliers &&
          suppliers.map((sup) => (
            <CircleMarker
              key={`sup-${sup.id}`}
              center={[sup.latitude, sup.longitude]}
              radius={8}
              eventHandlers={
                onSelectEntity
                  ? {
                      click: () =>
                        onSelectEntity({
                          kind: "Supplier Hub",
                          title: sup.name,
                          subtitle: sup.code,
                          details: {
                            Location: sup.location_name,
                            Type: sup.organisation_type,
                            Status: sup.availability_status,
                            InventorySKUs: sup.inventory_items.length,
                          },
                        }),
                    }
                  : undefined
              }
              pathOptions={{ color: "#FCFBF7", fillColor: "#527B94", fillOpacity: 0.95, weight: 2 }}
            >
              <Popup>
                <div className="text-xs space-y-1">
                  <div className="font-semibold">{sup.name}</div>
                  <div className="font-mono">Supplier: {sup.code}</div>
                  <div>Status: {sup.availability_status}</div>
                </div>
              </Popup>
            </CircleMarker>
          ))}

        {/* Relief Centres */}
        {layers.centres &&
          centres.map((rc) => (
            <CircleMarker
              key={`rc-${rc.id}`}
              center={[rc.latitude, rc.longitude]}
              radius={8}
              eventHandlers={
                onSelectEntity
                  ? {
                      click: () =>
                        onSelectEntity({
                          kind: "Relief Centre",
                          title: rc.name,
                          subtitle: rc.code,
                          details: {
                            Population: rc.population_affected.toLocaleString(),
                            Vulnerability: rc.vulnerability_index,
                            Access: rc.accessibility_level,
                            Status: rc.status,
                          },
                        }),
                    }
                  : undefined
              }
              pathOptions={{ color: "#FCFBF7", fillColor: "#B75449", fillOpacity: 0.92, weight: 2 }}
            >
              <Popup>
                <div className="text-xs space-y-1">
                  <div className="font-semibold">{rc.name}</div>
                  <div className="font-mono">{rc.code}</div>
                  <div>Population: {rc.population_affected.toLocaleString()}</div>
                  <div>Vulnerability: {rc.vulnerability_index}</div>
                  <div>Access: {rc.accessibility_level}</div>
                </div>
              </Popup>
            </CircleMarker>
          ))}

        {/* Simulated Vehicles */}
        {layers.vehicles &&
          vehicles.map((v) => (
            <CircleMarker
              key={`veh-${v.id}`}
              center={[v.current_lat, v.current_lon]}
              radius={5.5}
              eventHandlers={
                onSelectEntity
                  ? {
                      click: () =>
                        onSelectEntity({
                          kind: "Simulated Fleet Unit",
                          title: v.name,
                          subtitle: v.registration_code,
                          details: {
                            Type: v.vehicle_type,
                            Status: v.status,
                            Capacity: `${v.capacity_kg} kg`,
                            MissionID: v.current_mission_id ?? "Idle",
                          },
                        }),
                    }
                  : undefined
              }
              pathOptions={{
                color: "#FCFBF7",
                fillColor: v.status === "fault" ? "#B75449" : "#4D766B",
                fillOpacity: 1,
                weight: 2,
              }}
            >
              <Popup>
                <div className="text-xs space-y-1">
                  <div className="font-semibold">{v.name} (Simulated)</div>
                  <div className="font-mono">
                    {v.registration_code} · {v.status}
                  </div>
                  <div>Capacity: {v.capacity_kg} kg</div>
                </div>
              </Popup>
            </CircleMarker>
          ))}
      </MapContainer>
    </div>
  );
};
