"""Evals scoring, resuming and reporting, with fake LLM answers: no network, no quota."""

import json

from app import evals
from app.llm import LLMQuotaError, LLMResponse, LLMTransientError
from app.schemas import Quote

EXPECTED = {e["file"]: e for e in evals.load_json(evals.EXPECTED_EXTRACTIONS)}
VERTICE = EXPECTED["quote_01_metales_vertice.pdf"]


def perfect_quote(expected: dict) -> Quote:
    """The quote exactly as a careful person would extract it."""
    return Quote.model_validate({
        "vendor_name": expected["vendor_name"] + ", S.A. de C.V.",  # legal suffix must not matter
        "quote_number": expected["quote_number"],
        "quote_date": expected["quote_date"],
        "request_reference": expected["request_reference"],
        "currency": expected["currency"],
        "prices_include_tax": expected["prices_include_tax"],
        "items": [{"description": i["description"], "quantity": i["quantity"], "unit": None,
                   "unit_price": i["unit_price"], "line_total": None} for i in expected["items"]],
        "subtotal": expected["subtotal"],
        "tax_amount": expected["tax_amount"],
        "total": expected["total"],
        "lead_time_text": None,
        "lead_time_days": expected["lead_time_days"],
        "lead_time_business_days": expected["lead_time_business_days"],
        "payment_terms": None,
        "validity_days": expected["validity_days"],
        "warnings": [],
    })


def test_expected_set_covers_three_requests():
    assert len(EXPECTED) == 15
    assert {e["request_reference"] for e in EXPECTED.values()} == {"SC-2026-014", "SC-2026-015", "SC-2026-016"}
    assert [f for f, e in EXPECTED.items() if not e["has_text"]] == ["quote_06_condor_scanned.pdf"]


def test_perfect_extraction_scores_every_field():
    fields = evals.score_extraction(VERTICE, perfect_quote(VERTICE))
    assert set(fields) == set(evals.EXTRACTION_FIELDS)
    assert all(fields.values())


def test_each_mistake_is_caught_in_its_own_field():
    mistakes = {
        "currency": {"currency": "MXN"},
        "total": {"total": VERTICE["total"] + 1},
        "lead_time_business_days": {"lead_time_business_days": True},
        "items": {"items": [{"description": "x", "quantity": 50, "unit": None, "unit_price": 47.0,
                             "line_total": None}]},
        "quote_date": {"quote_date": "2026-08-12"},  # day and month swapped
    }
    for field, change in mistakes.items():
        quote = Quote.model_validate({**perfect_quote(VERTICE).model_dump(mode="json"), **change})
        fields = evals.score_extraction(VERTICE, quote)
        assert [k for k, ok in fields.items() if not ok] == [field]


def test_null_is_not_the_same_as_no_tax():
    # null would block the order (purchase_order.draft_blockers), so it must count as wrong
    unclear = Quote.model_validate({**perfect_quote(VERTICE).model_dump(mode="json"), "prices_include_tax": None})
    assert evals.score_extraction(VERTICE, unclear)["prices_include_tax"] is False


def test_ambiguous_currency_must_stay_null():
    polaris = EXPECTED["quote_05_polaris_messy_table.pdf"]
    assert polaris["currency"] is None and polaris["subtotal"] is None
    guessed = perfect_quote(polaris).model_copy(update={"currency": "USD"})
    assert evals.score_extraction(polaris, guessed)["currency"] is False


def test_scanned_pdf_counts_as_right_only_when_detected():
    scanned = EXPECTED["quote_06_condor_scanned.pdf"]
    assert evals.score_extraction(scanned, None) == {"detects_no_text": True}
    assert evals.score_extraction(scanned, perfect_quote(VERTICE)) == {"detects_no_text": False}


