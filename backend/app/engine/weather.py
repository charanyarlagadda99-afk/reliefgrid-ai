from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import ReliefCentre, RoadEdge, RoadNode, WeatherObservation


class OpenMeteoCurrent(BaseModel):
    time: str
    precipitation: float = Field(default=0.0, ge=0.0)
    wind_speed_10m: float = Field(default=0.0, ge=0.0)
    weather_code: int = Field(default=0)
    temperature_2m: float = Field(default=25.0)


class OpenMeteoResponse(BaseModel):
    latitude: float
    longitude: float
    current: OpenMeteoCurrent


WMO_DESCRIPTIONS: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}

ADVISORY_CAUTION_MULTIPLIER: dict[str, float] = {
    "none": 1.00,
    "unknown": 1.05,
    "low": 1.08,
    "moderate": 1.25,
    "high": 1.50,
}

LOCAL_HAZARD_BASELINE_FACTOR: dict[str, float] = {
    "none": 1.00,
    "low": 1.10,
    "moderate": 1.20,
    "high": 1.35,
    "critical": 1.50,
}


def classify_weather_advisory(precipitation_mm: float, wind_speed_kmh: float, weather_code: int) -> str:
    if weather_code >= 95 or precipitation_mm >= 20.0 or wind_speed_kmh >= 60.0:
        return "high"
    if weather_code in {63, 65, 81, 82} or precipitation_mm >= 5.0 or wind_speed_kmh >= 35.0:
        return "moderate"
    if precipitation_mm > 0.2 or weather_code >= 51:
        return "low"
    return "none"


def _fetch_open_meteo_http(
    location_name: str,
    latitude: float,
    longitude: float,
    base_url: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    """Pure HTTP fetch executed in worker threads without touching SQLAlchemy sessions."""
    now = datetime.now(timezone.utc)
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": "temperature_2m,precipitation,wind_speed_10m,weather_code",
        "timezone": "UTC",
    }
    try:
        with httpx.Client(timeout=timeout_seconds) as client:
            resp = client.get(base_url, params=params)
            resp.raise_for_status()
            parsed = OpenMeteoResponse.model_validate(resp.json())

        wcode = parsed.current.weather_code
        summary = WMO_DESCRIPTIONS.get(wcode, f"WMO weather code {wcode}")
        advisory = classify_weather_advisory(
            parsed.current.precipitation,
            parsed.current.wind_speed_10m,
            wcode,
        )
        try:
            obs_dt = datetime.fromisoformat(parsed.current.time.replace("Z", "+00:00"))
            if obs_dt.tzinfo is None:
                obs_dt = obs_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            obs_dt = now

        return {
            "location_name": location_name,
            "latitude": latitude,
            "longitude": longitude,
            "temperature_c": parsed.current.temperature_2m,
            "precipitation_mm": parsed.current.precipitation,
            "wind_speed_kmh": parsed.current.wind_speed_10m,
            "weather_code": wcode,
            "weather_summary": f"{summary} (Open-Meteo model observation; not a confirmed road closure)",
            "hazard_advisory_level": advisory,
            "is_forecast": False,
            "observation_time": obs_dt,
            "retrieved_at": now,
            "source": "open_meteo",
            "data_status": "live_external",
        }
    except (httpx.HTTPError, ValidationError, ValueError) as exc:
        return {
            "location_name": location_name,
            "latitude": latitude,
            "longitude": longitude,
            "temperature_c": None,
            "precipitation_mm": None,
            "wind_speed_kmh": None,
            "weather_code": None,
            "weather_summary": f"Open-Meteo unavailable ({type(exc).__name__}); using local road graph hazard records only",
            "hazard_advisory_level": "unknown",
            "is_forecast": False,
            "observation_time": now,
            "retrieved_at": now,
            "source": "fallback_unavailable",
            "data_status": "unavailable",
        }


def _get_cached_weather(db: Session, location_name: str) -> WeatherObservation | None:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    latest = db.scalar(
        select(WeatherObservation)
        .where(WeatherObservation.location_name == location_name)
        .order_by(WeatherObservation.retrieved_at.desc(), WeatherObservation.id.desc())
    )
    if not latest:
        return None

    retrieved = latest.retrieved_at
    if retrieved.tzinfo is None:
        retrieved = retrieved.replace(tzinfo=timezone.utc)

    ttl = (
        settings.weather_failure_cache_ttl_seconds
        if latest.data_status == "unavailable"
        else settings.weather_cache_ttl_seconds
    )
    if retrieved >= now - timedelta(seconds=ttl):
        return latest
    return None


