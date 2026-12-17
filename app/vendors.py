"""Vendor lookup and reliability numbers, computed with SQL (exact, no LLM)."""

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

from sqlalchemy import text
from sqlalchemy.orm import Session

NAME_MATCH_THRESHOLD = 0.85
LEGAL_SUFFIXES = re.compile(r"\b(s\.?\s?a\.?(\s?de\s?c\.?\s?v\.?)?|s\.?\s?de\s?r\.?\s?l\.?(\s?de\s?c\.?\s?v\.?)?|inc|llc|ltda?)\.?$")


@dataclass
class VendorMatch:
    vendor_odoo_id: int
    vendor_name: str
    score: float  # 1.0 = same name after normalizing


@dataclass
class VendorStats:
    vendor_odoo_id: int
    vendor_name: str
    orders: int
    received: int
    on_time: int
    late: int
    avg_days_late: float | None  # only among late orders
    max_days_late: int | None
    open_overdue: int  # confirmed, not received, promised date already passed
    open_pending: int  # confirmed, not received, still within the promised date
    last_order: str | None

    @property
    def on_time_rate(self) -> float | None:
        return self.on_time / self.received if self.received else None


def normalize_name(name: str) -> str:
    """'Insumos Brújula, S.A. de C.V.' -> 'insumos brujula'"""
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    name = re.sub(r"[,]", " ", name)
    name = LEGAL_SUFFIXES.sub("", name.strip())
    return re.sub(r"[^a-z0-9]+", " ", name).strip()


def find_vendor(session: Session, name: str) -> VendorMatch | None:
    """Match a vendor name from a quote against the vendors in the synced history.

    Names are matched as text, not with embeddings: 'Aceros Polaris' and 'Metales Vértice'
    are close in meaning (both sell steel) but they are different companies.
    """
    target = normalize_name(name)
    best = None
    for vendor_id, vendor_name in session.execute(
        text("SELECT DISTINCT vendor_odoo_id, vendor_name FROM purchase_history")
    ):
        score = SequenceMatcher(None, target, normalize_name(vendor_name)).ratio()
        if best is None or score > best.score:
            best = VendorMatch(vendor_id, vendor_name, score)
    return best if best and best.score >= NAME_MATCH_THRESHOLD else None


STATS_SQL = text("""
    SELECT vendor_odoo_id,
           max(vendor_name) AS vendor_name,
           count(*) AS orders,
           count(*) FILTER (WHERE date_received IS NOT NULL) AS received,
           count(*) FILTER (WHERE days_late <= 0) AS on_time,
           count(*) FILTER (WHERE days_late > 0) AS late,
           avg(days_late) FILTER (WHERE days_late > 0) AS avg_days_late,
           max(days_late) FILTER (WHERE days_late > 0) AS max_days_late,
           count(*) FILTER (WHERE date_received IS NULL AND date_planned < now() AT TIME ZONE 'utc') AS open_overdue,
           count(*) FILTER (WHERE date_received IS NULL AND date_planned >= now() AT TIME ZONE 'utc') AS open_pending,
           to_char(max(date_order), 'YYYY-MM-DD') AS last_order
    FROM purchase_history
    WHERE state IN ('purchase', 'done') AND (CAST(:vendor_id AS integer) IS NULL OR vendor_odoo_id = :vendor_id)
    GROUP BY vendor_odoo_id
    ORDER BY vendor_name
""")


def vendor_stats(session: Session, vendor_odoo_id: int | None = None) -> list[VendorStats]:
    rows = session.execute(STATS_SQL, {"vendor_id": vendor_odoo_id}).mappings()
    return [
        VendorStats(**{**row, "avg_days_late": float(row["avg_days_late"]) if row["avg_days_late"] is not None else None})
        for row in rows
    ]


def describe_stats(s: VendorStats) -> str:
    """A short, exact summary in Spanish that can be shown to a person or given to the LLM."""
    rate = f"{s.on_time_rate:.0%}" if s.on_time_rate is not None else "sin entregas recibidas"
    parts = [
        f"{s.vendor_name}: {s.orders} órdenes confirmadas, {s.received} recibidas; "
        f"a tiempo {s.on_time} de {s.received} ({rate})"
    ]
    if s.late:
        parts.append(f"tarde {s.late} (promedio {s.avg_days_late:.1f} días, máximo {s.max_days_late})")
    if s.open_overdue:
        parts.append(f"{s.open_overdue} orden(es) vencida(s) sin recibir")
    if s.open_pending:
        parts.append(f"{s.open_pending} orden(es) en plazo, sin recibir")
    parts.append(f"última orden {s.last_order}")
    return "; ".join(parts) + "."
