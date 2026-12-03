# Premonition local operator

The operator wraps the existing v1/v2 commands. It does not change model fits,
qualification, issue timing, result evidence or the fixed review cohort. Run it
from the source checkout with the locked Python environment:

```text
python -B -m premonition_operator --workspace <private-directory> status
python -B -m premonition_operator --workspace <private-directory> status --ledger <native-ledger> --html <fresh-private-status.html>
```

All operational files must be outside every Git worktree. Parent traversal,
symlinks, Windows junctions and hardlinked files are rejected. Database and
sidecar paths receive the same checks before SQLite opens. Existing foreign
databases are preserved and rejected before any schema mutation. The generated status page is a
private receipt view, never a public site asset. There is no operator HTTP API.

Status reports current native source/runtime identities, the verified ledger
version/head/progress, consumed attempts, receipts, pause reason and next action.
A missing current quota observation is shown as missing; a saved balance is
never silently refreshed. Native ledger reads require a quiescent database with
no journal/WAL/SHM sidecars. Use a consistent native backup for an active ledger.

## Scoped collection

Prepare a request file containing the complete known required ID census. This
example uses fictional clubs and a historical demonstration window:

```json
{
  "version": 1,
  "source": "highlightly-direct-basic",
  "account_id": "fictional-account",
  "purpose": "due-results",
  "not_before_utc": "2026-12-03T11:00:00Z",
  "expires_at_utc": "2026-12-03T13:00:00Z",
  "parameters": {
    "leagueId": 33973,
    "season": 2026,
    "timezone": "Etc/UTC",
    "limit": 100,
    "offset": 100
  },
  "fixtures": [{
    "fixture_id": "2026-27:harbour-athletic:vale-city",
    "season": "2026-27",
    "home": "harbour-athletic",
    "away": "vale-city",
    "provider_fixture_id": 123,
    "role": "history"
  }],
  "reference_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
}
```

`purpose` is `due-results`, `complete-upcoming-slate` or
`measured-coverage-gap`; each fixture role is `history` or `target`. The source
and route are fixed to direct Basic, `https://soccer.highlightly.net/matches`,
league 33973, UTC and a known 100-row page. Unknown routes, repeated provider or
canonical identities and conflicting fixture identities fail before transport.
The reference hash identifies the independently reviewed source census. It does
not by itself qualify sporting facts or prove full-season coverage.

```text
python -B -m premonition_operator --workspace <private-directory> plan --request <request.json>
```

The returned `plan_id` hashes the entire request. Planning allocates no provider
attempt. Collection requires a separately approved private authorization:

```json
{
  "version": 1,
  "allowance_id": "fictional-allowance",
  "approved": true,
  "approved_by": "fictional-operator",
  "approved_at_utc": "2026-12-03T10:00:00Z",
  "workspace": "<absolute-private-directory>",
  "source": "highlightly-direct-basic",
  "account_id": "fictional-account",
  "account_plan": "free-basic",
  "plan_ids": ["<returned-plan-id>"],
  "valid_from_utc": "2026-12-03T11:00:00Z",
  "valid_until_utc": "2026-12-03T13:00:00Z",
  "max_attempts": 1,
  "reserve": 10,
  "budget_usd": 0,
  "quota_max_age_seconds": 3600
}
```

The operator records this allowance's immutable hash on first use and binds its
accounting to the exact workspace. The same authorization cannot be moved to a
new output directory to reset its allowance. Retain the workspace and its
accounting database across runs; local approval files are trusted operator
inputs, not signatures from a remote authority.

The quota file must contain `version: 1`, the same `account_id` and `source`,
integer `remaining` and `limit` (Basic limit 100), `observed_at_utc`,
`epoch_start_utc`, `reset_at_utc`, a nonempty actual account `reset_basis`, and
`observation_kind` (`user_dashboard_report` or
`independent_dashboard_observation`). The observation must fall in the current
epoch and be no older than the authorized bound (at most one hour). A policy
document is not evidence of an account balance.

```text
python -B -m premonition_operator --workspace <private-directory> collect --plan <plan-id> --authorization <authorization.json> --quota <quota.json> --credential-file <protected-dotenv>
```

The protected dotenv loader reads only
`PREMONITION_FC_HIGHLIGHTLY_API_KEY`, without executing shell syntax. The key is
never an argument, receipt field or browser asset. The request uses verified
TLS, an exact host/route, no redirects and no automatic retry. An account lock
covers reservation through transport. The attempt and `reserved`/`sent`
receipts commit before network I/O; any uncertain send remains consumed and
halts future collection pending reconciliation.

