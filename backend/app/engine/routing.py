from __future__ import annotations

from dataclasses import dataclass
from itertools import islice
from typing import Any, Literal

import networkx as nx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import RoadEdge, RoadNode

HAZARD_MULTIPLIERS: dict[str, float] = {
    "none": 1.00,
    "low": 1.15,
    "moderate": 1.45,
    "high": 2.10,
    "critical": 3.50,
}

HAZARD_RISK_POINTS: dict[str, float] = {
    "none": 0.0,
    "low": 12.0,
    "moderate": 32.0,
    "high": 65.0,
    "critical": 95.0,
}

TransportMode = Literal["road", "waterway", "any"]
PreloadedGraph = tuple[nx.DiGraph, dict[int, RoadNode], dict[int, RoadEdge]]


@dataclass
class RouteOption:
    reachable: bool
    origin_node_id: int
    destination_node_id: int
    node_ids: list[int]
    edge_ids: list[int]
    edge_codes: list[str]
    coordinates: list[list[float]]
    distance_km: float
    estimated_travel_time_min: float
    weighted_cost: float
    risk_score: float
    risk_summary: str
    selection_reason: str
    hazard_records: list[dict[str, Any]]


def _edge_allowed_for_mode(edge: RoadEdge, mode: TransportMode) -> bool:
    if edge.is_closed:
        return False
    if mode == "road":
        return edge.road_type != "waterway"
    if mode == "waterway":
        return edge.road_type == "waterway"
    return True


def _edge_weight_and_risk(edge: RoadEdge) -> tuple[float, float]:
    h_mult = HAZARD_MULTIPLIERS.get(edge.hazard_level, 1.3)
    unknown_mult = 1.25 if edge.condition_status == "unknown_unverified" else 1.0
    weather_mult = max(1.0, edge.weather_caution_factor)
    effective_time = edge.base_travel_time_min * weather_mult
    weighted_cost = effective_time * h_mult * unknown_mult

    risk_pts = HAZARD_RISK_POINTS.get(edge.hazard_level, 25.0)
    if edge.condition_status == "unknown_unverified":
        risk_pts += 22.0
    if weather_mult > 1.05:
        risk_pts += min(20.0, (weather_mult - 1.0) * 30.0)
    return weighted_cost, min(100.0, risk_pts)


def _graph_from_rows(
    nodes: dict[int, RoadNode],
    edges: dict[int, RoadEdge],
    mode: TransportMode = "road",
) -> PreloadedGraph:
    graph = nx.DiGraph()
    for node_id, node in nodes.items():
        graph.add_node(node_id, code=node.code, name=node.name, lat=node.latitude, lon=node.longitude)

    for edge in edges.values():
        if not _edge_allowed_for_mode(edge, mode):
            continue
        weight, risk = _edge_weight_and_risk(edge)
        graph.add_edge(
            edge.from_node_id,
            edge.to_node_id,
            edge_id=edge.id,
            edge_code=edge.code,
            distance_km=edge.distance_km,
            travel_time_min=edge.base_travel_time_min * max(1.0, edge.weather_caution_factor),
            weight=weight,
            risk=risk,
        )

    return graph, nodes, edges


def build_all_mode_graphs(
    db: Session,
    modes: tuple[TransportMode, ...] = ("road", "waterway", "any"),
) -> dict[TransportMode, PreloadedGraph]:
    """Load road nodes & edges ONCE and build NetworkX graphs for each requested transport mode."""
    nodes = {n.id: n for n in db.scalars(select(RoadNode)).all()}
    edges = {e.id: e for e in db.scalars(select(RoadEdge)).all()}
    return {mode: _graph_from_rows(nodes, edges, mode=mode) for mode in modes}


def build_road_graph(db: Session, mode: TransportMode = "road") -> PreloadedGraph:
    nodes = {n.id: n for n in db.scalars(select(RoadNode)).all()}
    edges = {e.id: e for e in db.scalars(select(RoadEdge)).all()}
    return _graph_from_rows(nodes, edges, mode=mode)