def fetch_weather_for_location(
    db: Session,
    *,
    location_name: str,
    latitude: float,
    longitude: float,
    force_refresh: bool = False,
) -> WeatherObservation:
    """
    Fetch current weather observation/model estimate from Open-Meteo with:
    - Success caching (WEATHER_CACHE_TTL_SECONDS)
    - Short-lived failure caching (WEATHER_FAILURE_CACHE_TTL_SECONDS = 60s)
    - Strict Pydantic validation & timeouts
    Note: Weather advisories NEVER automatically declare a road closed.
    """
    if not force_refresh:
        cached = _get_cached_weather(db, location_name)
        if cached:
            return cached

    settings = get_settings()
    payload = _fetch_open_meteo_http(
        location_name,
        latitude,
        longitude,
        settings.open_meteo_base_url,
        settings.weather_timeout_seconds,
    )
    record = WeatherObservation(**payload)
    db.add(record)
    db.flush()
    return record


def apply_weather_cautions_to_roads(
    db: Session,
    centre_observations: list[tuple[ReliefCentre, dict[str, Any]]],
) -> list[str]:
    """
    Propagate localized Open-Meteo weather advisories into RoadEdge.weather_caution_factor
    for geographically proximate segments (incident to the centre node or within 0.45 deg).

    - Uses max() over overlapping centres so cautions do not multiply unboundedly.
    - Clears stale weather cautions when advisories drop back to 'none'.
    - NEVER sets is_closed=True solely from weather advisories.
    """
    if not centre_observations:
        return []

    nodes = {n.id: n for n in db.scalars(select(RoadNode)).all()}
    edges = list(db.scalars(select(RoadEdge)).all())
    updated_codes: list[str] = []

    for edge in edges:
        if edge.is_closed or edge.source == "simulated_event":
            continue

        n_from = nodes.get(edge.from_node_id)
        n_to = nodes.get(edge.to_node_id)
        if not n_from or not n_to:
            continue

        mid_lat = (n_from.latitude + n_to.latitude) / 2.0
        mid_lon = (n_from.longitude + n_to.longitude) / 2.0

        matched_factors: list[float] = []
        for centre, obs in centre_observations:
            advisory = obs.get("hazard_advisory_level", "none")
            obs_factor = ADVISORY_CAUTION_MULTIPLIER.get(advisory, 1.0)
            incident_to_centre = (
                centre.road_node_id is not None
                and (edge.from_node_id == centre.road_node_id or edge.to_node_id == centre.road_node_id)
            )
            near_centre = math.hypot(mid_lat - centre.latitude, mid_lon - centre.longitude) <= 0.45
            if incident_to_centre or near_centre:
                matched_factors.append(obs_factor)

        if matched_factors:
            base_local = LOCAL_HAZARD_BASELINE_FACTOR.get(edge.hazard_level, 1.0)
            target_factor = round(max(base_local, max(matched_factors)), 2)
            if abs(edge.weather_caution_factor - target_factor) > 0.001:
                edge.weather_caution_factor = target_factor
                if not edge.code.endswith("-REV"):
                    updated_codes.append(edge.code)

    db.flush()
    return sorted(set(updated_codes))


def refresh_all_centre_weather(db: Session, force_refresh: bool = False) -> list[dict[str, Any]]:
    settings = get_settings()
    centres = list(db.scalars(select(ReliefCentre)).all())
    cached_map: dict[int, WeatherObservation] = {}
    misses: list[ReliefCentre] = []

    for c in centres:
        if not force_refresh:
            cached = _get_cached_weather(db, c.name)
            if cached:
                cached_map[c.id] = cached
                continue
        misses.append(c)

    fetched_map: dict[int, WeatherObservation] = {}
    if misses:
        with ThreadPoolExecutor(max_workers=min(4, len(misses))) as pool:
            futures = {
                c.id: pool.submit(
                    _fetch_open_meteo_http,
                    c.name,
                    c.latitude,
                    c.longitude,
                    settings.open_meteo_base_url,
                    settings.weather_timeout_seconds,
                )
                for c in misses
            }
            for cid, fut in futures.items():
                payload = fut.result()
                rec = WeatherObservation(**payload)
                db.add(rec)
                fetched_map[cid] = rec
        db.flush()

    observations: list[dict[str, Any]] = []
    centre_pairs: list[tuple[ReliefCentre, dict[str, Any]]] = []
    for c in centres:
        obs = cached_map.get(c.id) or fetched_map[c.id]
        obs_dict = {
            "location_name": obs.location_name,
            "temperature_c": obs.temperature_c,
            "precipitation_mm": obs.precipitation_mm,
            "wind_speed_kmh": obs.wind_speed_kmh,
            "weather_summary": obs.weather_summary,
            "hazard_advisory_level": obs.hazard_advisory_level,
            "source": obs.source,
            "data_status": obs.data_status,
            "retrieved_at": obs.retrieved_at.isoformat(),
        }
        observations.append(obs_dict)
        centre_pairs.append((c, obs_dict))

    apply_weather_cautions_to_roads(db, centre_pairs)
    return observations
