import csv
from datetime import datetime, time, timezone
from itertools import islice

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.timezone import now
from django.views.decorators.http import require_http_methods, require_POST
from esi.decorators import token_required
from esi.models import Token

from accountant.conf import retention_cutoff
from accountant.forms import ExportForm, ReportForm, TransactionFilterForm, TransactionOverrideForm
from accountant.models import (
    Corporation,
    Dashboard,
    JournalEntry,
    TransactionOverride,
    WalletDivision,
)
from accountant.services.esi import SCOPES, EsiError
from accountant.services.importer import authorize_corporation
from accountant.services.journal import REPORT_FIELDS, DashboardJournal, is_internal_transfer
from accountant.services.report import build_report
from accountant.tasks import sync_wallets

TRANSACTION_FIELDS = (*REPORT_FIELDS, "pk", "entry_id", "description", "balance")
TRANSACTIONS_PER_PAGE = 50


def can_review_transactions(user):
    return user.has_perm("accountant.export_journal") or user.has_perm(
        "accountant.classify_transactions"
    )


@login_required
@permission_required("accountant.view_dashboard", raise_exception=True)
def index(request):
    return render(
        request,
        "accountant/index.html",
        {
            "dashboards": Dashboard.visible_to(request.user).prefetch_related(
                "divisions__corporation"
            ),
        },
    )


@login_required
@permission_required("accountant.view_dashboard", raise_exception=True)
def dashboard(request, pk):
    board = get_object_or_404(Dashboard.visible_to(request.user), pk=pk)
    at = now()
    data = {"year": at.year, "unit": board.default_unit, **request.GET.dict()}
    form = ReportForm(data, dashboard=board)
    report = None
    year, unit = at.year, board.default_unit
    if form.is_valid():
        year, unit = form.cleaned_data["year"], form.cleaned_data["unit"]
        report = build_report(board, year, at, recurrence=form.cleaned_data["recurrence"])
    return render(
        request,
        "accountant/dashboard.html",
        {
            "dashboard": board,
            "form": form,
            "report": report,
            "year": year,
            "unit": unit,
            "can_review_transactions": can_review_transactions(request.user),
        },
    )


def journal_filters(entries, filters):
    if filters["division"]:
        entries = entries.filter(division_id=filters["division"])
    if filters["start"]:
        entries = entries.filter(
            date__gte=datetime.combine(filters["start"], time.min, timezone.utc)
        )
    if filters["end"]:
        entries = entries.filter(date__lte=datetime.combine(filters["end"], time.max, timezone.utc))
    if filters["direction"] == "revenue":
        entries = entries.filter(amount__gt=0)
    if filters["direction"] == "expense":
        entries = entries.filter(amount__lt=0)
    if query := filters["q"]:
        search = (
            Q(reason__icontains=query)
            | Q(reporting_reason__icontains=query)
            | Q(description__icontains=query)
            | Q(ref_type__icontains=query)
        )
        if query.isascii() and query.isdecimal() and len(query) <= 19:
            search |= Q(entry_id=int(query))
        entries = entries.filter(search)
    return entries


def matches_classification(classification, filters):
    category_id, subcategory_id = filters["category"], filters["subcategory"]
    if category_id == "uncategorized":
        if not classification.uncategorized:
            return False
    elif category_id and (
        not classification.category or str(classification.category.pk) != category_id
    ):
        return False
    if subcategory_id and (
        not classification.subcategory or classification.subcategory.pk != subcategory_id
    ):
        return False
    return not filters["recurrence"] or classification.recurrence == filters["recurrence"]


