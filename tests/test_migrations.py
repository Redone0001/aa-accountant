from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from esi.models import Token

from accountant.models import Dashboard, JournalEntry, ReasonRule
from accountant.services.report import build_report
from tests.conftest import AT


@pytest.mark.django_db(transaction=True)
def test_original_wallet_history_and_token_link_survive_upgrade():
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes("accountant")
    old = executor.migrate([("accountant", "0001_initial")]).apps
    try:
        token = old.get_model("esi", "Token").objects.create(
            character_id=90000001, character_name="Pilot", character_owner_hash="test"
        )
        corp = old.get_model("accountant", "Corporation").objects.create(
            pk=42, corporation_id=98000001, name="Original", token=token
        )
        division = old.get_model("accountant", "WalletDivision").objects.create(
            corporation=corp, division=2
        )
        board = old.get_model("accountant", "Dashboard").objects.create(name="History")
        board.divisions.add(division)
        rule = old.get_model("accountant", "RefTypeRule").objects.create(
            dashboard=board, ref_type="player_donation", display_name="Income", split_reasons=True
        )
        reason = old.get_model("accountant", "ReasonRule").objects.create(
            ref_rule=rule, reason="Rent", display_name="Rent"
        )
        entry = old.get_model("accountant", "JournalEntry").objects.create(
            division=division,
            entry_id=10000000001,
            date=AT - timedelta(days=1),
            ref_type=rule.ref_type,
            reason=reason.reason,
            amount=Decimal("1234.56"),
            first_party_id=token.character_id,
            second_party_id=corp.corporation_id,
        )
    finally:
        MigrationExecutor(connection).migrate(latest)

    dashboard = Dashboard.objects.get(pk=board.pk)
    wallet = dashboard.divisions.get(pk=division.pk)
    assert wallet.corporation_id == 42
    assert wallet.corporation.corporation_id == 98000001
    assert wallet.corporation.token.character_id == 90000001
    assert ReasonRule.objects.get(pk=reason.pk).match_type == ReasonRule.MatchType.EXACT
    revenue = build_report(dashboard, AT.year, AT)["revenue"]
    row = revenue.children[rule.ref_type].children[str(reason.pk)]
    assert row.children["98000001"].total == Decimal("1234.56")

    Token.objects.get(pk=token.pk).delete()
    wallet.corporation.refresh_from_db()
    assert wallet.corporation.token is None
    retained = JournalEntry.objects.get(pk=entry.pk, division=wallet, entry_id=entry.entry_id)
    assert (retained.first_party_id, retained.second_party_id) == (90000001, 98000001)
