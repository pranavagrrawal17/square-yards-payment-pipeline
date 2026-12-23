"""Data models for extracted payment receipts, exclusions, and run telemetry."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class PaymentRecord:
    record_id: str
    source_test: str
    source_file: str
    page: int
    value_date: Optional[str]  # ISO YYYY-MM-DD or None
    builder_raw: str
    builder_canonical: str
    amount: Optional[Decimal]  # 2dp Decimal or None
    currency: str
    direction: str  # "credit" | "debit" | "unknown"
    receiving_account: str
    bank_reference: str
    invoice_refs: list[str] = field(default_factory=list)
    status: str = "review"  # "accepted" | "review" | "rejected"
    flags: list[str] = field(default_factory=list)
    extraction_method: str = ""
    confidence: float = 0.0
    processed_at: str = field(default_factory=utc_now_iso)

    # Audit & reconciliation fields (not in base payment sheet unless Review/Excluded)
    raw_text: str = ""
    running_balance: Optional[Decimal] = None
    balance_is_dr: bool = False  # True for overdraft Dr balances (e.g., Dubai AED stmt)
    stated_direction_col: str = ""  # "debit" | "credit" | ""
    crop_path: str = ""
    notes: str = ""
    provenance: list[str] = field(default_factory=list)
    exclusion_reason: str = ""
    bbox: Optional[tuple[float, float, float, float]] = None  # normalized 0..1 (x0,y0,x1,y1)
    is_split_allocation: bool = False
    stated_total_ref: Optional[str] = None
    doc_priority: int = 10  # Higher wins on supersession (e.g. Test 20 = 30 > Test 10 = 10)
    is_statement_source: bool = False

    def add_flag(self, flag: str) -> None:
        if flag and flag not in self.flags:
            self.flags.append(flag)

    def add_provenance(self, entry: str) -> None:
        if entry and entry not in self.provenance:
            self.provenance.append(entry)

    def to_payment_dict(self) -> dict[str, str]:
        return {
            "record_id": self.record_id,
            "source_test": self.source_test,
            "source_file": self.source_file,
            "page": str(self.page),
            "value_date": self.value_date or "",
            "builder_raw": self.builder_raw,
            "builder_canonical": self.builder_canonical,
            "amount": f"{self.amount:.2f}" if self.amount is not None else "",
            "currency": self.currency,
            "direction": self.direction,
            "receiving_account": self.receiving_account,
            "bank_reference": self.bank_reference,
            "invoice_refs": "; ".join(self.invoice_refs),
            "status": self.status,
            "flags": "; ".join(self.flags),
            "extraction_method": self.extraction_method,
            "confidence": f"{self.confidence:.3f}",
            "processed_at": self.processed_at,
        }

    def to_review_dict(self) -> dict[str, str]:
        d = self.to_payment_dict()
        d["crop_path"] = self.crop_path
        d["notes"] = self.notes
        d["provenance"] = "; ".join(self.provenance)
        return d

    def to_excluded_dict(self) -> dict[str, str]:
        return {
            "record_id": self.record_id,
            "source_test": self.source_test,
            "source_file": self.source_file,
            "page": str(self.page),
            "value_date": self.value_date or "",
            "builder_raw": self.builder_raw,
            "builder_canonical": self.builder_canonical,
            "amount": f"{self.amount:.2f}" if self.amount is not None else "",
            "currency": self.currency,
            "direction": self.direction,
            "receiving_account": self.receiving_account,
            "bank_reference": self.bank_reference,
            "invoice_refs": "; ".join(self.invoice_refs),
            "status": "rejected",
            "reason": self.exclusion_reason or "; ".join(self.flags),
            "flags": "; ".join(self.flags),
            "extraction_method": self.extraction_method,
            "raw_text": self.raw_text[:400],
            "processed_at": self.processed_at,
        }


@dataclass
class AuditEvent:
    timestamp: str
    event_type: str
    source_test: str
    source_file: str
    details: str