@login_required
@permission_required("accountant.view_dashboard", raise_exception=True)
def transactions(request, pk):
    board = get_object_or_404(Dashboard.visible_to(request.user), pk=pk)
    if not can_review_transactions(request.user):
        raise PermissionDenied
    journal = DashboardJournal(board)
    at = now()
    form = TransactionFilterForm(request.GET, journal=journal)
    items, page = [], 1
    if form.is_valid():
        filters = form.cleaned_data
        page = filters["page"] or 1
        start = (page - 1) * TRANSACTIONS_PER_PAGE
        stop = start + TRANSACTIONS_PER_PAGE + 1
        entries = (
            journal_filters(journal.entries(at), filters)
            .order_by("-date", "-entry_id", "-pk")
            .values(*TRANSACTION_FIELDS)
        )
        if any(filters[field] for field in ("category", "subcategory", "recurrence")):
            # Reason matching uses the same Python rules as the statement.
            classified = ((entry, journal.classify(entry)) for entry in entries.iterator())
            matching = (item for item in classified if matches_classification(item[1], filters))
            items = list(islice(matching, start, stop))
        else:
            items = [(entry, journal.classify(entry)) for entry in entries[start:stop]]
    return render(
        request,
        "accountant/transactions.html",
        {
            "dashboard": board,
            "form": form,
            "transactions": [
                (entry, classification, journal.divisions[entry["division_id"]])
                for entry, classification in items[:TRANSACTIONS_PER_PAGE]
            ],
            "page": page,
            "previous_page": page - 1,
            "next_page": page + 1 if len(items) > TRANSACTIONS_PER_PAGE else None,
            "cutoff": retention_cutoff(at),
        },
    )


@login_required
@permission_required("accountant.view_dashboard", raise_exception=True)
@require_http_methods(["GET", "HEAD", "POST"])
def transaction_detail(request, pk, entry_pk):
    board = get_object_or_404(Dashboard.visible_to(request.user), pk=pk)
    can_classify = request.user.has_perm("accountant.classify_transactions")
    if not can_review_transactions(request.user) or (request.method == "POST" and not can_classify):
        raise PermissionDenied
    journal = DashboardJournal(board)
    entry = get_object_or_404(journal.entries(now()).values(*TRANSACTION_FIELDS), pk=entry_pk)
    form = None
    if can_classify:
        assigned_subcategory = journal.reason_groups.get(entry["assigned_subcategory_id"])
        form = TransactionOverrideForm(
            request.POST if request.method == "POST" else None,
            journal=journal,
            initial={
                "category_id": entry["assigned_category_id"],
                "subcategory_id": assigned_subcategory.pk if assigned_subcategory else None,
                "reporting_reason": entry["reporting_reason"],
                "recurrence": entry["assigned_recurrence"],
            },
        )
        if request.method == "POST":
            reset = request.POST.get("action") == "reset"
            if reset or form.is_valid():
                if reset or not any(form.cleaned_data.values()):
                    TransactionOverride.objects.filter(dashboard=board, entry_id=entry_pk).delete()
                    messages.success(request, "Automatic classification restored.")
                else:
                    TransactionOverride.objects.update_or_create(
                        dashboard=board, entry_id=entry_pk, defaults=form.cleaned_data
                    )
                    messages.success(request, "Transaction classification saved.")
                return redirect(request.get_full_path())
    return render(
        request,
        "accountant/transaction_detail.html",
        {
            "dashboard": board,
            "entry": entry,
            "division": journal.divisions[entry["division_id"]],
            "classification": journal.classify(entry),
            "form": form,
            "has_override": any(
                entry[field]
                for field in (
                    "assigned_category_id",
                    "assigned_subcategory_id",
                    "reporting_reason",
                    "assigned_recurrence",
                )
            ),
        },
    )


def export_divisions(user):
    if user.has_perm("accountant.manage_sources"):
        return WalletDivision.objects.select_related("corporation").all()
    return (
        WalletDivision.objects.filter(dashboards__in=Dashboard.visible_to(user))
        .select_related("corporation")
        .distinct()
    )


class CsvBuffer:
    def write(self, value):
        return value


def safe_csv_text(value):
    """Keep reasons/descriptions from becoming formulas when opened in a spreadsheet."""
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


