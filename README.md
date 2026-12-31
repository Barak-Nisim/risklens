# RiskLens

[![CI](https://github.com/Barak-Nisim/risklens/actions/workflows/ci.yml/badge.svg)](https://github.com/Barak-Nisim/risklens/actions/workflows/ci.yml)

AI-assisted enterprise security readiness assessment tool. Scores a filled-out security questionnaire against NIST CSF 2.0, ranks the gaps by business impact, and (optionally) uses Claude to turn that into a leadership-facing executive summary, remediation plan, and Jira-importable backlog.

The scoring engine is deterministic, unit-tested, and has zero dependency on any AI service. The AI layer is a separate, optional piece bolted on top of it. See [`docs/architecture.md`](docs/architecture.md) for why it's split that way, and [`docs/scoring_methodology.md`](docs/scoring_methodology.md) for the scoring math.

## Quickstart

```bash
pip install -e ".[dev]"

# Deterministic report, no API key needed
risklens assess examples/sample_answers.yaml --no-ai
```

Sample output (excerpt):

```
# RiskLens Security Readiness Report: Acme Financial Services

**Date:** 2026-08-24
**Framework:** NIST Cybersecurity Framework 2.0
**Overall Score:** 2.04 / 4.0 (Defined)

## Function Scores

| Function | Score | Tier |
|---|---|---|
| Govern | 2.03 | Defined |
| Protect | 3.01 | Managed |
| Detect | 1.53 | Developing |
...

## Findings (prioritized)

| # | Question | Function / Category | Score | Weight |
|---|---|---|---|---|
| 1 | Can evidence for control effectiveness be produced on demand for an auditor? | Govern / Audit Readiness | 1/4 | 1.1 |
| 2 | Are existing vendors periodically reassessed for security and compliance risk? | Govern / Supply Chain / Vendor Risk | 1/4 | 1.0 |
...
```

### With AI narration

Copy `.env.example` to `.env`, add an `ANTHROPIC_API_KEY`, then drop `--no-ai`:

```bash
risklens assess examples/sample_answers.yaml
```

This adds an executive summary, a prioritized remediation plan, and a risk register to the report, generated from the same scored findings above (the AI narrates them, it doesn't recompute them). By default it's written for leadership; `--audience technical` (or "Written for: Technical team" on the web form) aims the same three sections at the security/IT team doing the work instead.

### Compare two assessments

```bash
risklens compare examples/sample_answers.yaml examples/sample_answers_followup.yaml
```

Scores two answer files side by side -- the same org three months apart (as in this example), or two different orgs -- and shows the score change overall and per function, which findings were resolved, which are new, which are still open, and the questions that moved most. Both sides are scored at one finding sensitivity (A's, or `--threshold`) so the findings line up; two different frameworks are refused. No AI call, nothing saved. The web UI has the same thing at `/compare`, and every report has a "Compare against another assessment" button that starts one with that report as side A.

### Export a Jira backlog

```bash
risklens assess examples/sample_answers.yaml --no-ai --jira-export backlog.csv
```

Produces a CSV with Summary / Issue Type / Priority / Description / Labels columns, ready to drag into Jira's CSV importer.

## Running your own assessment

Write an answers file in the same shape as `examples/sample_answers.yaml`: an org name, a date, and a score (0-4) plus optional notes for each question in `risklens/frameworks/nist_csf.yaml`.

A note can also carry an `evidence_type` (`policy_doc`, `audit_log`, `verbal`, or `unspecified`) recording how well-supported the answer is. It is optional and defaults to `unspecified`; the report's findings table shows it as a badge and can be re-sorted by it, so gaps resting on the weakest evidence can be reviewed first.

## Web UI

```bash
risklens serve
```

Opens a small product site at `http://127.0.0.1:8000`:

- `/` -- a landing page explaining what RiskLens does, why it matters, and how it's different
- `/how-it-works` -- a walkthrough of the actual scoring methodology (not a simplified version of it)
- `/compare` -- side-by-side comparison of two assessments, pre-filled with a before/after demo pair
- `/app` -- the live demo: an actual questionnaire (grouped by NIST CSF function, pre-filled with the sample data), not a YAML textarea. Submitting it scores the answers, renders the report, and shows a collapsed "View as YAML" section for anyone who wants to see the underlying data

All three pages sit on top of the same scoring engine, loader, and AI narrator the CLI uses. Not deployed publicly yet.

`risklens serve` logs one JSON line per request to stderr (method, path, status, duration, client) in place of uvicorn's access log. Query strings and form bodies are never logged, and nothing leaves the machine. Set `RISKLENS_LOG_LEVEL=DEBUG` to include static-asset requests, or `WARNING` to keep only errors.

## Development

```bash
pytest      # 31 tests, all mocked where they touch the AI layer -- no network calls, no cost
ruff check .
mypy        # type check; config in pyproject.toml
```

## Status

Core scoring engine, CLI, deterministic and AI-narrated reports, Jira export, and a local web UI are all working end to end. A public live deploy is the remaining item on the roadmap. See [open issues](https://github.com/Barak-Nisim/risklens/issues).

## License

MIT