def _summarize_path(
    path_nodes: list[int],
    graph: nx.DiGraph,
    nodes: dict[int, RoadNode],
    edges: dict[int, RoadEdge],
) -> RouteOption:
    edge_ids: list[int] = []
    edge_codes: list[str] = []
    coords: list[list[float]] = []
    dist_km = 0.0
    time_min = 0.0
    weighted_cost = 0.0
    max_risk = 0.0
    hazards: list[dict[str, Any]] = []
    has_unknown = False
    has_weather_caution = False

    for nid in path_nodes:
        n = nodes[nid]
        coords.append([n.latitude, n.longitude])

    for u, v in zip(path_nodes[:-1], path_nodes[1:], strict=True):
        edata = graph[u][v]
        edge = edges[edata["edge_id"]]
        edge_ids.append(edge.id)
        edge_codes.append(edge.code)
        dist_km += edge.distance_km
        time_min += edata["travel_time_min"]
        weighted_cost += edata["weight"]
        max_risk = max(max_risk, edata["risk"])

        if edge.condition_status == "unknown_unverified":
            has_unknown = True
        if edge.weather_caution_factor > 1.05:
            has_weather_caution = True
        if edge.hazard_level != "none" or edge.condition_status == "unknown_unverified":
            hazards.append(
                {
                    "edge_code": edge.code,
                    "edge_name": edge.name,
                    "hazard_level": edge.hazard_level,
                    "hazard_type": edge.hazard_type,
                    "condition_status": edge.condition_status,
                    "weather_caution_factor": edge.weather_caution_factor,
                }
            )

    if not hazards:
        risk_summary = "No known hazard in the available data (verified clear in current graph)."
    else:
        parts = [f"{len(hazards)} segment(s) with reported/unknown conditions"]
        if has_weather_caution:
            parts.append("weather-derived caution active (distinct from confirmed road closure)")
        if has_unknown:
            parts.append("includes unverified road segment — not guaranteed safe")
        risk_summary = "; ".join(parts) + "."

    node_codes = " -> ".join(nodes[nid].code for nid in path_nodes)
    selection_reason = (
        f"Selected minimum hazard-weighted path ({node_codes}): "
        f"{dist_km:.1f} km, est. {time_min:.0f} min, risk {max_risk:.0f}/100."
    )

    return RouteOption(
        reachable=True,
        origin_node_id=path_nodes[0],
        destination_node_id=path_nodes[-1],
        node_ids=path_nodes,
        edge_ids=edge_ids,
        edge_codes=edge_codes,
        coordinates=coords,
        distance_km=round(dist_km, 2),
        estimated_travel_time_min=round(time_min, 1),
        weighted_cost=round(weighted_cost, 2),
        risk_score=round(max_risk, 1),
        risk_summary=risk_summary,
        selection_reason=selection_reason,
        hazard_records=hazards,
    )


def calculate_candidate_routes(
    db: Session,
    origin_node_id: int,
    destination_node_id: int,
    mode: TransportMode = "road",
    max_alternatives: int = 3,
    *,
    preloaded_graph: PreloadedGraph | None = None,
) -> list[RouteOption]:
    """
    Calculate the best feasible route and up to (max_alternatives - 1) alternatives,
    strictly excluding closed road edges.
    """
    graph, nodes, edges = preloaded_graph if preloaded_graph is not None else build_road_graph(db, mode=mode)
    if origin_node_id not in graph or destination_node_id not in graph:
        return []

    if origin_node_id == destination_node_id:
        node = nodes[origin_node_id]
        return [
            RouteOption(
                reachable=True,
                origin_node_id=origin_node_id,
                destination_node_id=destination_node_id,
                node_ids=[origin_node_id],
                edge_ids=[],
                edge_codes=[],
                coordinates=[[node.latitude, node.longitude]],
                distance_km=0.0,
                estimated_travel_time_min=0.0,
                weighted_cost=0.0,
                risk_score=0.0,
                risk_summary="Origin equals destination; no transit required.",
                selection_reason="Local staging at same network node.",
                hazard_records=[],
            )
        ]

    try:
        raw_paths = list(islice(nx.shortest_simple_paths(graph, origin_node_id, destination_node_id, weight="weight"), max_alternatives))
    except nx.NetworkXNoPath:
        return []

    return [_summarize_path(path, graph, nodes, edges) for path in raw_paths]


def calculate_shortest_route(
    db: Session,
    origin_node_id: int,
    destination_node_id: int,
    mode: TransportMode = "road",
    *,
    preloaded_graph: PreloadedGraph | None = None,
) -> RouteOption:
    routes = calculate_candidate_routes(
        db,
        origin_node_id,
        destination_node_id,
        mode=mode,
        max_alternatives=1,
        preloaded_graph=preloaded_graph,
    )
    if routes:
        return routes[0]
    return RouteOption(
        reachable=False,
        origin_node_id=origin_node_id,
        destination_node_id=destination_node_id,
        node_ids=[],
        edge_ids=[],
        edge_codes=[],
        coordinates=[],
        distance_km=0.0,
        estimated_travel_time_min=0.0,
        weighted_cost=float("inf"),
        risk_score=100.0,
        risk_summary="Destination unreachable under current road closures and transport mode constraints.",
        selection_reason="No feasible open path exists in the road graph.",
        hazard_records=[],
    )
