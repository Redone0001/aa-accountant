from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from accountant.models import Dashboard, DisplayMode, ReasonRule, Recurrence, RefTypeRule
from accountant.services.importer import save_page
from accountant.services.report import build_report
from tests.conftest import AT

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def report_time():
    with patch("accountant.views.now", return_value=AT):
        yield


@pytest.fixture
def categories(board):
    payments = RefTypeRule.objects.create(
        dashboard=board,
        ref_type="corporation_account_withdrawal",
        display_name="Payments",
        revenue_recurrence=Recurrence.EXCEPTIONAL,
        revenue_mode=DisplayMode.HIDDEN,
        split_reasons=True,
    )
    srp = ReasonRule.objects.create(ref_rule=payments, reason="srp", display_name="SRP")
    donations = RefTypeRule.objects.create(
        dashboard=board, ref_type="player_donation", display_name="Donations", split_reasons=True
    )
    moon = ReasonRule.objects.create(
        ref_rule=donations, reason="moon rent", display_name="Moon rentals"
    )
    return payments, srp, donations, moon


def test_recurrence_filters_and_directional_visibility(
    board, entry, categories, client, user, grant
):
    payments, srp, donations, moon = categories
    alias = ReasonRule.objects.create(
        ref_rule=payments,
        reason="reimbursement",
        display_name=srp.display_name,
        recurrence=Recurrence.EXCEPTIONAL,
    )
    entry(ref_type=payments.ref_type, reason=srp.reason, amount=100)
    entry(ref_type=payments.ref_type, reason=alias.reason, amount=-20)
    entry(ref_type=donations.ref_type, reason=moon.reason, amount=30)
    entry(ref_type=donations.ref_type, reason="mun rent", amount=10)
    entry(ref_type="future_esi_type", amount=5)

    both = build_report(board, 2026, AT)
    assert both["profit"].total == 125
    assert both["revenue"].total == 145
    assert both["revenue"].children["other"].total == 5
    assert payments.ref_type not in both["revenue"].children
    assert both["hidden"] == 1
    assert both["expenses"].children[payments.ref_type].children[str(srp.pk)].total == -20
    recurring = build_report(board, 2026, AT, recurrence=Recurrence.RECURRING)
    assert recurring["profit"].total == 10
    assert recurring["hidden"] == 0
    assert build_report(board, 2026, AT, recurrence=Recurrence.EXCEPTIONAL)["profit"].total == 115

    payments.revenue_mode = DisplayMode.IGNORE
    payments.save()
    moon.recurrence = Recurrence.EXCEPTIONAL
    moon.revenue_recurrence = Recurrence.RECURRING
    moon.save()
    entry(ref_type=donations.ref_type, reason=moon.reason, amount=-2)
    grant(user, "view_dashboard")
    client.force_login(user)
    statement = reverse("accountant:dashboard", args=[board.pk])
    exceptional = client.get(statement, {"recurrence": "exceptional"}).context["report"]
    assert exceptional["profit"].total == 13
    assert exceptional["ignored"] == 1
    assert exceptional["revenue"].children["other"].total == 5
    recurring = client.get(statement, {"recurrence": "recurring"}).context["report"]
    assert recurring["profit"].total == 10


def test_review_changes_only_the_selected_dashboard_and_survives_import(
    board, source, entry, categories, client, user, grant
):
    payments, srp, donations, moon = categories
    item = entry(reason="mun rent", amount=90)
    other_board = Dashboard.objects.create(name="Another statement")
    other_board.divisions.add(source)
    grant(user, "view_dashboard", "classify_transactions")
    client.force_login(user)
    detail = reverse("accountant:transaction_detail", args=[board.pk, item.pk])
    listing = reverse("accountant:transactions", args=[board.pk])

    preview = client.get(listing, {"category": "uncategorized", "q": "mun rent"})
    assert [row[0]["pk"] for row in preview.context["transactions"]] == [item.pk]
    invalid = client.post(detail, {"category_id": donations.pk, "subcategory_id": srp.pk})
    assert (
        "Choose a subcategory of the selected category."
        in invalid.context["form"].errors["subcategory_id"]
    )
    assert client.post(detail, {"reporting_reason": moon.reason}).status_code == 302
    assert client.get(detail).context["classification"].subcategory == moon
    assert (
        client.post(
            detail,
            {"subcategory_id": srp.pk, "recurrence": Recurrence.RECURRING},
        ).status_code
        == 302
    )
    selection = client.get(
        listing, {"category": payments.pk, "subcategory": srp.pk, "recurrence": "recurring"}
    )
    assert [row[0]["pk"] for row in selection.context["transactions"]] == [item.pk]
    assert client.get(detail).context["form"]["subcategory_id"].value() == srp.pk
    assert (
        client.post(
            detail,
            {"category_id": donations.pk, "reporting_reason": moon.reason},
        ).status_code
        == 302
    )
    save_page(
        source,
        [
            {
                "id": item.entry_id,
                "date": item.date,
                "ref_type": item.ref_type,
                "amount": "95",
                "reason": "moon rnt",
                "description": "ESI updated this entry",
            }
        ],
        cutoff=AT - timedelta(days=30),
    )
    item.refresh_from_db()
    assert item.reason == "moon rnt"
    report = build_report(board, 2026, AT)
    assert report["revenue"].children[donations.ref_type].children[str(moon.pk)].total == 95
    assert build_report(other_board, 2026, AT)["revenue"].children["other"].total == 95
    assert [
        row[0]["pk"] for row in client.get(listing, {"q": moon.reason}).context["transactions"]
    ] == [item.pk]
    assert client.post(detail, {"action": "reset"}).status_code == 302
    assert client.get(detail).context["classification"].uncategorized


