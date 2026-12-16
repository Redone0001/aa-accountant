from dataclasses import dataclass

from django.db.models import F, FilteredRelation, Q

from accountant.conf import retention_cutoff
from accountant.models import DisplayMode, JournalEntry, ReasonRule, Recurrence, RefTypeRule
from accountant.ref_types import ref_type_display_name

REPORT_FIELDS = (
    "division_id",
    "date",
    "ref_type",
    "reason",
    "amount",
    "first_party_id",
    "second_party_id",
    "assigned_category_id",
    "assigned_subcategory_id",
    "reporting_reason",
    "assigned_recurrence",
)


def is_internal_transfer(entry, corporation_id, selected_corps=(), exclude_between=True):
    if entry["ref_type"] != "corporation_account_withdrawal":
        return False
    first, second = entry["first_party_id"], entry["second_party_id"]
    return (first == second == corporation_id) or (
        exclude_between and first in selected_corps and second in selected_corps
    )


@dataclass(frozen=True)
class Classification:
    ref_type: str
    category: RefTypeRule | None
    subcategory: ReasonRule | None
    reason: str
    recurrence: Recurrence
    mode: DisplayMode
    exclusion: str = ""

    @property
    def category_label(self):
        return self.category.display_name if self.category else ref_type_display_name(self.ref_type)

    @property
    def subcategory_label(self):
        if self.subcategory:
            return self.subcategory.display_name
        if self.category and self.category.split_reasons:
            return "Other reasons"
        return ""

    @property
    def uncategorized(self):
        return self.category is None or (self.category.split_reasons and self.subcategory is None)

    @property
    def status(self):
        if self.exclusion == "entity":
            return "Excluded entity"
        if self.exclusion == "transfer":
            return "Internal transfer"
        return {
            DisplayMode.IGNORE: "Excluded from totals",
            DisplayMode.HIDDEN: "Hidden, included in totals",
            DisplayMode.OTHER: "Included in Other",
            DisplayMode.ROW: "Separate row",
        }[self.mode]


class DashboardJournal:
    def __init__(self, dashboard):
        self.dashboard = dashboard
        self.divisions = {d.pk: d for d in dashboard.divisions.select_related("corporation")}
        self.corporations = {
            d.corporation.corporation_id: d.corporation.name for d in self.divisions.values()
        }
        self.categories = {r.pk: r for r in dashboard.ref_rules.prefetch_related("reason_rules")}
        self.categories_by_type = {r.ref_type: r for r in self.categories.values()}
        self.excluded_entities = list(dashboard.excluded_entities.all())
        self.excluded_entity_ids = {rule.entity_id for rule in self.excluded_entities}

        self.subcategories = {}
        self.reason_groups = {}
        for category in self.categories.values():
            groups = {}
            for rule in category.reason_rules.all():
                # All match rules with the same label share the first rule's ID and settings.
                self.reason_groups[rule.pk] = groups.setdefault(rule.display_name, rule)
            if category.split_reasons:
                self.subcategories.update((rule.pk, rule) for rule in groups.values())

    def entries(self, at):
        return JournalEntry.objects.filter(
            division_id__in=self.divisions, date__gte=retention_cutoff(at), date__lt=at
        ).annotate(
            dashboard_override=FilteredRelation(
                "overrides", condition=Q(overrides__dashboard_id=self.dashboard.pk)
            ),
            assigned_category_id=F("dashboard_override__category_id"),
            assigned_subcategory_id=F("dashboard_override__subcategory_id"),
            reporting_reason=F("dashboard_override__reporting_reason"),
            assigned_recurrence=F("dashboard_override__recurrence"),
        )

    def corporation_id(self, entry):
        return self.divisions[entry["division_id"]].corporation.corporation_id

    def exclusion(self, entry):
        if (
            entry["first_party_id"] in self.excluded_entity_ids
            or entry["second_party_id"] in self.excluded_entity_ids
        ):
            return "entity"
        if is_internal_transfer(
            entry,
            self.corporation_id(entry),
            self.corporations,
            self.dashboard.exclude_between_selected_corporations,
        ):
            return "transfer"
        return ""

    def classify(self, entry):
        reason = entry["reporting_reason"] or entry["reason"]
        subcategory = self.reason_groups.get(entry["assigned_subcategory_id"])
        if subcategory and subcategory.pk not in self.subcategories:
            subcategory = None
        category = self.categories.get(entry["assigned_category_id"])
        if category is None:
            category = (
                self.categories[subcategory.ref_rule_id]
                if subcategory
                else self.categories_by_type.get(entry["ref_type"])
            )
        if category and category.split_reasons:
            if subcategory is None or subcategory.ref_rule_id != category.pk:
                match = next(
                    (rule for rule in category.reason_rules.all() if rule.matches(reason)), None
                )
                subcategory = self.reason_groups[match.pk] if match else None
        else:
            subcategory = None

        amount = entry["amount"]
        recurrence = entry["assigned_recurrence"]
        if not recurrence and subcategory:
            recurrence = subcategory.recurrence_for(amount)
        if not recurrence:
            if not category or (category.split_reasons and not subcategory):
                recurrence = Recurrence.EXCEPTIONAL
            else:
                recurrence = category.recurrence_for(amount) or Recurrence.RECURRING
        return Classification(
            ref_type=category.ref_type if category else entry["ref_type"],
            category=category,
            subcategory=subcategory,
            reason=reason,
            recurrence=Recurrence(recurrence),
            mode=DisplayMode(
                category.mode_for(amount) if category else self.dashboard.unconfigured_mode
            ),
            exclusion=self.exclusion(entry),
        )
