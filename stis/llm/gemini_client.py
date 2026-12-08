"""Google Gemini wrapper with structured JSON output and context-window resilience."""

from __future__ import annotations

import dataclasses
import json
import logging
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel

try:
    from google import genai
    from google.genai import types
except ImportError:  # pragma: no cover - handled gracefully when SDK unavailable
    genai = None  # type: ignore[assignment]
    types = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"

_DEFAULT_SIMULATION_PROMPT = """You are a socio-technical impact analyst.
Analyze the following three impact rings and answer the user's question with specific, actionable details.
The stakeholder_checklist must name specific people from the human_impact experts list. Do not invent people.

User Question: {user_question}
Code Impact: {code_impact_json}
Human Impact: {human_impact_json}
Business Impact: {business_impact_json}
Unstructured Context: {unstructured_context_json}
"""

_DEFAULT_BUSINESS_PROMPT = """Infer affected business processes and overall risk from these files and issues.
Affected Files: {affected_files_json}
Issues: {issues_json}
Output JSON: {{"processes": [{{"name": str, "risk_level": str, "rationale": str}}], "overall_risk": str}}
"""


class StakeholderChecklistItemSchema(BaseModel):
    """Schema for one stakeholder checklist entry."""

    person: str
    reason: str
    urgency: str


class SimulationReportSchema(BaseModel):
    """Structured JSON output schema for Gemini simulation reports."""

    executive_summary: str
    code_blast_radius: str
    human_blast_radius: str
    business_blast_radius: str
    stakeholder_checklist: list[StakeholderChecklistItemSchema]
    recommended_action: str


class InferredProcessSchema(BaseModel):
    """Schema for one inferred business process."""

    name: str
    risk_level: str
    rationale: str


class BusinessInferenceSchema(BaseModel):
    """Structured JSON output schema for Gemini business process inference."""

    processes: list[InferredProcessSchema]
    overall_risk: str


