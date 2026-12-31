"""Side-by-side comparison of two assessments: the same org at two points in
time, or two different orgs.

Takes two answer sets (A, the baseline, and B), scores each once with
score_assessment(), and diffs the results -- the same orchestration-only
posture as simulate.py: scoring.py is never modified or duplicated, and
there is no AI call anywhere in here, so a comparison is free and fully
deterministic.

Built on answer files rather than on history.py's snapshots, because a
snapshot keeps only the overall and per-function scores. Saying which
findings closed, which opened and which questions moved needs the answers
themselves.

Both assessments are scored at one finding threshold, or "resolved" and
"new" would partly measure a changed sensitivity setting rather than a
changed posture. An explicit threshold wins; otherwise A's is used, and
`thresholds_differed` records when B had been submitted at a different one
so the report can say so. Two assessments against different frameworks
are refused outright: there is no question-by-question correspondence to
diff.
"""

from __future__ import annotations

from dataclasses import dataclass

from risklens.models import Assessment, Framework, ScoreResult
from risklens.scoring import score_assessment

# how many of the largest per-question moves the comparison surfaces
MOVERS_SHOWN = 5


class ComparisonError(ValueError):
    """The two assessments can't be meaningfully compared."""


@dataclass(frozen=True)
class AreaDelta:
    """One function or category, scored on both sides."""

    id: str
    name: str
    score_a: float
    score_b: float
    delta: float


@dataclass(frozen=True)
class QuestionChange:
    question_id: str
    text: str
    function_name: str
    score_a: float
    score_b: float
    delta: float


@dataclass(frozen=True)
class AssessmentComparison:
    a: ScoreResult
    b: ScoreResult
    finding_threshold: float
    thresholds_differed: bool
    overall_delta: float
    function_deltas: tuple[AreaDelta, ...]
    category_deltas: tuple[AreaDelta, ...]
    resolved_findings: tuple[QuestionChange, ...]  # a finding in A, not in B
    new_findings: tuple[QuestionChange, ...]  # a finding in B, not in A
    persisting_findings: tuple[QuestionChange, ...]  # a finding on both sides
    biggest_movers: tuple[QuestionChange, ...]  # largest |delta| first, unchanged omitted

    @property
    def same_org(self) -> bool:
        return self.a.assessment.org_name.strip().lower() == (
            self.b.assessment.org_name.strip().lower()
        )


def _delta(a: float, b: float) -> float:
    """B minus A on the two-decimal scores the report shows, so a printed
    "2.04 -> 2.19" is always followed by +0.15, never a +0.16 that came from
    the unrounded values behind them."""
    return round(round(b, 2) - round(a, 2), 2)


def _question_scores(result: ScoreResult) -> dict[str, float]:
    return {
        qs.question.id: qs.score
        for fs in result.function_scores
        for cs in fs.category_scores
        for qs in cs.question_scores
    }


def _change(result_a: ScoreResult, question_id: str, a: float, b: float) -> QuestionChange:
    question = result_a.framework.question_by_id(question_id)
    function = next(
        fs.function
        for fs in result_a.function_scores
        for cs in fs.category_scores
        for qs in cs.question_scores
        if qs.question.id == question_id
    )
    return QuestionChange(
        question_id=question_id,
        text=question.text if question else question_id,
        function_name=function.name,
        score_a=a,
        score_b=b,
        delta=_delta(a, b),
    )