The response must contain every required provider ID without duplicates, the
expected Basic quota decrement and no credential echo. This is a delivery
check, not final factual qualification. Native qualification remains required
before registration/issue or result application. Response bytes and allowlisted
headers commit privately before export, so a failed export can resume without
another request:

```text
python -B -m premonition_operator --workspace <private-directory> resume --attempt <attempt-number> --output <fresh-private-directory>
```

Do not delete or copy a stopped accounting store to obtain another send. There
is deliberately no automatic command that resets an uncertain attempt.

## Native workflow

Use the native engine's actual arguments after `--`. All inference,
qualification and event transactions remain in that engine:

```text
python -B -m premonition_operator --workspace <private-directory> native --engine v2 --mode synthetic -- register --ledger <ledger> --draft <draft.json> --parent <events.json> --parent-sha256 <pin> --fixtures <fixtures.json> --history <history.json> --reference <reference.json> --clock <synthetic-time>
python -B -m premonition_operator --workspace <private-directory> native --engine v2 --mode synthetic -- export --ledger <ledger> --output <fresh-private-directory>
```

Supported v1 commands: `freeze`, `qualify`, `issue`, `settle`, `review`, `export`
and `display-reissue`. Supported v2 commands: `draft`, `register`, `issue`,
`settle`, `review`, `corrected-review` and `export`. Consult the native engine's
`--help` for each command's input flags. The wrapper does not implement a
parallel scoring or qualification system.

`qualify` writes a durable native decision ledger; it is treated as a mutation.
Fresh `--decisions` paths are supported. Both the main and decision ledger are
locked and reconciled for v1 operations that use both.

For real event mutations, first add `--prepare` to the wrapper command. It prints
the operation identity and input hashes without executing. Supply a separate
`--authority <approval.json>` when running the operation. That JSON contains
exactly `version: 1`, `approved: true`, nonempty `approved_by`, the printed
`operation_id`, the exact `workspace`, and `valid_from_utc`/`valid_until_utc`.
The native engine still enforces its own operational approval and source gates.
Real operations reject `--clock`; controlled time is synthetic only.

Successful operation IDs are idempotent. Saved output hashes are checked before
reporting replay success; altered or missing outputs require a new export path.
If the wrapper exits after a native commit, inspect status and stop any surviving
native process before using:

```text
python -B -m premonition_operator --workspace <private-directory> resume --operation <operation-id> --process-stopped
```

An advanced event head is retained as `reconcile-committed`; the wrapper will not
repeat that mutation. Inspect the native event and export it into a fresh
directory. If the event head and all pinned input/source bytes are unchanged,
explicit resume can repeat the failed native command. Real mutations still need
their currently valid scoped authority. A failed export is recovered by export
alone; registration or issue is not replayed to repair a display failure.

## Bounded scheduling

`schedule --config <schedule.json>` prepares a disabled one-shot worker. The
config contains exactly `version: 1`, `plan_id`, `not_before_utc`,
`latest_start_utc`, `authorization_file`, `quota_file`, `credential_file`,
`power_requirement: "workstation-awake"` and
`login_requirement: "interactive-user"`. The entire window must fall inside the
named request plan. Adding `--enable` requires valid scoped transport authority
and arms only this bounded local run; runtime quota and credential gates still
apply when it becomes due.

```text
python -B -m premonition_operator --workspace <private-directory> schedule --config <schedule.json> --task-xml <fresh-disabled-task.xml>
python -B -m premonition_operator --workspace <private-directory> tick
python -B -m premonition_operator --workspace <private-directory> disable
```

The XML contains the exact time trigger plus a logon trigger for missed-run
diagnosis, requires an interactive logged-in user, uses least privilege, rejects
battery operation and prevents overlapping task instances. It is globally
disabled and is never registered automatically. Source checkout and locked
interpreter paths are explicit. Task installation/activation is a separate
operational action; a prepared XML file is not an active collector.

Each `tick` checks the durable window, authorization, quota and allowance again,
runs at most once and exits. A missed window records `missed` without a late
request. A process restart during `running` records `stopped` and requires
inspection, without an automatic retry. Overlap receipts are durable. The host
must be awake with the intended user logged in; this is not an always-on server.

## Verification

```text
python -B -m unittest discover -s operator_tests -v
python -B -m unittest discover -s prospective_tests -v
python -B -m unittest discover -s cohort_v2_tests -v
```

Operator tests use fictional identities, isolated temporary accounting stores,
fake HTTP, an actual abrupt subprocess exit, concurrent workers, native synthetic
qualification/registration/issue/facts/export commands, output tampering and
after-commit interruption. They make zero provider requests. Native suites own
the scientific timing, fixed cohort closure and correction semantics.
