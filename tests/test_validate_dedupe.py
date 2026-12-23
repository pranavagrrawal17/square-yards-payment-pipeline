"""Unit tests for running balance reconciliation, totals, exclusions, corrections, and supersession."""
from decimal import Decimal

from src.dedupe import apply_corrections, apply_reversals, deduplicate_and_supersede
from src.models import PaymentRecord
from src.validate import classify_exclusion, route_record, verify_running_balances, verify_stated_totals


def _make_rec(**kw) -> PaymentRecord:
    defaults = dict(
        record_id="r1",
        source_test="TEST 01",
        source_file="Test 1.pdf",
        page=1,
        value_date="2026-12-01",
        builder_raw="Sarovanta Promoters and Builders",
        builder_canonical="Sarovanta",
        amount=Decimal("100000.00"),
        currency="INR",
        direction="credit",
        receiving_account="Silvermoor Capital",
        bank_reference="REF1234567890",
        confidence=0.95,
        extraction_method="pdftotext_layout",
        is_statement_source=True,
    )
    defaults.update(kw)
    return PaymentRecord(**defaults)


class TestRunningBalance:
    def test_normal_account_ok_and_mismatch(self):
        rows = [
            _make_rec(record_id="a", amount=Decimal("500.00"), direction="credit", running_balance=Decimal("1500.00")),
            _make_rec(record_id="b", amount=Decimal("200.00"), direction="debit", running_balance=Decimal("1300.00")),
            _make_rec(record_id="c", amount=Decimal("100.00"), direction="credit", running_balance=Decimal("9999.00")),
        ]
        opening = {("Test 1.pdf", "Silvermoor Capital"): (Decimal("1000.00"), False)}
        msgs = verify_running_balances(rows, opening)
        assert "BALANCE_FAIL" in msgs[0]
        assert "balance_mismatch" not in rows[0].flags
        assert "balance_mismatch" not in rows[1].flags
        assert "balance_mismatch" in rows[2].flags

    def test_overdraft_dr_balance_dubai_aed(self):
        rows = [
            _make_rec(
                record_id="d1",
                currency="AED",
                amount=Decimal("250000.00"),
                direction="credit",
                running_balance=Decimal("9662300.00"),
                balance_is_dr=True,
                receiving_account="Crescent Gulf Dubai",
            ),
            _make_rec(
                record_id="d2",
                currency="AED",
                amount=Decimal("162840.00"),
                direction="debit",
                running_balance=Decimal("9825140.00"),
                balance_is_dr=True,
                receiving_account="Crescent Gulf Dubai",
            ),
        ]
        opening = {("Test 1.pdf", "Crescent Gulf Dubai"): (Decimal("9912300.00"), True)}
        msgs = verify_running_balances(rows, opening)
        assert "BALANCE_OK" in msgs[0]
        assert not rows[0].flags
        assert not rows[1].flags

    def test_resolves_unknown_direction_from_balance(self):
        rows = [
            _make_rec(record_id="u1", amount=Decimal("300.00"), direction="unknown", running_balance=Decimal("700.00")),
        ]
        opening = {("Test 1.pdf", "Silvermoor Capital"): (Decimal("1000.00"), False)}
        verify_running_balances(rows, opening)
        assert rows[0].direction == "debit"
        assert "direction_resolved_by_balance" in rows[0].flags


class TestTotalsAndRouting:
    def test_total_mismatch_flags_credits(self):
        rows = [
            _make_rec(record_id="t1", amount=Decimal("100.00"), direction="credit"),
            _make_rec(record_id="t2", amount=Decimal("200.00"), direction="credit"),
        ]
        msgs = verify_stated_totals(rows, {("Test 1.pdf", "Silvermoor Capital"): {"credit_total": Decimal("500.00")}})
        assert "TOTAL_MISMATCH" in msgs[0]
        assert "document_total_mismatch" in rows[0].flags

    def test_exclusions_and_routing(self):
        sal = _make_rec(record_id="e1", direction="debit", raw_text="SALARY TRANSFER BATCH ACH645568")
        assert route_record(sal) == "rejected"
        assert sal.exclusion_reason == "debit_salary_transfer"

        cash = _make_rec(record_id="e2", direction="credit", raw_text="CASH DEPOSIT BRANCH 2514 CDP856427")
        assert classify_exclusion(cash) == "cash_deposit"

        upi = _make_rec(record_id="e3", direction="credit", raw_text="UPI/983194893949/JATIN P SAMPLE/PAYMENT")
        assert route_record(upi) == "rejected"

        unknown_b = _make_rec(record_id="r1", builder_canonical="", builder_raw="DUNMARROW VENTURES LLP")
        assert route_record(unknown_b) == "review"
        assert "unmatched_builder" in unknown_b.flags