@login_required
@permission_required("accountant.export_journal", raise_exception=True)
def export(request):
    form = ExportForm(request.GET or None, divisions=export_divisions(request.user))
    if form.is_bound and form.is_valid():
        division = form.cleaned_data["division"]
        entries = JournalEntry.objects.filter(division=division, date__gte=retention_cutoff())
        start, end = form.cleaned_data["start"], form.cleaned_data["end"]
        if start:
            entries = entries.filter(date__gte=datetime.combine(start, time.min, timezone.utc))
        if end:
            entries = entries.filter(date__lte=datetime.combine(end, time.max, timezone.utc))

        fields = [
            "entry_id",
            "date",
            "ref_type",
            "amount",
            "balance",
            "reason",
            "description",
            "first_party_id",
            "second_party_id",
            "context_id",
            "context_id_type",
            "tax",
            "tax_receiver_id",
        ]

        def rows():
            writer = csv.writer(CsvBuffer())
            yield writer.writerow(
                [
                    "corporation_id",
                    "corporation_name",
                    "division",
                    *fields,
                    "same_corporation_transfer",
                ]
            )
            for entry in (
                entries.order_by("date", "entry_id").values(*fields).iterator(chunk_size=2000)
            ):
                values = []
                for field in fields:
                    value = entry[field]
                    if field == "date":
                        value = value.astimezone(timezone.utc).isoformat()
                    elif field in ("amount", "balance", "tax") and value is not None:
                        value = format(value, ".2f")
                    elif field in ("reason", "description", "context_id_type"):
                        value = safe_csv_text(value)
                    values.append(value)
                yield writer.writerow(
                    [
                        division.corporation.corporation_id,
                        safe_csv_text(division.corporation.name),
                        division.division,
                        *values,
                        is_internal_transfer(
                            entry, division.corporation.corporation_id, exclude_between=False
                        ),
                    ]
                )

        response = StreamingHttpResponse(rows(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = (
            f'attachment; filename="wallet-{division.corporation.corporation_id}'
            f'-{division.division}.csv"'
        )
        response["Cache-Control"] = "no-store"
        return response
    return render(request, "accountant/export.html", {"form": form, "cutoff": retention_cutoff()})


@login_required
@permission_required("accountant.manage_sources", raise_exception=True)
def sources(request):
    return render(
        request,
        "accountant/sources.html",
        {
            "corporations": Corporation.objects.prefetch_related("divisions"),
        },
    )


@login_required
@permission_required("accountant.manage_sources", raise_exception=True)
@token_required(scopes=SCOPES)
def connect(request, token):
    # token_required can refresh a separate instance while validating the selection.
    # Read the current credentials when checking ownership and scopes, including on callback.
    token = Token.objects.filter(pk=token.pk, user=request.user).require_scopes(SCOPES).first()
    if token is None:
        raise PermissionDenied
    # The SSO return is a GET. Present a CSRF-protected confirmation before saving a source.
    if request.method == "POST":
        try:
            corporation = authorize_corporation(token)
        except (EsiError, ValueError):
            messages.error(
                request,
                "Could not authorize this corporation. Check character roles and ESI availability.",
            )
        except Exception:
            messages.error(request, "Token validation failed. Try reauthorizing the character.")
        else:
            try:
                sync_wallets.delay(corporation.pk)
            except Exception:
                messages.warning(
                    request, "Corporation saved. Initial sync could not be queued; check Celery."
                )
            else:
                messages.success(request, f"{corporation.name} connected. Initial sync queued.")
        return redirect("accountant:sources")
    return render(
        request,
        "accountant/connect.html",
        {
            "character_name": token.character_name,
            "token_id": token.pk,
        },
    )


@login_required
@permission_required("accountant.manage_sources", raise_exception=True)
@require_POST
def sync(request, pk):
    corporation = get_object_or_404(Corporation, pk=pk, enabled=True)
    try:
        sync_wallets.delay(corporation.pk)
    except Exception:
        messages.error(request, "Could not queue synchronization. Check the Celery broker.")
    else:
        messages.success(request, f"Synchronization queued for {corporation.name}.")
    return redirect("accountant:sources")