def compare_assessments(
    framework: Framework,
    a: Assessment,
    b: Assessment,
    finding_threshold: float | None = None,
) -> AssessmentComparison:
    for side, assessment in (("A", a), ("B", b)):
        if assessment.framework_id != framework.id:
            raise ComparisonError(
                f"Assessment {side} uses framework '{assessment.framework_id}', but the "
                f"comparison is against '{framework.id}'. Both sides must use the same framework."
            )

    threshold = finding_threshold if finding_threshold is not None else a.finding_threshold
    result_a = score_assessment(framework, a, finding_threshold=threshold)
    result_b = score_assessment(framework, b, finding_threshold=threshold)

    function_deltas = tuple(
        AreaDelta(
            id=fa.function.id,
            name=fa.function.name,
            score_a=fa.score,
            score_b=fb.score,
            delta=_delta(fa.score, fb.score),
        )
        for fa, fb in zip(result_a.function_scores, result_b.function_scores, strict=True)
    )
    category_deltas = tuple(
        AreaDelta(
            id=ca.category.id,
            name=ca.category.name,
            score_a=ca.score,
            score_b=cb.score,
            delta=_delta(ca.score, cb.score),
        )
        for fa, fb in zip(result_a.function_scores, result_b.function_scores, strict=True)
        for ca, cb in zip(fa.category_scores, fb.category_scores, strict=True)
    )

    scores_a = _question_scores(result_a)
    scores_b = _question_scores(result_b)
    findings_a = [f.question.id for f in result_a.findings]  # already in priority order
    findings_b = [f.question.id for f in result_b.findings]
    in_a, in_b = set(findings_a), set(findings_b)

    def changes(question_ids: list[str]) -> tuple[QuestionChange, ...]:
        return tuple(_change(result_a, q, scores_a[q], scores_b[q]) for q in question_ids)

    movers = sorted(
        (q for q in scores_a if scores_b[q] != scores_a[q]),
        key=lambda q: (-abs(scores_b[q] - scores_a[q]), q),
    )[:MOVERS_SHOWN]

    return AssessmentComparison(
        a=result_a,
        b=result_b,
        finding_threshold=threshold,
        thresholds_differed=a.finding_threshold != b.finding_threshold,
        overall_delta=_delta(result_a.overall_score, result_b.overall_score),
        function_deltas=function_deltas,
        category_deltas=category_deltas,
        resolved_findings=changes([q for q in findings_a if q not in in_b]),
        new_findings=changes([q for q in findings_b if q not in in_a]),
        persisting_findings=changes([q for q in findings_a if q in in_b]),
        biggest_movers=changes(movers),
    )


def _side_label(result: ScoreResult, side: str) -> str:
    a = result.assessment
    return f"{side}: {a.org_name}" + (f" ({a.date})" if a.date else "")


def render_comparison(comp: AssessmentComparison) -> str:
    lines = [
        "# RiskLens Assessment Comparison",
        "",
        f"**{_side_label(comp.a, 'A')}** vs **{_side_label(comp.b, 'B')}**  ",
        f"**Framework:** {comp.a.framework.name}  ",
        f"**Overall score:** {comp.a.overall_score:.2f} ({comp.a.tier}) -> "
        f"{comp.b.overall_score:.2f} ({comp.b.tier}) ({comp.overall_delta:+.2f})",
    ]
    if comp.thresholds_differed:
        lines.append(
            f"\n_The two assessments were submitted at different finding sensitivities; both are "
            f"scored here at {comp.finding_threshold:g} so their findings are comparable._"
        )

    lines += ["", "## By function", "", "| Function | A | B | Change |", "|---|---|---|---|"]
    lines += [
        f"| {d.name} | {d.score_a:.2f} | {d.score_b:.2f} | {d.delta:+.2f} |"
        for d in comp.function_deltas
    ]

    def section(title: str, items: tuple[QuestionChange, ...], empty: str) -> None:
        lines.extend(["", f"## {title} ({len(items)})", ""])
        if not items:
            lines.append(empty)
        for c in items:
            lines.append(f"- **{c.question_id}** {c.text} ({c.score_a:g} -> {c.score_b:g})")

    section("Findings resolved", comp.resolved_findings, "None.")
    section("New findings", comp.new_findings, "None.")
    section("Findings still open", comp.persisting_findings, "None.")
    section("Biggest movers", comp.biggest_movers, "No question changed score.")
    return "\n".join(lines)
