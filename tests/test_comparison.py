from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from risklens.cli import main
from risklens.comparison import ComparisonError, compare_assessments, render_comparison
from risklens.loader import load_assessment, load_framework
from risklens.models import Answer
from risklens.web.app import app

client = TestClient(app)

SAMPLE = "examples/sample_answers.yaml"
FOLLOWUP = "examples/sample_answers_followup.yaml"


def _compare(a=None, b=None, **kwargs):
    a = a or load_assessment(SAMPLE)
    b = b or load_assessment(FOLLOWUP)
    return compare_assessments(load_framework("nist_csf"), a, b, **kwargs)


def _ids(changes):
    return [c.question_id for c in changes]


# ---------- comparison logic ----------


def test_identical_assessments_show_no_change():
    sample = load_assessment(SAMPLE)

    comp = _compare(sample, sample)

    assert comp.overall_delta == 0
    assert comp.resolved_findings == comp.new_findings == ()
    assert comp.biggest_movers == ()
    assert all(d.delta == 0 for d in comp.function_deltas)
    assert len(comp.persisting_findings) == len(comp.a.findings)


def test_followup_resolves_regresses_and_persists_the_expected_findings():
    comp = _compare()

    assert sorted(_ids(comp.resolved_findings)) == ["gov-04", "gov-07", "rs-02"]
    assert _ids(comp.new_findings) == ["pr-06"]
    assert sorted(_ids(comp.persisting_findings)) == ["dt-02", "rc-02"]
    assert comp.same_org


def test_resolved_and_persisting_keep_a_priority_order():
    comp = _compare()
    a_order = [f.question.id for f in comp.a.findings]

    resolved = _ids(comp.resolved_findings)
    assert resolved == [q for q in a_order if q in resolved]


def test_biggest_movers_are_ranked_by_size_and_skip_unchanged_questions():
    comp = _compare()
    sizes = [abs(c.delta) for c in comp.biggest_movers]

    assert sizes == sorted(sizes, reverse=True)
    assert all(c.delta != 0 for c in comp.biggest_movers)
    assert _ids(comp.biggest_movers)[:2] == ["gov-04", "rs-02"]  # the two +2 moves


def test_deltas_match_the_rounded_scores_the_report_prints():
    comp = _compare()

    assert comp.overall_delta == round(
        round(comp.b.overall_score, 2) - round(comp.a.overall_score, 2), 2
    )
    for d in comp.function_deltas:
        assert d.delta == round(round(d.score_b, 2) - round(d.score_a, 2), 2)


def test_both_sides_are_scored_at_one_threshold():
    a = load_assessment(SAMPLE)
    b = replace(load_assessment(FOLLOWUP), finding_threshold=4.0)

    comp = _compare(a, b)

    assert comp.finding_threshold == a.finding_threshold
    assert comp.thresholds_differed
    assert _ids(comp.new_findings) == ["pr-06"]  # not every sub-4 answer in B


def test_explicit_threshold_overrides_both_sides():
    comp = _compare(finding_threshold=3.0)

    assert comp.finding_threshold == 3.0
    assert {f.score for f in comp.a.findings} <= {0.0, 1.0, 2.0}


def test_different_frameworks_are_refused():
    b = replace(load_assessment(FOLLOWUP), framework_id="cis_v8")

    with pytest.raises(ComparisonError, match="same framework"):
        _compare(b=b)


def test_two_different_orgs_compare_and_are_labelled_as_such():
    other = replace(
        load_assessment(SAMPLE),
        org_name="Globex",
        answers={"gov-01": Answer(question_id="gov-01", score=4)},
    )

    comp = _compare(b=other)

    assert not comp.same_org
    assert comp.overall_delta < 0  # everything Globex didn't answer scores 0


def test_rendered_markdown_covers_every_section():
    text = render_comparison(_compare())

    for heading in (
        "## By function",
        "## Findings resolved (3)",
        "## New findings (1)",
        "## Findings still open (2)",
        "## Biggest movers",
    ):
        assert heading in text
    assert "2026-08-24" in text and "2026-11-24" in text


# ---------- CLI ----------


def test_cli_compare_prints_the_comparison(capsys):
    assert main(["compare", SAMPLE, FOLLOWUP]) == 0

    out = capsys.readouterr().out
    assert "RiskLens Assessment Comparison" in out
    assert "New findings (1)" in out


def test_cli_compare_writes_to_a_file(tmp_path):
    output = tmp_path / "compare.md"

    assert main(["compare", SAMPLE, FOLLOWUP, "-o", str(output)]) == 0

    assert "Findings resolved (3)" in output.read_text(encoding="utf-8")


def test_cli_compare_reports_a_framework_mismatch(tmp_path, capsys):
    other = tmp_path / "other.yaml"
    other.write_text(
        Path(FOLLOWUP).read_text(encoding="utf-8").replace("framework: nist_csf", "framework: x"),
        encoding="utf-8",
    )

    assert main(["compare", SAMPLE, str(other)]) == 1
    assert "same framework" in capsys.readouterr().err


# ---------- web ----------


def test_compare_page_is_prefilled_with_the_demo_pair():
    response = client.get("/compare")

    assert response.status_code == 200
    assert 'name="answers_a"' in response.text and 'name="answers_b"' in response.text
    assert "2026-08-24" in response.text and "2026-11-24" in response.text


def test_compare_renders_the_result():
    response = client.post(
        "/compare",
        data={
            "answers_a": Path(SAMPLE).read_text(encoding="utf-8"),
            "answers_b": Path(FOLLOWUP).read_text(encoding="utf-8"),
        },
    )

    assert response.status_code == 200
    assert "Assessment comparison" in response.text
    assert "Acme Financial Services: 2026-08-24" in response.text
    assert "pr-06" in response.text
    assert 'class="band-badge band-low">+' in response.text


@pytest.mark.parametrize(
    ("answers_b", "message"),
    [
        ("", "Assessment B is empty"),
        ("org_name: [unclosed", "Assessment B isn&#39;t a valid RiskLens answers file"),
        ("date: 2026-01-01", "Assessment B isn&#39;t a valid RiskLens answers file"),
    ],
)
def test_compare_rerenders_the_form_with_an_error(answers_b, message):
    answers_a = Path(SAMPLE).read_text(encoding="utf-8")

    response = client.post("/compare", data={"answers_a": answers_a, "answers_b": answers_b})

    assert response.status_code == 400
    assert message in response.text
    assert "Acme Financial Services" in response.text  # A is kept, not wiped


def test_compare_refuses_mismatched_frameworks_with_a_400():
    b = Path(FOLLOWUP).read_text(encoding="utf-8").replace("framework: nist_csf", "framework: x")

    response = client.post(
        "/compare",
        data={"answers_a": Path(SAMPLE).read_text(encoding="utf-8"), "answers_b": b},
    )

    assert response.status_code == 400
    assert "same framework" in response.text


def test_report_page_offers_compare_and_seeds_side_a(monkeypatch, tmp_path):
    monkeypatch.setenv("RISKLENS_HISTORY_DIR", str(tmp_path / "history"))
    monkeypatch.setenv("RISKLENS_DECISIONS_DIR", str(tmp_path / "decisions"))
    report = client.post("/assess", data={"org_name": "Seed Co", "date": "2026-12-01"})
    assert 'action="/compare/new"' in report.text

    response = client.post("/compare/new", data={"answers_yaml": "org_name: Seed Co\n"})

    assert response.status_code == 200
    assert "org_name: Seed Co" in response.text