def test_viewer_scope_export_access_and_csrf(board, second_source, entry, client, user, grant):
    item = entry(description="<script>alert(1)</script>")
    private_entry = entry(division=second_source)
    expired_entry = entry(date=AT - timedelta(days=250))
    listing = reverse("accountant:transactions", args=[board.pk])
    detail = reverse("accountant:transaction_detail", args=[board.pk, item.pk])
    assert client.get(listing).status_code == 302
    grant(user, "view_dashboard")
    client.force_login(user)
    assert client.get(listing).status_code == 403
    grant(user, "export_journal")
    assert client.get(listing).status_code == 200
    read_only = client.get(detail)
    assert read_only.status_code == 200
    assert read_only.context["form"] is None
    assert b"<script>alert(1)</script>" not in read_only.content
    assert client.post(detail, {"reporting_reason": "forged"}).status_code == 403
    grant(user, "classify_transactions")
    for outside in (private_entry, expired_entry):
        url = reverse("accountant:transaction_detail", args=[board.pk, outside.pk])
        assert client.get(url).status_code == 404
        assert client.post(url, {"reporting_reason": "forged"}).status_code == 404
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(user)
    assert csrf_client.post(detail, {"reporting_reason": "forged"}).status_code == 403
    board.allowed_groups.add(Group.objects.create(name="Restricted board"))
    assert client.get(listing).status_code == 404
    assert client.post(detail, {"reporting_reason": "forged"}).status_code == 404


def test_filtered_pagination_keeps_query_and_page_boundaries(board, entry, client, user, grant):
    grant(user, "view_dashboard", "classify_transactions")
    client.force_login(user)
    matches = [
        entry(reason="spelling repair", amount=1, date=AT - timedelta(days=1)) for _ in range(51)
    ]
    entry(reason="ignored expense", amount=-1)
    entry(reason="spelling repair", amount=1, date=AT - timedelta(days=2))
    listing = reverse("accountant:transactions", args=[board.pk])
    filters = {
        "q": "spelling repair",
        "start": "2026-07-14",
        "end": "2026-07-14",
        "direction": "revenue",
        "category": "uncategorized",
        "recurrence": "exceptional",
    }
    first = client.get(listing, filters)
    assert len(first.context["transactions"]) == 50
    assert first.context["next_page"] == 2
    assert b"page=2" in first.content
    second = client.get(listing, {**filters, "page": 2})
    assert [row[0]["pk"] for row in second.context["transactions"]] == [matches[0].pk]
    assert second.context["next_page"] is None


def test_reassignment_preserves_transfer_detection(
    board, source, entry, categories, client, user, grant
):
    payments, _, donations, moon = categories
    corporation_id = source.corporation.corporation_id
    transfer = entry(
        ref_type=payments.ref_type, first_party_id=corporation_id, second_party_id=corporation_id
    )
    ordinary = entry(first_party_id=corporation_id, second_party_id=corporation_id, amount=-10)
    grant(user, "view_dashboard", "classify_transactions")
    client.force_login(user)

    transfer_detail = reverse("accountant:transaction_detail", args=[board.pk, transfer.pk])
    assert client.post(transfer_detail, {"subcategory_id": moon.pk}).status_code == 302
    ordinary_detail = reverse("accountant:transaction_detail", args=[board.pk, ordinary.pk])
    assert client.post(ordinary_detail, {"category_id": payments.pk}).status_code == 302

    report = build_report(board, 2026, AT)
    assert report["excluded_transfers"] == 1
    assert report["revenue"].total == 0
    assert report["expenses"].children[payments.ref_type].total == -10
