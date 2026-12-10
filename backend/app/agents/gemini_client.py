from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.config import get_settings
from app.observability import redact_secrets
from app.schemas import ParsedIncidentNeeds, ParsedNeedItem

T = TypeVar("T", bound=BaseModel)


@dataclass
class GeminiCallResult:
    success: bool
    model_used: str
    fallback_used: bool
    prompt_version: str
    parsed_output: Any | None = None
    text_output: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    error_message: str | None = None
    api_mode: str = "deterministic_fallback"
    cached_hit: bool = False


_MIN_INCIDENT_TITLE_LEN = 5
_MAX_PROMPT_CACHE_SIZE = 256

_KNOWN_CENTRES: dict[str, str] = {
    "majuli": "Majuli Riverbank Relief Camp",
    "barpeta": "Barpeta Flood Relief Shelter",
    "dhemaji": "Dhemaji Primary School Shelter",
    "morigaon": "Morigaon Community Centre",
}

_FALLBACK_ITEM_PATTERNS: tuple[tuple[str, str, str, str], ...] = (
    ("ITEM-WAT", "Clean Drinking Water (20L Jerrycan)", "jerrycans", r"(\d+)\s*(?:jerrycans?|liters?|litres?|water)"),
    ("ITEM-MED", "Trauma & Cholera Medical Kits", "kits", r"(\d+)\s*(?:medical\s*kits?|trauma\s*kits?|medicines?|kits?)"),
    ("ITEM-FOOD", "High-Energy Ration Packs", "packs", r"(\d+)\s*(?:ration\s*packs?|food\s*packs?|meals?|packs?)"),
    ("ITEM-SHLT", "Waterproof Family Tarpaulin Shelters", "units", r"(\d+)\s*(?:tarpaulins?|shelters?|tents?)"),
    ("ITEM-PWR", "Portable Emergency Generators", "units", r"(\d+)\s*(?:generators?|power\s*units?)"),
    ("ITEM-SAN", "Water Purification & Hygiene Kits", "kits", r"(\d+)\s*(?:hygiene\s*kits?|sanitation\s*kits?|purification)"),
)


def _extract_fallback_needs(lower: str, default_centre: str | None) -> list[ParsedNeedItem]:
    extracted: list[ParsedNeedItem] = []
    for code, name, unit, pattern in _FALLBACK_ITEM_PATTERNS:
        match = re.search(pattern, lower)
        if match:
            qty = max(1, min(100_000, int(match.group(1))))
            extracted.append(
                ParsedNeedItem(
                    item_code=code,
                    item_name=name,
                    quantity=qty,
                    unit=unit,
                    target_centre_name=default_centre,
                    confidence_note="Extracted deterministically via keyword/quantity match (fallback parser)",
                )
            )
        elif any(kw in lower for kw in name.lower().split()[:2]):
            extracted.append(
                ParsedNeedItem(
                    item_code=code,
                    item_name=name,
                    quantity=None,
                    unit=unit,
                    target_centre_name=default_centre,
                    confidence_note="Item mentioned without explicit quantity; clarification required",
                )
            )
    return extracted


def _deterministic_parse_incident_report(report_text: str) -> ParsedIncidentNeeds:
    """Deterministic fallback parser when Gemini is unconfigured or unavailable."""
    lower = report_text.lower()
    incident_type = next(
        (c for c in ("flood", "landslide", "cyclone", "earthquake", "bridge_collapse", "fire") if c.replace("_", " ") in lower or c in lower),
        "flood",
    )
    severity = 3
    if any(w in lower for w in ("critical", "catastrophic", "severe", "submerged", "cut off", "stranded", "emergency", "urgent")):
        severity = 5
    elif any(w in lower for w in ("high", "serious", "rising rapidly", "major")):
        severity = 4

    affected_locs = [name for key, name in _KNOWN_CENTRES.items() if key in lower]
    area = ", ".join(affected_locs) if affected_locs else "Unresolved geographical area (location confirmation required)"
    extracted = _extract_fallback_needs(lower, affected_locs[0] if len(affected_locs) == 1 else None)

    missing: list[str] = []
    if not affected_locs:
        missing.append("Exact relief centre or verified coordinates not identified in report.")
    if not extracted:
        missing.append("No explicit supply items or quantities identified in report.")
    for item in extracted:
        if item.quantity is None:
            missing.append(f"Quantity missing for {item.item_name}.")
        if len(affected_locs) > 1 and item.target_centre_name is None:
            missing.append(f"Multiple centres mentioned; clarify split for {item.item_name}.")

    first_sentence = report_text.strip().split(".")[0][:140]
    return ParsedIncidentNeeds(
        incident_name=first_sentence if len(first_sentence) >= _MIN_INCIDENT_TITLE_LEN else "Field Emergency Report (Deterministic Parse)",
        incident_type=incident_type,
        recommended_severity=severity,
        geographical_area=area,
        affected_locations=affected_locs,
        extracted_needs=extracted,
        missing_or_ambiguous=missing,
        conflicting_details=[],
        summary=f"Deterministic fallback extraction: {incident_type} report (severity {severity}/5) referencing {len(extracted)} supply item(s).",
    )


