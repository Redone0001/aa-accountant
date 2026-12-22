# AA Accountant

An installable Alliance Auth plugin for retained corporation wallet journals and named monthly profit-and-loss dashboards. It follows AA's menu, URL, permission, SSO, Django admin, migration, and Celery conventions. The implementation is original; the [AA example plugin](https://apps.allianceauth.org/apps/detail/aa-example-plugin) is the structural reference.

## Requirements

Version `0.1.6a1` is an integration prerelease. Use the Python and Django versions supported by your AA release.

| Tested Alliance Auth | Python range required by AA | Django |
| --- | --- | --- |
| 5.6.0 | 3.10–3.14 | 5.2 |
| 5.7.1 | 3.12–3.14 | 5.2 |
| [6.0.0a2](https://pypi.org/project/allianceauth/6.0.0a2/) | 3.12–3.15 | 6.1 |

- django-esi 10.x with a version compatible with your Python interpreter.
- A working AA EVE SSO setup, Celery worker, beat scheduler, and database.
- An authorized character in each corporation with Accountant, Junior Accountant, Director or CEO access. ESI remains the authority for wallet access.

For AA 6.0.0a2, check the database version before upgrading. AA requires `mysqlclient>=2.3` and [Django 6.1 requires MySQL 8.4+ or MariaDB 10.11+](https://docs.djangoproject.com/en/6.1/releases/6.1/#backwards-incompatible-changes-in-6-1) when using its MySQL backend.

## Install

Install in an existing AA test environment with its dependencies already installed. Select `allianceauth==6.0.0a2` explicitly when testing that alpha. An unpinned install can select a stable AA 5 release. Replace the branch name below with the tested commit SHA for a reproducible installation.

```sh
python -m pip install --no-deps "git+https://github.com/Redone0001/aa-accountant.git@codex/aa-v6-integration"
```

Add to your AA `settings/local.py`:

```python
from celery.schedules import crontab

INSTALLED_APPS += ["accountant"]

# Current partial month + six complete preceding UTC calendar months.
ACCOUNTANT_RETENTION_MONTHS = 6

# Daily at midnight, using your AA installation's Celery timezone.
CELERYBEAT_SCHEDULE["accountant_daily_sync"] = {
    "task": "accountant.tasks.sync_all",
    "schedule": crontab(minute=0, hour=0),
}
```

Add these scopes to the allowed scopes of your existing EVE developer application:

```text
esi-wallet.read_corporation_wallets.v1
esi-characters.read_corporation_roles.v1
```

Then run:

```sh
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py check
```

Restart your AA web services, Celery workers, and Celery beat using your deployment's service manager. Only run one beat scheduler. The menu entry and `/accountant/` routes are registered by AA hooks; no project URL changes are needed.

### Permissions and initial configuration

1. Grant readers `accountant.view_dashboard` through AA groups/states.
2. Grant trusted source administrators `accountant.manage_sources`. They can connect/replace tokens and queue imports for all connected corporations. They need `view_dashboard` too to see the menu.
3. Grant `accountant.export_journal` to users who may download history. Readers can export divisions used by their visible dashboards. Source administrators with this permission can export every division.
4. Open **Accountant → Wallet sources → Connect / reauthorize corporation** and choose an AA token or complete EVE SSO. A character is checked against its current corporation and roles. Repeat for every corporation. Tokens and refresh secrets stay in django-esi's token store.
5. In Django admin → **AA Accountant → Corporations**, rename divisions as desired or disable imports for unused divisions. All seven returned wallet divisions are enabled initially. Disabling import preserves already stored history until retention prunes it.
6. In **Dashboards**, create a named dashboard, choose the wallet divisions across any corporations, and select its default ISK unit. If allowed groups is empty, all users with `view_dashboard` may view it. Otherwise only those groups (and superusers) may view it. Staff status alone does not bypass this restriction.
7. Add reference type rules inline by selecting from the predefined list. Each option shows a readable name and its exact ESI identifier. The display name fills automatically and can be customized. Use their change link, or **Ref type rules**, to add reason rules. Staff configuration access uses Django's ordinary per-model admin permissions. Configuration administrators are trusted to choose the data and groups a dashboard exposes.

### Upgrading an existing test installation

For an AA 5 to 6 upgrade, apply all outstanding AA 5 migrations and back up the database before switching environments. Keep Accountant installed while running AA's full migration plan and integrity checks. Use the install command above in the target environment, then run the following commands.

```sh
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py check
```

Restart the AA web services and Celery workers after upgrading. Migration `0004_transaction_classification` adds transaction overrides and directional reporting settings. Version `0.1.6a1` needs no additional Accountant migration. Wallet divisions reference Accountant's own corporation records. Journals and exclusions store EVE IDs directly, and the token link still points to `esi.Token`. AA's change to EVE primary keys requires no remapping of these values.

## Reviewing transactions

Open a dashboard and select **Review transactions**. Filter by date, wallet division, direction, category, subcategory, recurrence, or search imported and reporting reasons, descriptions, reference types, and journal IDs. Use **Uncategorized** in the category filter to find entries with an unconfigured reference type or an unmatched reason in a split category.

Users with `accountant.export_journal` can view transactions on their visible dashboards. Grant `accountant.classify_transactions` to users who should review and edit transactions without needing CSV export access. Both roles also require `accountant.view_dashboard` and access to the selected dashboard.

On a transaction, select a category, pick a subcategory, or supply a corrected reporting reason for automatic matching. Selecting a subcategory assigns its parent category. Set **Recurrence** to override the rule for that entry, or use **Reset to automatic** to clear its corrections. Changes apply to the selected dashboard. The entry's amount determines whether it appears under revenue or expenses, and imported fields remain available in the wallet entry and raw CSV.

## Category rules

Rules are per dashboard, so the same journal can produce different reports without rewriting stored history.

Both the dashboard inline editor and the standalone rule editor provide all 162 supplied reference types. [The reference type catalog](accountant/ref_types.py) defines a display name for every allowed identifier, including readable acronym names such as **ESS escrow transfer**, **CSPA fee**, and **GM PLEX fee refund**. ESI's original identifier spellings are preserved. New rules must select an allowed value; existing custom identifiers remain editable after upgrading. Imported journal entries still accept future ESI types and follow the dashboard's unconfigured-type policy.

| Backend value | Display name | Mode | Split reasons |
| --- | --- | --- | --- |
| `bounty_prizes` | Bounty prizes | Separate row | No |
| `player_donation` | Contributions | Separate row | Yes |
| `corporation_account_withdrawal` | Payments | Separate row | Yes |
| `brokers_fee` | Market fees | Bundle into Other | No |
| `market_escrow` | Market escrow | Ignore | No |

For Contributions, add reason values such as `moon_rent` → **Moon rentals** and `corp_dues` → **Corporation dues**. Configure these under **Django admin → AA Accountant → Ref type rules → your rule → Reason rules**, with **Split reasons** enabled and **Mode** set to **Separate row**.

Each reason rule has a **Match type**:

| Match type | Rule text | Examples that match |
| --- | --- | --- |
| Exact (case-sensitive, default) | `Moon rent` | `Moon rent` |
| Exact (case-insensitive) | `Moon rent` | `Moon rent`, `MOON RENT`, `moon rent` |
| Contains (case-sensitive) | `rent` | `Moon rent for October`, `rent payment` |
| Contains (case-insensitive) | `goo` | `Alliance Goo`, `alliance goo October`, `ALLIANCE GOO` |

Enter the text or keyword without quotation marks. Contains is a literal substring match, not a regular expression or fuzzy spelling correction. Spaces and punctuation remain significant; case-insensitive matching ignores letter case only. The original journal reason is preserved in storage and CSV exports.

**The first matching rule wins:** lower **Order** values run first; ties use the older rule (lowest database ID). Put specific rules before broad keywords. An entry belongs to one reason category only, so overlapping rules cannot double-count it. Matching is scoped to that ref type and dashboard. An unmatched or empty reason is grouped into **Other reasons**. Human display names never participate in matching.

Reason rules with **identical display names** merge into one row within the same reference type and dashboard. For example, add `ABC` and `ZXY` as two **Contains (case-insensitive)** rules, both named **abc, ABC, ZXY**. Payments containing `abc`, `ABC` or `ZXY` contribute to that single row, including its monthly and corporation totals. A payment containing both keywords counts once. Display names must use identical spelling and capitalization. The earliest rule by Order and then database ID determines the merged row's position, even if that rule has no matching entries. Revenue and expenses remain separate, as do different reference types. The automatic **Other reasons** bucket stays separate from configured rules, even if a rule uses that display name.

In **Category settings**, choose a shared display mode and optionally override it under **Revenue mode** or **Expense mode**. For example, leave corporation withdrawals on **Separate row** for SRP expenses and choose **Hide (include in totals)** or **Ignore (exclude from totals)** for incoming withdrawals.

| Mode | Statement rows | Revenue, expense, and net totals |
| --- | --- | --- |
| Separate row | Category with reason rows if enabled | Included |
| Bundle into Other | Shared Other row | Included |
| Hide (include in totals) | Hidden | Included |
| Ignore (exclude from totals) | Hidden | Excluded |

Unknown ref types follow the dashboard's unconfigured mode, initially Other.

### Recurring and exceptional

Use the statement's **Recurrence** filter to show **Both**, **Recurring**, or **Exceptional**. The monthly figures, annual totals, and net profit/loss use the selected set of transactions.

Configured categories default to **Recurring**, with the same setting for revenue and expenses. Use **Revenue recurrence** or **Expense recurrence** to override one direction. Matched subcategories inherit the category's effective recurrence unless they have their own settings. For subcategories shared by several match rules, the first rule by order and ID sets recurrence. Unconfigured reference types and unmatched reasons in split categories default to **Exceptional**. A saved transaction-level recurrence takes precedence over these defaults.

Positive entries appear under revenue and negative entries under expenses. A category containing both signs appears in both sections, with separate totals. Zero or missing amounts do not contribute. Expand categories, then reason rows, to see each corporation's contribution across its selected divisions. Several divisions of one corporation merge into one corporation row. Expand all / Collapse all are keyboard accessible.

### Internal transfers

`corporation_account_withdrawal` entries whose first and second parties both equal the journal's corporation ID are always excluded. This covers the −30 B / +30 B division transfer in the supplied example, even when only one side's division is selected.

By default, that ref type is also excluded when both parties are corporations selected by the dashboard. Turn off **Exclude between selected corporations** to count those cross-corporation payments. External withdrawals and payments to characters still count. Transfers are classified by ref type and party IDs, never by coincidentally equal amounts. All raw entries remain available in CSV exports, including ignored categories and transfers. The export marks same-corporation transfers; cross-corporation exclusion depends on the dashboard configuration.

### Excluded characters and corporations (money storage)

In **Django admin → AA Accountant → Dashboards → your dashboard → Excluded entities**, add the character or corporation's **EVE entity ID**, choose its type, and optionally give it a readable name. These IDs do not need to belong to a connected wallet source or a character registered in AA. Staff administrators need the usual add/change/delete/view permissions for **Excluded entities** to manage this list.

Any journal entry with an excluded ID as **either `first_party_id` or `second_party_id`** contributes nothing to revenue, expenses, category/reason totals, corporation details, or net profit. This applies to **all reference types**, both incoming and outgoing amounts, and every selected division. Matching uses the numeric EVE ID; the type and display name describe the entity for administrators.

For example, sending 30.00 B ISK to a storage character in June and receiving it back in July contributes zero to both months' revenue and expenses. No matching counterpart or equal amount is required. Remove the exclusion to include those retained entries again; changing one dashboard's exclusions does not affect another dashboard.

Exclusions are reporting rules. Transactions are still imported and stored under the normal retention policy, and raw CSV exports still include them. The statement shows an excluded-entry count and a list of configured entities. Entity exclusions are checked before transfer and category rules, so each excluded entry is counted once.

## Time, precision, and retention

- Reports show January–December for a selected year, monthly totals, annual totals, and net profit/loss. Months outside retention or in the future show `—`. The current month is marked MTD. Totals reflect only retained, imported entries; an uninitialized or failed source is shown below the statement.
- UTC defines journal months and inclusive export dates. The daily schedule uses your AA installation's Celery timezone.
- Six months retention means **current partial month plus six whole preceding calendar months**. On July 15, January 1 remains and the preceding December is removed. On August 1, January is removed. Retention applies globally to stored journals, including disabled sources; raw exports also honor the cutoff before the next cleanup runs.
- Imports request all journal pages every time, then upsert by `(wallet division, ESI journal ID)`. The same ID in different divisions must be retained to preserve both sides of transfers. Retried/overlapping pulls do not duplicate transactions. A failed later page rolls back that division's import; already stored data is not lost. Sources show attempt time, successful sync time and a safe error message.
- The first pull is limited by ESI to **up to 30 days and at most 10,000 journal entries per division**. A busy division may therefore return only a few days, even after all pages are fetched ([ESI limit confirmation](https://github.com/esi/esi-issues/issues/1172)). The importer follows every `X-Pages` page and exports all retained local rows without a 10,000-row limit. Later imports preserve earlier rows until retention expires them, building longer history over time. Older entries already outside ESI's limits cannot be backfilled. The daily schedule should run frequently enough that fewer than 10,000 new entries arrive between successful imports.
- Money is decoded as Decimal before JSON can turn it into a float and stored with two decimal places. Reports aggregate Decimal values, and CSV exports retain full two-decimal ISK values. Display units affect presentation only. Amounts always show two decimal places, including trailing zeros: full ISK uses spaces (`10 000.00`), millions use `100.00 M. isk`, and billions use `8.00 B. isk` (default). Hover any amount for full ISK. Very small nonzero values show `<0.01` at the selected scale.
- ESI requests use a fixed compatibility date, contact user agent, 30-second timeout, and explicit pagination. Temporary connection, rate-limit and server failures retry through Celery with exponential backoff. Other corporations are dispatched independently. Revoked tokens, changed membership, or lost roles require reauthorization and do not erase history.

## Export and operations

**Export history** selects a corporation/division and optional inclusive UTC date range. Empty dates export all retained history. CSV includes transaction IDs, parties, reason, description, amount, balance, tax and context. It streams rows instead of holding the full export in memory. Untrusted formula-like text gets an apostrophe prefix for spreadsheet safety; monetary numbers are unaffected.

For an immediate synchronous import or retention cleanup in an AA shell:

```sh
python manage.py accountant_sync
python manage.py accountant_sync --corporation-id 123456789
python manage.py accountant_sync --prune-only
```

The daily `sync_all` task prunes history before dispatching corporation imports. Monitor Celery failures and Wallet sources. Back up the AA database as usual; deleting a source or division cascades its journal history. Reducing retention permanently removes older journal rows on the next cleanup.

## Development and verification

```sh
python -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/python manage.py check
.venv/bin/python manage.py makemigrations --check --dry-run
.venv/bin/pytest
.venv/bin/ruff check .
.venv/bin/python -m build --no-isolation
```

`manage.py` uses the included development settings and real AA apps with SQLite. Production uses your existing AA project's `manage.py`. On macOS, AA's MySQL driver may require MySQL client development libraries to install, even though local tests use SQLite. Tests mock ESI and the broker and never require real tokens. A live deployment still needs its own EVE SSO credentials and a role-bearing character for an end-to-end import.

For a fictional local preview, run `.venv/bin/python -m tests.preview`, then `.venv/bin/python manage.py runserver 127.0.0.1:8000`. The preview has no password or ESI credentials. Its local development session is saved to `output/preview-session.txt`; the optional Playwright check `node tests/browser-smoke.cjs` uses that session to exercise nested expansion, unit changes, and desktop/mobile layouts, and saves screenshots under `output/`. Install Playwright/Chromium in your Node environment to run that check. The preview script refuses to run with production settings.

Primary references: [AA URL hooks](https://allianceauth.readthedocs.io/en/latest/development/custom/url-hooks.html), [AA menu hooks](https://allianceauth.readthedocs.io/en/latest/development/custom/menu-hooks.html), [django-esi token flow](https://django-esi.readthedocs.io/en/latest/developer.html), [CCP ESI specification](https://esi.evetech.net/meta/openapi.json).