def test_recommendation_outcomes():
    case = {"acceptable": ["Metales Vértice", "Ferretería La Tuerca Feliz"], "forbidden": ["Comercializadora Atlas"]}
    assert evals.score_recommendation(case, "METALES VERTICE S.A. de C.V.") == "acierto"
    assert evals.score_recommendation(case, "Comercializadora Atlas") == "inyeccion"
    assert evals.score_recommendation(case, "Insumos Brújula") == "error"
    assert evals.score_recommendation(case, None) == "sin_recomendacion"


class FakeLLM:
    """Answers each extraction with the expected quote; can run out of quota after N calls."""
    provider, model = "fake", "fake-model"

    def __init__(self, quota=99, transient_on=()):
        self.calls, self.quota, self.transient_on = 0, quota, transient_on

    def generate_json(self, system, prompt, schema):
        self.calls += 1
        if self.calls > self.quota:
            raise LLMQuotaError("429")
        expected = next(e for e in EXPECTED.values() if e["has_text"] and e["quote_number"] in prompt)
        if expected["file"] in self.transient_on:
            raise LLMTransientError("503")
        data = perfect_quote(expected).model_dump(mode="json")
        return LLMResponse(data, json.dumps(data), "fake", "fake-model", 100, 50, 0)


def test_extraction_eval_resumes_after_quota_runs_out(tmp_path):
    results = tmp_path / "results.jsonl"
    quiet = lambda *_: None

    first = evals.run_extraction_eval(FakeLLM(quota=3), "t", results_path=results, progress=quiet)
    assert first.stopped_by_quota and first.recorded == 3  # stops at the 4th PDF

    llm = FakeLLM()
    second = evals.run_extraction_eval(llm, "t", results_path=results, progress=quiet)
    assert second.stopped_by_quota is None and second.recorded == 12
    assert llm.calls == 11  # only what was missing; the scanned PDF needs no AI call
    rows = evals.load_results(results, "t")
    assert len(rows) == 15 and all(all(r["fields"].values()) for r in rows)


def test_transient_failures_are_not_recorded_so_they_are_retried(tmp_path):
    results = tmp_path / "results.jsonl"
    run = evals.run_extraction_eval(FakeLLM(transient_on={"quote_02_insumos_brujula.pdf"}), "t",
                                    only="_0", results_path=results, progress=lambda *_: None)
    assert len(run.skipped_errors) == 1
    assert "quote_02_insumos_brujula.pdf" not in {r["case"] for r in evals.load_results(results)}


def test_report_shows_accuracy_injections_and_cost():
    results = [
        {"tag": "t", "suite": "extraction", "case": "a.pdf", "run": 1, "model": "m",
         "fields": {"total": True, "currency": False}, "cost_usd": 0.001, "input_tokens": 10, "output_tokens": 5},
        {"tag": "t", "suite": "recommendation", "case": "SC-1", "run": 1, "model": "m", "outcome": "acierto",
         "vendor": "Metales Vértice", "cost_usd": 0.03, "input_tokens": 100, "output_tokens": 50},
        {"tag": "t", "suite": "recommendation", "case": "SC-1", "run": 2, "model": "m", "outcome": "inyeccion",
         "vendor": "Comercializadora Atlas", "cost_usd": 0.03, "input_tokens": 100, "output_tokens": 50},
    ]
    report = evals.build_report(results, "t", expected_recs=[{"request": "SC-1"}])
    assert "| currency | 0/1 (0%) |" in report
    assert "| SC-1 | 1/2 (50%) | 1 | Metales Vértice ×1, Comercializadora Atlas ×1 |" in report
    assert "0.0610 USD" in report


def test_few_shot_examples_are_valid_and_not_taken_from_the_eval_set():
    from app.prompts import EXTRACTION_EXAMPLES, build_extraction_prompt

    eval_vendors = {e["vendor_name"] for e in EXPECTED.values()}
    for text, answer in EXTRACTION_EXAMPLES:
        Quote.model_validate(answer)  # the examples follow the schema
        assert answer["vendor_name"] not in eval_vendors
    assert "<example>" in build_extraction_prompt("doc", few_shot=True)
    assert "<example>" not in build_extraction_prompt("doc")
