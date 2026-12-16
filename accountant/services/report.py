import calendar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, localcontext

from django.utils.timezone import now

from accountant.conf import retention_cutoff
from accountant.models import DisplayMode
from accountant.services.journal import REPORT_FIELDS, DashboardJournal

ZERO = Decimal("0")


@dataclass
class Row:
    key: str
    label: str
    amounts: list = field(default_factory=lambda: [ZERO] * 12)
    children: dict = field(default_factory=dict)

    @property
    def total(self):
        with localcontext() as ctx:
            ctx.prec = 50
            return sum(self.amounts, ZERO)

    def add(self, month, amount):
        self.amounts[month - 1] += amount


def build_report(dashboard, year, at=None, recurrence=""):
    at = at or now()
    cutoff = retention_cutoff(at)
    journal = DashboardJournal(dashboard)
    revenue, expenses = Row("revenue", "Revenue total"), Row("expenses", "Expenses total")
    start = datetime(year, 1, 1, tzinfo=timezone.utc)
    end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    entries = journal.entries(at).filter(date__gte=start, date__lt=end).values(*REPORT_FIELDS)
    excluded_transfers = excluded_entity_entries = ignored = hidden = 0
    with localcontext() as ctx:
        ctx.prec = 50
        for entry in entries.iterator(chunk_size=2000):
            classification = journal.classify(entry)
            if classification.exclusion == "entity":
                excluded_entity_entries += 1
                continue
            if classification.exclusion == "transfer":
                excluded_transfers += 1
                continue
            if recurrence and classification.recurrence != recurrence:
                continue
            if classification.mode == DisplayMode.IGNORE:
                ignored += 1
                continue
            amount = entry["amount"]
            if amount is None or amount == ZERO:
                continue
            section = revenue if amount > ZERO else expenses
            month = entry["date"].astimezone(timezone.utc).month
            section.add(month, amount)
            if classification.mode == DisplayMode.HIDDEN:
                hidden += 1
                continue
            other = classification.mode == DisplayMode.OTHER
            ref_key = "other" if other else classification.ref_type
            label = "Other" if other else classification.category_label
            key = f"{section.key}-{ref_key}"
            parent = section.children.setdefault(ref_key, Row(key, label))
            parent.add(month, amount)
            if classification.subcategory_label and not other:
                subcategory = classification.subcategory
                reason_key = str(subcategory.pk) if subcategory else "other"
                child_key = f"{key}-reason-{reason_key}"
                parent = parent.children.setdefault(
                    reason_key, Row(child_key, classification.subcategory_label)
                )
                parent.add(month, amount)
            corp_id = journal.corporation_id(entry)
            corp_key = str(corp_id)
            corp_row = parent.children.setdefault(
                corp_key, Row(f"{parent.key}-corp-{corp_id}", journal.corporations[corp_id])
            )
            corp_row.add(month, amount)

        profit = Row("profit", "Net profit / loss")
        profit.amounts = [a + b for a, b in zip(revenue.amounts, expenses.amounts)]

    def rule_order(item):
        key, row = item
        rule = journal.categories_by_type.get(key)
        return (99999 if key == "other" else rule.order if rule else 100, row.label)

    for section in (revenue, expenses):
        section.children = dict(sorted(section.children.items(), key=rule_order))
        for ref_key, row in section.children.items():
            rule = journal.categories_by_type.get(ref_key)
            if rule and rule.split_reasons:
                reason_order = {str(r.pk): (r.order, r.pk) for r in rule.reason_rules.all()}
                row.children = dict(
                    sorted(
                        row.children.items(),
                        key=lambda item: reason_order.get(item[0], (99999, 0)),
                    )
                )
            for child in row.children.values():
                child.children = dict(
                    sorted(child.children.items(), key=lambda item: item[1].label)
                )

    months = [
        {
            "label": calendar.month_abbr[month],
            "available": datetime(year, month, 1, tzinfo=timezone.utc) >= cutoff
            and datetime(year, month, 1, tzinfo=timezone.utc) <= at,
            "current": (year, month) == (at.year, at.month),
        }
        for month in range(1, 13)
    ]
    return {
        "revenue": revenue,
        "expenses": expenses,
        "profit": profit,
        "months": months,
        "divisions": list(journal.divisions.values()),
        "cutoff": cutoff,
        "excluded_transfers": excluded_transfers,
        "excluded_entity_entries": excluded_entity_entries,
        "excluded_entity_rules": journal.excluded_entities,
        "ignored": ignored,
        "hidden": hidden,
    }
