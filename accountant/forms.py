from django import forms
from django.utils.timezone import now

from accountant.models import IskUnit, Recurrence, RefTypeRule
from accountant.ref_types import REF_TYPE_CHOICES, REF_TYPE_NAMES, ref_type_display_name


class RefTypeSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        option["attrs"]["data-display-name"] = ref_type_display_name(value) if value else ""
        return option


class RefTypeRuleForm(forms.ModelForm):
    ref_type = forms.ChoiceField(
        choices=[("", "Choose a reference type"), *REF_TYPE_CHOICES],
        widget=RefTypeSelect,
        label="Reference type",
    )
    display_name = forms.CharField(
        max_length=128,
        required=False,
        help_text="Defaults to the selected type's display name. You can customize it.",
    )

    class Meta:
        model = RefTypeRule
        fields = "__all__"

    class Media:
        js = ("accountant/admin-ref-types.js",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "recurrence" in self.fields:
            self.fields["recurrence"].choices = [("", "Recurring (default)"), *Recurrence.choices]
            for field in ("revenue_recurrence", "expense_recurrence"):
                self.fields[field].choices = [("", "Use category recurrence"), *Recurrence.choices]
        existing = self.instance.ref_type
        if self.instance.pk and existing not in REF_TYPE_NAMES:
            # Existing custom rules remain editable when upgrading from the text field.
            self.fields["ref_type"].choices = [
                *self.fields["ref_type"].choices,
                (existing, f"{ref_type_display_name(existing)} ({existing}) — existing value"),
            ]

    def clean_display_name(self):
        name = self.cleaned_data.get("display_name")
        ref_type = self.cleaned_data.get("ref_type", "")
        return name or ref_type_display_name(ref_type)


class ReportForm(forms.Form):
    year = forms.IntegerField(min_value=2003, max_value=2100)
    unit = forms.ChoiceField(choices=IskUnit.choices)
    recurrence = forms.ChoiceField(choices=[("", "Both"), *Recurrence.choices], required=False)

    def __init__(self, *args, dashboard, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial.update(year=now().year, unit=dashboard.default_unit)


class DateRangeForm(forms.Form):
    start = forms.DateField(
        required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
    )
    end = forms.DateField(
        required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
    )

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("start"), cleaned.get("end")
        if start and end and start > end:
            raise forms.ValidationError("Start date must be on or before the end date.")
        return cleaned


class ExportForm(DateRangeForm):
    field_order = ("division", "start", "end")
    division = forms.ModelChoiceField(queryset=None, label="Corporation / wallet division")

    def __init__(self, *args, divisions, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["division"].queryset = divisions


def subcategory_choices(journal):
    groups = {}
    for subcategory in journal.subcategories.values():
        groups.setdefault(subcategory.ref_rule_id, []).append(
            (subcategory.pk, subcategory.display_name)
        )
    return [(journal.categories[pk].display_name, options) for pk, options in groups.items()]


class TransactionFilterForm(DateRangeForm):
    field_order = (
        "q",
        "start",
        "end",
        "division",
        "direction",
        "category",
        "subcategory",
        "recurrence",
        "page",
    )
    q = forms.CharField(label="Search", max_length=255, required=False)
    division = forms.TypedChoiceField(coerce=int, empty_value=None, required=False)
    direction = forms.ChoiceField(
        choices=[("", "Both directions"), ("revenue", "Revenue"), ("expense", "Expenses")],
        required=False,
    )
    category = forms.ChoiceField(required=False)
    subcategory = forms.TypedChoiceField(coerce=int, empty_value=None, required=False)
    recurrence = forms.ChoiceField(choices=[("", "Both"), *Recurrence.choices], required=False)
    page = forms.IntegerField(
        min_value=1, max_value=1_000_000, required=False, widget=forms.HiddenInput
    )

    def __init__(self, *args, journal, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["q"].widget.attrs["placeholder"] = "Reason, description, type or ID"
        self.fields["division"].choices = [
            ("", "All divisions"),
            *((division.pk, str(division)) for division in journal.divisions.values()),
        ]
        self.fields["category"].choices = [
            ("", "All categories"),
            ("uncategorized", "Uncategorized"),
            *((category.pk, category.display_name) for category in journal.categories.values()),
        ]
        self.fields["subcategory"].choices = [
            ("", "All subcategories"),
            *subcategory_choices(journal),
        ]


class TransactionOverrideForm(forms.Form):
    category_id = forms.TypedChoiceField(
        label="Category", coerce=int, empty_value=None, required=False
    )
    subcategory_id = forms.TypedChoiceField(
        label="Subcategory",
        coerce=int,
        empty_value=None,
        required=False,
        help_text="Choosing a subcategory also assigns its parent category.",
    )
    reporting_reason = forms.CharField(
        required=False,
        strip=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Used for reason matching. Leave blank to use the imported reason.",
    )
    recurrence = forms.ChoiceField(
        choices=[("", "Use category rules"), *Recurrence.choices], required=False
    )

    def __init__(self, *args, journal, **kwargs):
        super().__init__(*args, **kwargs)
        self.journal = journal
        self.fields["category_id"].choices = [
            ("", "Use imported reference type"),
            *((category.pk, category.display_name) for category in journal.categories.values()),
        ]
        self.fields["subcategory_id"].choices = [
            ("", "Match by reason"),
            *subcategory_choices(journal),
        ]

    def clean(self):
        cleaned = super().clean()
        category_id, subcategory_id = cleaned.get("category_id"), cleaned.get("subcategory_id")
        if category_id and subcategory_id:
            if self.journal.subcategories[subcategory_id].ref_rule_id != category_id:
                self.add_error("subcategory_id", "Choose a subcategory of the selected category.")
        return cleaned
