"""Unit tests for Indian/plain-language amounts, dates, relative dates, and builder matching."""
from datetime import date
from decimal import Decimal

import pytest

from src.normalize import (
    BuilderMatcher,
    clean_narration_to_builder_raw,
    extract_invoice_refs,
    parse_amount,
    parse_date,
)


class TestAmountParsing:
    def test_indian_grouping(self):
        amt, flags = parse_amount("12,16,000.00")
        assert amt == Decimal("1216000.00")
        assert "irregular_comma_grouping" not in flags

        amt2, flags2 = parse_amount("1,02,00,000.00")
        assert amt2 == Decimal("10200000.00")
        assert "irregular_comma_grouping" not in flags2

    def test_western_and_plain(self):
        amt, flags = parse_amount("621,488.34")
        assert amt == Decimal("621488.34")
        assert "irregular_comma_grouping" not in flags

        amt2, flags2 = parse_amount("1138000.00")
        assert amt2 == Decimal("1138000.00")
        assert flags2 == []

    def test_malformed_commas_and_spacing(self):
        amt, flags = parse_amount("1,83490.00")
        assert amt == Decimal("183490.00")
        assert "irregular_comma_grouping" in flags

        amt2, flags2 = parse_amount("1,12,\n690.00")
        assert amt2 == Decimal("112690.00")

        amt3, flags3 = parse_amount("2,18,890.\n00")
        assert amt3 == Decimal("218890.00")

    def test_plain_language_units(self):
        assert parse_amount("4.5 lakh")[0] == Decimal("450000.00")
        assert parse_amount("1.02 Cr")[0] == Decimal("10200000.00")
        assert parse_amount("5.9 L")[0] == Decimal("590000.00")
        assert parse_amount("3 lakh")[0] == Decimal("300000.00")
        assert parse_amount("Rs. 3.75 L")[0] == Decimal("375000.00")

        amt_approx, flags = parse_amount("approx 3 lakh")
        assert amt_approx == Decimal("300000.00")
        assert "approximate_amount" in flags

    def test_trailing_credit_marker_not_crore(self):
        amt, flags = parse_amount("4,00,610.00 CR")
        assert amt == Decimal("400610.00")
        assert "plain_language_amount" not in flags

    def test_masked_excel_hash(self):
        amt, flags = parse_amount("########")
        assert amt is None
        assert "masked_amount_excel_hash" in flags


class TestDateParsing:
    def test_formats(self):
        assert parse_date("01/12/2026")[0] == "2026-12-01"
        assert parse_date("06/12/26")[0] == "2026-12-06"
        assert parse_date("04-Dec-2026")[0] == "2026-12-04"
        assert parse_date("13DEC26")[0] == "2026-12-13"
        assert parse_date("08.12.2026")[0] == "2026-12-08"

    def test_relative_dates_use_anchor_not_send_date(self):
        anchor = date(2026, 12, 7)
        iso_today, flags_t = parse_date("today", anchor_date=anchor)
        iso_yest, flags_y = parse_date("yesterday", anchor_date=anchor)
        assert iso_today == "2026-12-07"
        assert iso_yest == "2026-12-06"
        assert "relative_date_resolved" in flags_t
        assert "relative_date_resolved" in flags_y

    def test_relative_without_anchor_flagged(self):
        iso, flags = parse_date("today", anchor_date=None)
        assert iso is None
        assert "relative_date_no_anchor" in flags


class TestNarrationAndBuilderMatcher:
    def test_narration_extraction(self):
        n1 = "INF/INFT/940557616987/SAROVANTA PROMOTERS AND BUILDERS/INV 988"
        assert clean_narration_to_builder_raw(n1) == "SAROVANTA PROMOTERS AND BUILDERS"
        assert extract_invoice_refs(n1) == ["INV 988"]

        n2 = "RTGS CR-DLTN0000694-VAISHORA PROJECTS LLP-SAMPLE YARDS-PLMVR52026120227010"
        assert clean_narration_to_builder_raw(n2) == "VAISHORA PROJECTS LLP"

        n3 = "BY CLG 775003 ULVARA HOMES PVT LTD"
        assert clean_narration_to_builder_raw(n3) == "ULVARA HOMES PVT LTD"

    def test_builder_matcher_spv_alias_and_unknown(self):
        matcher = BuilderMatcher()
        assert matcher.match("SAROVANTA PROMOTERS AND BUILDERS").canonical == "Sarovanta"
        assert matcher.match("BLUEQUARRY INFRATECH LLP").canonical == "Halcyra"
        assert matcher.match("OAKHOLLOW TOWNSHIP PVT LTD").canonical == "Navarelle"
        assert matcher.match("STONEWICK CONSTRUCTIO").canonical == "Yashmora"
        assert matcher.match("DUNMARROW VENTURES LLP").canonical == ""
        assert matcher.match("PELLORIN BUILDCON PVT LTD").canonical == ""
        # Ambiguity guard: Velmora Estates vs Velmora Interiors
        assert matcher.match("Velmora").canonical == ""