def _to_serializable(value: Any) -> Any:
    """Convert dataclasses or Pydantic objects into JSON-serializable structures."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, BaseModel):
        return value.model_dump()
    return value


def _load_prompt_template(filename: str, fallback: str) -> str:
    """Read a prompt file from prompts/ with safe inline fallback."""
    candidate = _PROMPTS_DIR / filename
    try:
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")
    except Exception as exc:
        logger.warning("Failed to read prompt %s: %s", candidate, exc)
    return fallback


def _is_context_length_error(exc: Exception) -> bool:
    """Return True if an exception indicates prompt/context length overflow."""
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "context",
            "token",
            "too large",
            "exceed",
            "max_tokens",
            "payload size",
            "length",
        )
    )


def _strip_code_fences(raw: str) -> str:
    """Strip markdown ```json fences if returned by an LLM or mock."""
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


def _is_retryable_model_error(exc: Exception) -> bool:
    """Return True when an exception indicates a transient 503/429 model failure."""
    code = getattr(exc, "code", None)
    if code in (429, 503):
        return True
    msg = str(exc).upper()
    return any(
        token in msg
        for token in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "RATE LIMIT")
    )


def _normalize_models(
    model: str | Sequence[str],
    fallback_models: Sequence[str] | str | None = None,
) -> list[str]:
    """Normalize primary and fallback model names into a deduplicated ordered list."""
    raw_items: list[str] = []
    if isinstance(model, str):
        raw_items.append(model)
    else:
        raw_items.extend(str(item) for item in model)

    if isinstance(fallback_models, str):
        raw_items.extend(fallback_models.split(","))
    elif fallback_models is not None:
        raw_items.extend(str(item) for item in fallback_models)

    ordered: list[str] = []
    for item in raw_items:
        cleaned = item.strip()
        if cleaned and cleaned not in ordered:
            ordered.append(cleaned)
    return ordered or ["gemini-3.5-flash-lite"]


class GeminiClient:
    """Wrapper around Google Gemini providing structured simulation & inference outputs."""

    def __init__(
        self,
        api_key: str = "",
        model: str | Sequence[str] = "gemini-3.5-flash-lite",
        fallback_models: Sequence[str] | str | None = None,
        model_client: Any | None = None,
    ) -> None:
        """Initialize the Gemini client.

        Args:
            api_key: Google Gemini API key.
            model: Primary Gemini model identifier or ordered list of models to try.
            fallback_models: Optional additional fallback model IDs (list or comma-separated).
            model_client: Optional pre-built model-like object for testing.
        """
        self.api_key = api_key
        self.models: list[str] = _normalize_models(model, fallback_models)
        self.model_name = self.models[0]
        self._model = model_client
        self._client: Any | None = None

        if self._model is None:
            if genai is None or types is None:
                raise ImportError(
                    "The 'google-genai' package is required for GeminiClient. "
                    "Install it with `pip install google-genai`."
                )
            self._client = genai.Client(api_key=api_key or None)

    def _invoke_single_model(
        self,
        model_name: str,
        prompt: str,
        response_schema: type[BaseModel],
    ) -> str:
        """Execute one structured-JSON generation call against a specific Gemini model."""
        if self._model is not None:
            generation_config: dict[str, Any] = {
                "response_mime_type": "application/json",
                "response_schema": response_schema,
            }
            response = self._model.generate_content(
                prompt,
                generation_config=generation_config,
            )
            text = getattr(response, "text", None)
            if not text:
                raise ValueError("Gemini returned an empty response.")
            return _strip_code_fences(str(text))

        assert self._client is not None and types is not None
        config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=response_schema,
        )
        response = self._client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=config,
        )
        parsed = getattr(response, "parsed", None)
        if parsed is not None:
            if isinstance(parsed, BaseModel):
                return parsed.model_dump_json()
            validated = response_schema.model_validate(parsed)
            return validated.model_dump_json()

        text = getattr(response, "text", None)
        if not text:
            raise ValueError("Gemini returned an empty response.")
        cleaned = _strip_code_fences(str(text))
        validated = response_schema.model_validate_json(cleaned)
        return validated.model_dump_json()

    def _invoke_json(
        self,
        prompt: str,
        response_schema: type[BaseModel],
    ) -> str:
        """Invoke Gemini models in order, falling back after 1s on 503/429 errors."""
        last_exc: Exception | None = None
        for idx, model_name in enumerate(self.models):
            try:
                return self._invoke_single_model(model_name, prompt, response_schema)
            except Exception as exc:
                last_exc = exc
                has_next = idx < len(self.models) - 1
                if has_next and _is_retryable_model_error(exc):
                    logger.warning(
                        "Gemini model %s failed (%s); sleeping 1s before trying fallback model %s.",
                        model_name,
                        exc,
                        self.models[idx + 1],
                    )
                    time.sleep(1)
                    continue
                raise

        assert last_exc is not None
        raise last_exc

    def generate_simulation_report(
        self,
        code_impact: Any,
        human_impact: Any,
        business_impact: Any,
        user_question: str,
        unstructured_context: list[dict[str, Any]] | None = None,
    ) -> str:
        """Generate a structured JSON SimulationReport string from the three impact rings.

        Truncates ``unstructured_context`` progressively if context-length limits are
        encountered while keeping all structured impact JSON intact.
        """
        template = _load_prompt_template(
            "simulation_prompt.txt", _DEFAULT_SIMULATION_PROMPT
        )
        code_json = json.dumps(_to_serializable(code_impact), indent=2, default=str)
        human_json = json.dumps(_to_serializable(human_impact), indent=2, default=str)
        business_json = json.dumps(
            _to_serializable(business_impact), indent=2, default=str
        )

        items = list(unstructured_context or [])
        slices: list[list[dict[str, Any]]] = [items]
        if len(items) > 4:
            slices.append(items[: len(items) // 2])
            slices.append(items[:3])
        if items:
            slices.append([])

        last_exc: Exception | None = None
        for context_slice in slices:
            context_json = json.dumps(context_slice, indent=2, default=str)
            prompt = template.format(
                user_question=user_question,
                code_impact_json=code_json,
                human_impact_json=human_json,
                business_impact_json=business_json,
                unstructured_context_json=context_json,
            )
            try:
                return self._invoke_json(prompt, SimulationReportSchema)
            except Exception as exc:
                last_exc = exc
                if _is_context_length_error(exc) and context_slice:
                    logger.warning(
                        "Gemini context limit reached (%s); truncating unstructured context (%d -> fewer items).",
                        exc,
                        len(context_slice),
                    )
                    continue
                raise

        if last_exc is not None:
            raise last_exc
        raise RuntimeError("Failed to generate simulation report.")

    def infer_business_processes(
        self,
        affected_files: list[str],
        issues: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Infer business processes and overall risk from file paths and issue metadata."""
        template = _load_prompt_template(
            "business_inference_prompt.txt", _DEFAULT_BUSINESS_PROMPT
        )
        prompt = template.format(
            affected_files_json=json.dumps(affected_files, indent=2),
            issues_json=json.dumps(issues[:30], indent=2, default=str),
        )
        raw = self._invoke_json(prompt, BusinessInferenceSchema)
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return {"processes": [], "overall_risk": "LOW"}
        return {
            "processes": parsed.get("processes", []),
            "overall_risk": str(parsed.get("overall_risk", "LOW")).upper(),
        }
