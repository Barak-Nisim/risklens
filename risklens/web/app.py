"""FastAPI web UI for RiskLens.

Thin wrapper around the same loader/scoring/report modules the CLI uses --
no scoring or narration logic lives here. Run locally with `risklens serve`.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import os
from pathlib import Path

import yaml
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import FormData

from risklens.ai.prompts import (
    AUDIENCE_LABELS,
    AUDIENCES,
    DEFAULT_AUDIENCE,
    normalize_audience,
)
from risklens.comparison import ComparisonError, compare_assessments
from risklens.dashboard import build_executive_view, enrich_executive_view
from risklens.decisions import clear_decision, load_decisions, record_decision
from risklens.history import record_snapshot
from risklens.loader import dump_assessment, load_assessment, load_framework, parse_assessment
from risklens.models import (
    EVIDENCE_TYPES,
    Answer,
    Assessment,
    evidence_strength,
    evidence_type_label,
    normalize_evidence_type,
)
from risklens.report.jira_csv import FIELDNAMES as JIRA_FIELDNAMES
from risklens.report.jira_csv import build_rows as build_jira_rows
from risklens.scoring import (
    DEFAULT_FINDING_THRESHOLD,
    finding_sensitivity_label,
    score_assessment,
    tier_for_score,
)
from risklens.simulate import simulate_improvement
from risklens.web.limits import RequestGuardMiddleware
from risklens.web.request_log import RequestLogMiddleware, configure_logging

WEB_DIR = Path(__file__).parent
SAMPLE_ANSWERS_PATH = WEB_DIR.parent.parent / "examples" / "sample_answers.yaml"
FOLLOWUP_ANSWERS_PATH = WEB_DIR.parent.parent / "examples" / "sample_answers_followup.yaml"

if os.environ.get("RISKLENS_JSON_LOGS"):
    configure_logging()

app = FastAPI(title="RiskLens")
# body cap + per-client rate limit on the form-submitting routes; see limits.py
app.add_middleware(RequestGuardMiddleware)
# added last so it is the outermost layer and logs the guard's 413s/429s too
app.add_middleware(RequestLogMiddleware)
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")


def _sample_prefill() -> dict:
    if SAMPLE_ANSWERS_PATH.exists():
        sample = load_assessment(SAMPLE_ANSWERS_PATH)
        return {
            "org_name": sample.org_name,
            "date": sample.date,
            "answers": sample.answers,
            "finding_threshold": sample.finding_threshold,
        }
    return {
        "org_name": "",
        "date": "",
        "answers": {},
        "finding_threshold": DEFAULT_FINDING_THRESHOLD,
    }


def _ai_available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def _parse_threshold(raw: str | None) -> float:
    """Finding sensitivity from the questionnaire form: falls back to the
    default for a blank or unparsable value, and is clamped to the 0-4
    maturity scale rather than trusting an out-of-range number through."""
    if not raw:
        return DEFAULT_FINDING_THRESHOLD
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_FINDING_THRESHOLD
    return max(0.0, min(4.0, value))


def _form_text(form: FormData, key: str) -> str:
    """A form field as text, or "" when it is missing or is a file upload --
    no RiskLens form takes a file, so an upload in a text slot is just
    malformed input, the same as a missing field."""
    value = form.get(key)
    return value if isinstance(value, str) else ""


@app.get("/", response_class=HTMLResponse)
def landing(request: Request):
    return templates.TemplateResponse(request, "landing.html", {})


@app.get("/how-it-works", response_class=HTMLResponse)
def how_it_works(request: Request):
    return templates.TemplateResponse(request, "how_it_works.html", {})


@app.get("/app", response_class=HTMLResponse)
def app_form(request: Request):
    framework = load_framework("nist_csf")
    prefill = _sample_prefill()
    # rubric is identical across every question (shared via a YAML anchor in
    # nist_csf.yaml), so any one question's rubric works as the legend
    legend = framework.functions[0].categories[0].questions[0].rubric

    return templates.TemplateResponse(
        request,
        "app_form.html",
        {
            "framework": framework,
            "legend": legend,
            "org_name": prefill["org_name"],
            "date": prefill["date"],
            "prefill_answers": prefill["answers"],
            "finding_threshold": prefill["finding_threshold"],
            "finding_threshold_options": [
                (value, finding_sensitivity_label(value)) for value in (1.0, 2.0, 3.0, 4.0)
            ],
            "evidence_type_options": list(EVIDENCE_TYPES.items()),
            "audience_options": [(a, AUDIENCE_LABELS[a]) for a in AUDIENCES],
            "default_audience": DEFAULT_AUDIENCE,
            "ai_available": _ai_available(),
            "error": None,
        },
    )


@app.post("/assess", response_class=HTMLResponse)
async def assess(request: Request):
    form = await request.form()
    framework = load_framework("nist_csf")

    answers = {}
    for question in framework.all_questions():
        raw_score = _form_text(form, f"q_{question.id}")
        if not raw_score:
            continue
        answers[question.id] = Answer(
            question_id=question.id,
            score=int(raw_score),
            notes=_form_text(form, f"notes_{question.id}") or None,
            evidence_type=normalize_evidence_type(_form_text(form, f"evidence_{question.id}")),
        )

    assessment = Assessment(
        org_name=str(form.get("org_name") or "Untitled Organization"),
        date=str(form.get("date") or ""),
        framework_id="nist_csf",
        answers=answers,
        finding_threshold=_parse_threshold(_form_text(form, "finding_threshold") or None),
    )
    result = score_assessment(
        framework, assessment, finding_threshold=assessment.finding_threshold
    )
    answers_yaml = dump_assessment(assessment)
    history = record_snapshot(result)

    ai_narrative = None
    if form.get("use_ai") and _ai_available():
        from risklens.ai.narrator import generate_narrative

        ai_narrative = generate_narrative(
            result, audience=normalize_audience(str(form.get("audience") or ""))
        )

    decisions = load_decisions(assessment.org_name)
    executive_view = enrich_executive_view(build_executive_view(result, decisions), ai_narrative)

    return templates.TemplateResponse(
        request,
        "report.html",
        {
            "result": result,
            "ai_narrative": ai_narrative,
            "tier_for_score": tier_for_score,
            "finding_sensitivity_label": finding_sensitivity_label,
            "evidence_type_label": evidence_type_label,
            "evidence_strength": evidence_strength,
            "answers_yaml": answers_yaml,
            "history": history,
            "decisions": decisions,
            "executive_view": executive_view,
        },
    )


def _render_report_with_decisions(request: Request, answers_yaml: str) -> HTMLResponse:
    """Re-scores an assessment from its YAML and re-renders report.html --
    used after recording or clearing a decision, since the report page has
    no other persistent URL to redirect back to."""
    assessment = parse_assessment(answers_yaml)
    framework = load_framework(assessment.framework_id)
    result = score_assessment(
        framework, assessment, finding_threshold=assessment.finding_threshold
    )
    decisions = load_decisions(assessment.org_name)

    return templates.TemplateResponse(
        request,
        "report.html",
        {
            "result": result,
            "ai_narrative": None,
            "tier_for_score": tier_for_score,
            "finding_sensitivity_label": finding_sensitivity_label,
            "evidence_type_label": evidence_type_label,
            "evidence_strength": evidence_strength,
            "answers_yaml": answers_yaml,
            "history": [],
            "decisions": decisions,
            "executive_view": build_executive_view(result, decisions),
        },
    )


@app.post("/decisions/record", response_class=HTMLResponse)
async def decisions_record(request: Request):
    form = await request.form()
    answers_yaml = str(form.get("answers_yaml") or "")
    assessment = parse_assessment(answers_yaml)

    record_decision(
        assessment.org_name,
        str(form.get("question_id") or ""),
        str(form.get("status") or ""),
        str(form.get("rationale") or ""),
        decided_at=dt.date.today().isoformat(),
    )

    return _render_report_with_decisions(request, answers_yaml)


@app.post("/decisions/clear", response_class=HTMLResponse)
async def decisions_clear(request: Request):
    form = await request.form()
    answers_yaml = str(form.get("answers_yaml") or "")
    assessment = parse_assessment(answers_yaml)

    clear_decision(assessment.org_name, str(form.get("question_id") or ""))

    return _render_report_with_decisions(request, answers_yaml)


@app.post("/simulate", response_class=HTMLResponse)
async def simulate(request: Request):
    form = await request.form()
    answers_yaml = str(form.get("answers_yaml") or "")
    question_ids = [q for q in form.getlist("question_ids") if isinstance(q, str)]

    assessment = parse_assessment(answers_yaml)
    framework = load_framework(assessment.framework_id)
    sim = simulate_improvement(
        framework,
        assessment,
        question_ids,
        finding_threshold=assessment.finding_threshold,
    )

    return templates.TemplateResponse(
        request,
        "simulate.html",
        {"sim": sim, "answers_yaml": answers_yaml},
    )


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _compare_form(
    request: Request, answers_a: str, answers_b: str, error: str | None = None
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "compare_form.html",
        {"answers_a": answers_a, "answers_b": answers_b, "error": error},
        status_code=400 if error else 200,
    )


def _parse_side(label: str, text: str) -> Assessment:
    """Parses one side of a comparison, turning anything malformed into a
    ComparisonError that names the side, so the form can say which box to fix."""
    if not text.strip():
        raise ComparisonError(f"Assessment {label} is empty.")
    try:
        return parse_assessment(text)
    except (yaml.YAMLError, KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ComparisonError(
            f"Assessment {label} isn't a valid RiskLens answers file ({type(exc).__name__}: {exc})."
        ) from exc


@app.get("/compare", response_class=HTMLResponse)
def compare_form(request: Request):
    # demo pair: the sample org, then the same org reassessed three months later
    return _compare_form(
        request, _read_text(SAMPLE_ANSWERS_PATH), _read_text(FOLLOWUP_ANSWERS_PATH)
    )


@app.post("/compare/new", response_class=HTMLResponse)
def compare_from_report(request: Request, answers_yaml: str = Form("")):
    """Entry point from a report page: that assessment becomes side A."""
    return _compare_form(request, answers_yaml, "")


@app.post("/compare", response_class=HTMLResponse)
def compare(request: Request, answers_a: str = Form(""), answers_b: str = Form("")):
    try:
        a = _parse_side("A", answers_a)
        b = _parse_side("B", answers_b)
        try:
            framework = load_framework(a.framework_id)
        except FileNotFoundError as exc:
            raise ComparisonError(f"Unknown framework '{a.framework_id}' in assessment A.") from exc
        comp = compare_assessments(framework, a, b)
    except ComparisonError as exc:
        return _compare_form(request, answers_a, answers_b, str(exc))

    return templates.TemplateResponse(
        request,
        "compare.html",
        {"comp": comp, "finding_sensitivity_label": finding_sensitivity_label},
    )


@app.post("/jira-export")
def jira_export(answers_yaml: str = Form(...)):
    assessment = parse_assessment(answers_yaml)
    framework = load_framework(assessment.framework_id)
    result = score_assessment(
        framework, assessment, finding_threshold=assessment.finding_threshold
    )

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=JIRA_FIELDNAMES)
    writer.writeheader()
    writer.writerows(build_jira_rows(result))
    buffer.seek(0)

    filename = f"risklens-backlog-{result.assessment.org_name.replace(' ', '_')}.csv"
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
