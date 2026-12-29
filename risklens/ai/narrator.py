"""Calls the Claude API to narrate a ScoreResult into an executive summary,
remediation plan, and risk register.

This module never recomputes or overrides scores -- it only narrates the
deterministic output of risklens.scoring. Requires ANTHROPIC_API_KEY to be
set (see .env.example); not exercised by the test suite or CI, which run
with mocked responses.

Re-running an identical assessment is served from narrative_cache instead
of re-spending tokens on a response that would come back identical -- see
that module for what counts as identical.

`audience` picks who the narrative is written for (see
prompts.AUDIENCE_INSTRUCTIONS); it changes the system prompt only, never the
payload, and is part of the cache key.
"""

from __future__ import annotations

import json

import anthropic
from dotenv import load_dotenv

from risklens.ai.narrative_cache import get_cached_narrative, store_narrative
from risklens.ai.prompts import build_system_prompt, build_user_prompt, normalize_audience
from risklens.models import ScoreResult

MODEL = "claude-opus-4-8"

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "executive_summary": {"type": "string"},
        "remediation_plan": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question_id": {"type": "string"},
                    "title": {"type": "string"},
                    "rationale": {"type": "string"},
                    "next_step": {"type": "string"},
                },
                "required": ["question_id", "title", "rationale", "next_step"],
                "additionalProperties": False,
            },
        },
        "risk_register": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question_id": {"type": "string"},
                    "risk": {"type": "string"},
                    "likelihood": {"type": "string"},
                    "impact": {"type": "string"},
                    "owner": {"type": "string"},
                },
                "required": ["question_id", "risk", "likelihood", "impact", "owner"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["executive_summary", "remediation_plan", "risk_register"],
    "additionalProperties": False,
}


def generate_narrative(result: ScoreResult, audience: str | None = None) -> dict:
    audience = normalize_audience(audience)
    cached = get_cached_narrative(result, audience)
    if cached is not None:
        return cached

    load_dotenv()
    client = anthropic.Anthropic()

    response = client.messages.create(
        model=MODEL,
        max_tokens=8192,
        system=build_system_prompt(audience),
        messages=[{"role": "user", "content": build_user_prompt(result)}],
        output_config={"format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
    )

    text = next(block.text for block in response.content if block.type == "text")
    narrative = json.loads(text)
    store_narrative(result, narrative, audience)
    return narrative