class TestCorrectionsSupersessionAndDedupe:
    def test_singapore_correction_upsert(self):
        sg = _make_rec(
            record_id="sg1",
            source_test="TEST 02",
            source_file="Test 2.pdf",
            value_date="2026-12-09",
            amount=Decimal("621488.34"),
            currency="SGD",
            receiving_account="Tidewell Singapore",
            bank_reference="FAST7652373",
        )
        events = apply_corrections(
            [sg],
            [
                {
                    "source_test": "TEST 04",
                    "source_file": "Test 4.pdf",
                    "bank_reference": "FAST7652373",
                    "old_amount": Decimal("621488.34"),
                    "new_amount": Decimal("621578.34"),
                    "currency": "SGD",
                }
            ],
        )
        assert sg.amount == Decimal("621578.34")
        assert sg.currency == "SGD"
        assert events[0].event_type == "CORRECTION_APPLIED"

    def test_test20_supersedes_test10_with_corrected_amount(self):
        old_r = _make_rec(
            record_id="t10",
            source_test="TEST 10",
            source_file="Silvermoor_Capital_06-12Dec.pdf",
            value_date="2026-12-11",
            amount=Decimal("1933000.00"),
            bank_reference="CMS4431736751",
            doc_priority=10,
        )
        new_r = _make_rec(
            record_id="t20",
            source_test="TEST 20",
            source_file="Silvermoor_Capital_revised.pdf",
            value_date="2026-12-11",
            amount=Decimal("1942000.00"),
            bank_reference="CMS4431736751",
            doc_priority=30,
        )
        events = deduplicate_and_supersede([old_r, new_r])
        assert old_r.status == "rejected"
        assert new_r.status != "rejected"
        assert new_r.amount == Decimal("1942000.00")
        assert events[0].event_type == "SUPERSEDED_AMOUNT_CORRECTED"

    def test_split_payment_same_utr_not_deduped(self):
        s1 = _make_rec(
            record_id="s1",
            source_test="TEST 04",
            source_file="Test 4.pdf",
            value_date="2026-12-07",
            amount=Decimal("236000.00"),
            bank_reference="DLTNN62026120761166",
            invoice_refs=["INV 118"],
            receiving_account="Eastmere Capital",
            is_split_allocation=True,
        )
        s2 = _make_rec(
            record_id="s2",
            source_test="TEST 04",
            source_file="Test 4.pdf",
            value_date="2026-12-07",
            amount=Decimal("354000.00"),
            bank_reference="DLTNN62026120761166",
            invoice_refs=["INV 121"],
            receiving_account="Eastmere Capital",
            is_split_allocation=True,
        )
        deduplicate_and_supersede([s1, s2])
        assert s1.status != "rejected"
        assert s2.status != "rejected"

    def test_reversal_links_to_original_credit(self):
        cr = _make_rec(
            record_id="cr1",
            source_test="TEST 20",
            value_date="2026-12-19",
            amount=Decimal("247000.00"),
            direction="credit",
            bank_reference="PLMVN62026121910485",
        )
        dr = _make_rec(
            record_id="dr1",
            source_test="TEST 20",
            value_date="2026-12-20",
            amount=Decimal("247000.00"),
            direction="debit",
            bank_reference="PLMVN62026121910485",
            raw_text="REVERSAL PLMVN62026121910485 LUMIVARA",
        )
        events = apply_reversals([cr, dr])
        assert "reversed_on_statement" in cr.flags
        assert events[0].event_type == "REVERSAL_LINKED"