class GeminiApiError(RuntimeError):
    """Classified non-retryable Gemini SDK error (auth, quota, timeout, malformed output)."""

    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category


class GeminiLogisticsGateway:
    """
    Wrapper around the official google-genai Python SDK.
    - Reads GEMINI_API_KEY, GEMINI_MODEL, and GEMINI_TIMEOUT_SECONDS from env/config.
    - Applies HttpOptions(timeout=ms) on client initialization.
    - Attempts Gemini Interactions API when supported; falls back to
      models.generate_content ONLY for unsupported endpoint/capability errors
      (NEVER masking auth, rate-limit, timeout, or schema validation failures).
    """

    def __init__(self, client_factory: Callable[[str, int], Any] | None = None) -> None:
        self._client_factory = client_factory
        self._prompt_cache: dict[str, tuple[float, GeminiCallResult]] = {}

    def _cache_get(self, key: str, ttl_seconds: int) -> GeminiCallResult | None:
        if self._client_factory is not None or ttl_seconds <= 0:
            return None
        hit = self._prompt_cache.get(key)
        if not hit:
            return None
        ts, val = hit
        if (time.monotonic() - ts) > ttl_seconds:
            self._prompt_cache.pop(key, None)
            return None
        return GeminiCallResult(
            success=val.success,
            model_used=val.model_used,
            fallback_used=val.fallback_used,
            prompt_version=val.prompt_version,
            parsed_output=val.parsed_output,
            text_output=val.text_output,
            tool_calls=list(val.tool_calls),
            error_message=val.error_message,
            api_mode=val.api_mode,
            cached_hit=True,
        )

    def _cache_set(self, key: str, val: GeminiCallResult) -> None:
        if self._client_factory is not None or not val.success:
            return
        if len(self._prompt_cache) >= _MAX_PROMPT_CACHE_SIZE:
            oldest = next(iter(self._prompt_cache))
            self._prompt_cache.pop(oldest, None)
        self._prompt_cache[key] = (time.monotonic(), val)

    def _build_client(self, api_key: str) -> Any:
        settings = get_settings()
        timeout_ms = max(1000, int(settings.gemini_timeout_seconds * 1000))
        if self._client_factory is not None:
            # Support both 1-arg test factories and 2-arg (api_key, timeout_ms) factories
            try:
                return self._client_factory(api_key, timeout_ms)
            except TypeError:
                return self._client_factory(api_key)  # type: ignore[call-arg]
        from google import genai  # type: ignore
        from google.genai import types  # type: ignore

        return genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=timeout_ms),
        )

    @staticmethod
    def _sanitize_error(exc: Exception) -> str:
        return redact_secrets(f"{type(exc).__name__}: {exc}")[:300]

    @classmethod
    def _classify_exception(cls, exc: Exception) -> tuple[str, bool]:
        """Return (category, allow_models_fallback_if_from_interactions)."""
        text = str(exc).lower()
        name = type(exc).__name__.lower()
        if isinstance(exc, TimeoutError) or "timeout" in name or "timed out" in text or "deadline" in text:
            return "timeout", False
        if isinstance(exc, ValidationError) or "json" in name:
            return "malformed_output", False

        rules: tuple[tuple[str, bool, tuple[str, ...]], ...] = (
            ("auth_error", False, ("401", "403", "api_key_invalid", "api key not valid", "permission_denied", "unauthenticated")),
            ("rate_limit", False, ("429", "resource_exhausted", "quota", "rate limit", "rate_limit")),
            ("service_unavailable", False, ("503", "service_unavailable", "unavailable", "high demand", "overloaded")),
            (
                "unsupported_interactions",
                True,
                (
                    "not found",
                    "404",
                    "501",
                    "unsupported",
                    "no longer supported",
                    "legacy interactions",
                    "upgrade your google-genai",
                    "not implemented",
                    "attribute",
                ),
            ),
        )
        for category, allow_compat, keywords in rules:
            if any(k in text for k in keywords):
                return category, allow_compat
        return "api_error", False

    def extract_structured_incident(self, report_text: str) -> GeminiCallResult:
        settings = get_settings()
        prompt_ver = "incident-parse-v1.2"
        if not settings.gemini_configured:
            return GeminiCallResult(
                success=False,
                model_used="deterministic-fallback",
                fallback_used=True,
                prompt_version=prompt_ver,
                parsed_output=_deterministic_parse_incident_report(report_text),
                error_message="GEMINI_API_KEY not configured; used deterministic fallback parser.",
                api_mode="deterministic_fallback",
            )

        prompt = (
            "You are an emergency operations intake specialist. Extract structured relief requirements "
            "from the following field report. Never invent coordinates, quantities, or facts not present "
            "in the report; list missing quantities or ambiguous locations in `missing_or_ambiguous`.\n\n"
            f"Report:\n{report_text}"
        )
        cache_key = hashlib.sha256(f"extract:{settings.gemini_model}:{prompt}".encode()).hexdigest()
        cached = self._cache_get(cache_key, settings.gemini_cache_ttl_seconds)
        if cached is not None:
            return cached

        try:
            client = self._build_client(settings.gemini_api_key)
            used_model = settings.gemini_model
            try:
                parsed, api_mode = self._call_structured(client, settings.gemini_model, prompt, ParsedIncidentNeeds)
            except GeminiApiError as exc:
                fallback_model = settings.gemini_fallback_model.strip()
                if (
                    exc.category == "service_unavailable"
                    and fallback_model
                    and fallback_model != settings.gemini_model
                ):
                    parsed, api_mode = self._call_structured(client, fallback_model, prompt, ParsedIncidentNeeds)
                    used_model = fallback_model
                else:
                    raise
            res = GeminiCallResult(
                success=True,
                model_used=used_model,
                fallback_used=False,
                prompt_version=prompt_ver,
                parsed_output=parsed,
                api_mode=api_mode,
            )
            self._cache_set(cache_key, res)
            return res
        except Exception as exc:  # noqa: BLE001 - SDK raises heterogeneous transport/HTTP exceptions
            cat, _ = self._classify_exception(exc)
            return GeminiCallResult(
                success=False,
                model_used="deterministic-fallback",
                fallback_used=True,
                prompt_version=prompt_ver,
                parsed_output=_deterministic_parse_incident_report(report_text),
                error_message=f"[{cat}] {self._sanitize_error(exc)}",
                api_mode="deterministic_fallback",
            )

    @staticmethod
    def _extract_interaction_text(interaction: Any) -> str | None:
        raw_text = getattr(interaction, "output_text", None)
        if raw_text:
            return raw_text
        for out in getattr(interaction, "outputs", None) or []:
            text_val = getattr(out, "text", None)
            if text_val:
                return text_val
        return None

    def _call_structured(self, client: Any, model: str, prompt: str, schema_cls: type[T]) -> tuple[T, str]:
        settings = get_settings()
        use_interactions = settings.gemini_use_interactions_api or (
            not hasattr(client, "models") and hasattr(client, "interactions")
        )
        if use_interactions and hasattr(client, "interactions") and hasattr(client.interactions, "create"):
            try:
                interaction = client.interactions.create(
                    model=model,
                    input=prompt,
                    response_mime_type="application/json",
                    response_format=schema_cls.model_json_schema(),
                )
                raw_text = self._extract_interaction_text(interaction)
                if raw_text:
                    return schema_cls.model_validate_json(raw_text), "gemini_interactions_api"
            except Exception as exc:  # noqa: BLE001 - inspect SDK compatibility error before routing
                cat, allow_compat = self._classify_exception(exc)
                if not allow_compat:
                    raise GeminiApiError(cat, self._sanitize_error(exc)) from exc

        from google.genai import types  # type: ignore

        try:
            response = client.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=schema_cls,
                    temperature=0.1,
                ),
            )
        except Exception as exc:  # noqa: BLE001
            cat, _ = self._classify_exception(exc)
            raise GeminiApiError(cat, self._sanitize_error(exc)) from exc

        if getattr(response, "parsed", None) is not None:
            parsed = response.parsed
            if isinstance(parsed, schema_cls):
                return parsed, "gemini_models_generate_content"
            return schema_cls.model_validate(parsed), "gemini_models_generate_content"
        return schema_cls.model_validate_json(response.text), "gemini_models_generate_content"

    def summarize_operational_decision(
        self,
        context_payload: dict[str, Any],
        deterministic_summary: str,
    ) -> GeminiCallResult:
        settings = get_settings()
        prompt_ver = "decision-summary-v1.1"
        if not settings.gemini_configured:
            return GeminiCallResult(
                success=False,
                model_used="deterministic-fallback",
                fallback_used=True,
                prompt_version=prompt_ver,
                text_output=deterministic_summary,
                error_message="GEMINI_API_KEY not configured; using deterministic operational explanation.",
                api_mode="deterministic_fallback",
            )

        prompt = (
            "Summarize this emergency logistics decision concisely for an Emergency Operations Centre "
            "commander. State only facts present in the structured data; highlight shortages, route hazards, "
            "and replanning impacts accurately.\n\n"
            f"Data:\n{json.dumps(context_payload, default=str)}"
        )
        cache_key = hashlib.sha256(f"summary:{settings.gemini_model}:{prompt}".encode()).hexdigest()
        cached = self._cache_get(cache_key, settings.gemini_cache_ttl_seconds)
        if cached is not None:
            return cached

        try:
            client = self._build_client(settings.gemini_api_key)
            use_interactions = settings.gemini_use_interactions_api or (
                not hasattr(client, "models") and hasattr(client, "interactions")
            )
            if use_interactions and hasattr(client, "interactions") and hasattr(client.interactions, "create"):
                try:
                    interaction = client.interactions.create(model=settings.gemini_model, input=prompt)
                    text = self._extract_interaction_text(interaction)
                    if text:
                        res = GeminiCallResult(
                            success=True,
                            model_used=settings.gemini_model,
                            fallback_used=False,
                            prompt_version=prompt_ver,
                            text_output=text.strip(),
                            api_mode="gemini_interactions_api",
                        )
                        self._cache_set(cache_key, res)
                        return res
                except Exception as exc:  # noqa: BLE001 - inspect SDK compatibility error before routing
                    cat, allow_compat = self._classify_exception(exc)
                    if not allow_compat:
                        raise GeminiApiError(cat, self._sanitize_error(exc)) from exc

            used_model = settings.gemini_model
            try:
                response = client.models.generate_content(model=used_model, contents=prompt)
            except Exception as exc:  # noqa: BLE001
                cat, _ = self._classify_exception(exc)
                fallback_model = settings.gemini_fallback_model.strip()
                if cat == "service_unavailable" and fallback_model and fallback_model != used_model:
                    used_model = fallback_model
                    response = client.models.generate_content(model=used_model, contents=prompt)
                else:
                    raise

            res = GeminiCallResult(
                success=True,
                model_used=used_model,
                fallback_used=False,
                prompt_version=prompt_ver,
                text_output=(getattr(response, "text", None) or deterministic_summary).strip(),
                api_mode="gemini_models_generate_content",
            )
            self._cache_set(cache_key, res)
            return res
        except Exception as exc:  # noqa: BLE001 - classified into single-shot deterministic fallback
            cat, _ = self._classify_exception(exc)
            return GeminiCallResult(
                success=False,
                model_used="deterministic-fallback",
                fallback_used=True,
                prompt_version=prompt_ver,
                text_output=deterministic_summary,
                error_message=f"[{cat}] {self._sanitize_error(exc)}",
                api_mode="deterministic_fallback",
            )

    def run_tool_calling_copilot(
        self,
        user_prompt: str,
        tool_schemas: list[dict[str, Any]],
        tool_executor: Callable[[str, dict[str, Any]], dict[str, Any]],
        fallback_handler: Callable[[str], tuple[str, list[dict[str, Any]]]],
    ) -> GeminiCallResult:
        """
        Execute Gemini function calling with manual dispatch against an explicit
        Pydantic-validated allowlist of tools. Never performs unrestricted writes.
        """
        settings = get_settings()
        prompt_ver = "copilot-tools-v1.1"
        if not settings.gemini_configured:
            fb_text, fb_calls = fallback_handler(user_prompt)
            return GeminiCallResult(
                success=False,
                model_used="deterministic-fallback",
                fallback_used=True,
                prompt_version=prompt_ver,
                text_output=fb_text,
                tool_calls=fb_calls,
                error_message="GEMINI_API_KEY not configured; executed deterministic tool inspection fallback.",
                api_mode="deterministic_fallback",
            )

        try:
            from google.genai import types  # type: ignore

            client = self._build_client(settings.gemini_api_key)
            declarations = [
                types.FunctionDeclaration(
                    name=t["name"],
                    description=t["description"],
                    parameters=t["parameters"],
                )
                for t in tool_schemas
            ]
            config = types.GenerateContentConfig(
                tools=[types.Tool(function_declarations=declarations)],
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                temperature=0.1,
            )
            contents: list[Any] = [user_prompt]
            executed_calls: list[dict[str, Any]] = []
            used_model = settings.gemini_model

            def _gen_step(contents_arg: list[Any], cfg_arg: Any) -> Any:
                nonlocal used_model
                try:
                    return client.models.generate_content(model=used_model, contents=contents_arg, config=cfg_arg)
                except Exception as exc:  # noqa: BLE001
                    cat, _ = self._classify_exception(exc)
                    fb_model = settings.gemini_fallback_model.strip()
                    if cat == "service_unavailable" and fb_model and fb_model != used_model:
                        used_model = fb_model
                        return client.models.generate_content(model=used_model, contents=contents_arg, config=cfg_arg)
                    raise

            for _step in range(4):
                response = _gen_step(contents, config)
                fn_calls = getattr(response, "function_calls", None) or []
                if not fn_calls:
                    return GeminiCallResult(
                        success=True,
                        model_used=used_model,
                        fallback_used=False,
                        prompt_version=prompt_ver,
                        text_output=(getattr(response, "text", None) or "").strip(),
                        tool_calls=executed_calls,
                        api_mode="gemini_models_function_calling",
                    )

                if response.candidates and response.candidates[0].content:
                    contents.append(response.candidates[0].content)

                response_parts = []
                for call in fn_calls:
                    name = call.name
                    args = dict(call.args or {})
                    tool_result = tool_executor(name, args)
                    executed_calls.append({"tool": name, "arguments": args, "result_summary": tool_result.get("summary", "ok")})
                    response_parts.append(
                        types.Part.from_function_response(name=name, response=tool_result)
                    )
                contents.append(types.Content(role="user", parts=response_parts))

            # Perform one final tool-free synthesis turn so max-step loops yield an actionable briefing
            synthesis_prompt = types.Content(
                role="user",
                parts=[
                    types.Part.from_text(
                        text="Synthesize a concise Emergency Operations Centre briefing using ONLY the verified tool outputs above."
                    )
                ],
            )
            final_resp = _gen_step([*contents, synthesis_prompt], types.GenerateContentConfig(temperature=0.1))
            final_text = (getattr(final_resp, "text", None) or "").strip() or (
                "Executed verified operational tools; inspect tool trace outputs for full details."
            )
            return GeminiCallResult(
                success=True,
                model_used=used_model,
                fallback_used=False,
                prompt_version=prompt_ver,
                text_output=final_text,
                tool_calls=executed_calls,
                api_mode="gemini_models_function_calling",
            )
        except Exception as exc:  # noqa: BLE001 - classified into single-shot deterministic fallback
            cat, _ = self._classify_exception(exc)
            fb_text, fb_calls = fallback_handler(user_prompt)
            return GeminiCallResult(
                success=False,
                model_used="deterministic-fallback",
                fallback_used=True,
                prompt_version=prompt_ver,
                text_output=fb_text,
                tool_calls=fb_calls,
                error_message=f"[{cat}] {self._sanitize_error(exc)}",
                api_mode="deterministic_fallback",
            )
