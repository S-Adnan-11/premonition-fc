"""Read-only selected-model display over independently anchored native v2 exports."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
import re

from premonition_fc.storage import object_digest
from prospective_trial.contracts import LONDON, identity, instant, season_date
from prospective_v2.protocol import IDENTITY, MODELS, RULES, RULES_SHA256, VERSION
from prospective_v2.workflow import _authority, _provenance, metadata, parent_record

from display import BuildError, digest, object_fields, read_json
from issued import NAMES
from preview import MODEL, marks_for, validate_forecast, validate_score
from render import ORDER

EVENT_FIELDS = ("seq", "key", "kind", "payload", "previous_hash", "event_hash")
RESULT_FIELDS = ("fixture_id", "season", "home", "away", "status", "home_goals", "away_goals",
                 "played_date", "available_at_utc", "basis")
STATUSES = {"scheduled", "postponed", "unresolved", "suspended", "abandoned", "cancelled", "awarded", "completed"}


def _input(path, pin):
    raw = Path(path).absolute()
    if ".." in raw.parts:
        raise BuildError("Parent traversal is prohibited in cohort inputs")
    for part in (raw, *raw.parents):
        if part.is_symlink() or part.is_junction():
            raise BuildError("Cohort inputs must not traverse aliases")
        if (part/".git").exists():
            raise BuildError("Cohort exports belong outside Git worktrees")
    if not raw.is_file() or raw.stat().st_nlink != 1:
        raise BuildError("Use a separate retained cohort export file")
    if not isinstance(pin, str) or re.fullmatch(r"[0-9a-f]{64}", pin) is None or digest(raw) != pin:
        raise BuildError("Cohort input differs from its independently retained pin")
    return raw.resolve()


def _chain(path):
    events = read_json(path)
    if not isinstance(events, list) or not events:
        raise BuildError("A native cohort export must contain its complete event chain")
    previous, seen = "0" * 64, set()
    for seq, event in enumerate(events, 1):
        object_fields(event, EVENT_FIELDS, "cohort event")
        envelope = {k: v for k, v in event.items() if k != "event_hash"}
        if type(event["seq"]) is not int or event["seq"] != seq or event["previous_hash"] != previous or object_digest(envelope) != event["event_hash"] or not isinstance(event["key"], str) or event["key"] in seen:
            raise BuildError("Native cohort event chain failed")
        previous = event["event_hash"]
        seen.add(event["key"])
    metadata(events)  # Preserve the native rules, executable, runtime and numerical-fit checks.
    return events


def _team(value, mode):
    name = NAMES.get(value, value.replace("-", " ").title())
    return {"id": value, "name": "Fictional " + name if mode == "synthetic" else name}


def _score(result):
    return {k: result[k] for k in ("home_goals", "away_goals")} if result["status"] == "completed" else None


def _status(result):
    status = result["status"]
    return "cancelled" if status == "awarded" else "unresolved" if status == "abandoned" else status


def _fact(fact, fixture, issued_at, mode, observed, reviewed):
    object_fields(fact, ("result", "document", "reviewed_by", "reviewed_at_utc", "supersedes", "correction_reason", "fact_sha256"), "native fact")
    if object_digest({k: v for k, v in fact.items() if k != "fact_sha256"}) != fact["fact_sha256"]:
        raise BuildError("Native factual identity changed")
    result = fact["result"]
    object_fields(result, RESULT_FIELDS, "native result")
    key = identity(result)
    if any(result[k] != fixture[k] for k in ("fixture_id", "season", "home", "away")) or result["status"] not in STATUSES:
        raise BuildError("Factual identity or disposition differs from the original issue")
    doc = fact["document"]
    object_fields(doc, ("path", "sha256", "url", "authority", "observed_at_utc", "precision"), "native factual document")
    _authority(doc["url"], mode, doc["authority"])
    if doc["authority"] not in RULES["source_policy"]["authorities"] or not isinstance(doc["sha256"], str) or re.fullmatch(r"[0-9a-f]{64}", doc["sha256"]) is None or not isinstance(doc["precision"], str) or not doc["precision"].strip():
        raise BuildError("Native factual evidence identity is missing")
    if not isinstance(fact["reviewed_by"], str) or not fact["reviewed_by"].strip() or not instant(doc["observed_at_utc"]) <= instant(fact["reviewed_at_utc"]) <= reviewed or instant(doc["observed_at_utc"]) > observed:
        raise BuildError("Native factual observation and verification dates disagree")
    status = result["status"]
    if status == "completed":
        validate_score(_score(result))
        day = date.fromisoformat(result["played_date"])
        season_date(result["season"], day)
        available = instant(result["available_at_utc"])
        if day.isoformat() != result["played_date"] or result["basis"] not in ("sporting_completion", "official_replay") or not issued_at < available <= instant(doc["observed_at_utc"]) or not issued_at.astimezone(LONDON).date() <= day <= available.astimezone(LONDON).date():
            raise BuildError("Native sporting score/date availability is inconsistent")
    else:
        if any(result[k] is not None for k in ("home_goals", "away_goals", "played_date", "available_at_utc")):
            raise BuildError("Pending and void facts must not contain sporting scores")
        expected = "official_cancellation" if status == "cancelled" else "administrative_award" if status == "awarded" else "awaiting_review"
        if result["basis"] != expected:
            raise BuildError("Exceptional native fact basis differs")
    if status in ("completed", "cancelled", "awarded") and instant(doc["observed_at_utc"]) < issued_at:
        raise BuildError("Final evidence predates the original issue")
    return key


def verified_cohort(record_path, record_sha256, parent_path, parent_sha256,
                    original_path, original_sha256):
    """Project complete saved slates without opening a ledger, fitting or forecasting.

    `original` is the independently retained export ending at the last issue.
    Later facts may append to that exact prefix. A new issue needs a newly
    retained original checkpoint; rehashing a changed latest export is not proof.
    """
    try:
        record = _input(record_path, record_sha256)
        original = _input(original_path, original_sha256)
        parent = _input(parent_path, parent_sha256)
        if len({record, original, parent}) != 3:
            raise BuildError("Retain the latest, original issuance and parent exports separately")
        events, anchor = _chain(record), _chain(original)
        if anchor[-1]["kind"] != "issue" or len(events) < len(anchor) or events[:len(anchor)] != anchor:
            raise BuildError("Latest cohort export differs from its original issuance checkpoint")
        if any(e["kind"] == "issue" for e in events[len(anchor):]):
            raise BuildError("A later issue needs an independently retained original export")
        parent_events, parent_meta = parent_record(parent, parent_sha256)
        meta = metadata(events)
        if meta["state"] != "active" or meta["mode"] not in ("real", "synthetic") or meta["mode"] != parent_meta["mode"] or meta["parent"] != _provenance(parent_events, parent_meta, parent_sha256) or meta["fit"] != parent_meta["fit"] or meta["eligible_history"] != parent_meta["eligible_history"] or meta["source_id"] != parent_meta["source_id"]:
            raise BuildError("Native cohort registration differs from its original frozen parent")
        registered = instant(meta["registered_at_utc"])
        if not instant(parent_meta["frozen_at_utc"]) < registered or instant(meta["prepared_at_utc"]) > registered:
            raise BuildError("Native registration chronology differs")
        excluded = {r["fixture_id"] for event in parent_events if event["kind"] == "issue" for r in event["payload"]["fixtures"]}
        if sorted(excluded) != meta["excluded_v1_fixture_ids"]:
            raise BuildError("Native cohort excludes different original v1 fixtures")
        slates, fixtures, latest, latest_events, corrections = [], {}, {}, {}, {}
        references, last_observed = [], registered
        for event in events:
            payload = event["payload"]
            if event["kind"] == "issue":
                issued = instant(payload["issued_at_utc"])
                cutoff = instant(payload["data_cutoff_at_utc"])
                if payload["fit_sha256"] != parent_meta["fit_sha256"] or not registered < cutoff <= issued or cutoff.astimezone(LONDON).date().isoformat() != payload["shared_london_cutoff_date"] or cutoff.astimezone(LONDON).date() != issued.astimezone(LONDON).date():
                    raise BuildError("Native original issue fit or shared cutoff differs")
                year, start = payload["slate_id"].split(":")
                start = date.fromisoformat(start)
                if start.weekday() != 1 or event["key"] != "issue:" + payload["slate_id"] or any(s["id"] == payload["slate_id"] for s in slates):
                    raise BuildError("Duplicate or invalid native Tuesday-Monday slate")
                reference = payload["qualification"]["reference"]
                counts = payload["qualification"]["counts"]
                expected_rows = [r for r in reference["fixtures"] if r.get("slate_id") == payload["slate_id"] and r["status"] != "completed"]
                expected = {identity(r): r for r in expected_rows}
                rows = payload["fixtures"]
                if not rows or len(expected) != len(expected_rows) or counts["slate_id"] != payload["slate_id"] or counts["fixture_count"] != len(rows) or len({identity(r) for r in rows}) != len(rows) or {identity(r) for r in rows} != set(expected):
                    raise BuildError("Native full-slate fixture census differs")
                if not slates and (payload["slate_id"] != meta["first_slate_id"] or sorted(expected) != meta["first_fixture_ids"] or registered.astimezone(LONDON).date() != issued.astimezone(LONDON).date()):
                    raise BuildError("First native slate differs from its registration")
                pairs = {}
                for prediction in payload["forecasts"]:
                    key = (identity(prediction), prediction["model"])
                    if key in pairs or key[0] not in expected or key[1] not in MODELS:
                        raise BuildError("Duplicate or unknown saved forecast pair")
                    fixture = next(r for r in rows if r["fixture_id"] == key[0])
                    if any(prediction[k] != fixture[k] for k in ("fixture_id", "season", "home", "away", "played_date")) or prediction["issue_date_london"] != payload["shared_london_cutoff_date"] or prediction["probability_order"] != ["H", "D", "A"] or prediction["top_three_certified"] is not True or len(prediction["probabilities"]) != 3:
                        raise BuildError("Saved forecast identity, order or ranking certification differs")
                    forecast = {"probabilities": dict(zip(ORDER, prediction["probabilities"])), "scorelines": deepcopy(prediction["scorelines"])}
                    validate_forecast(forecast)
                    pairs[key] = forecast
                if set(pairs) != {(key, model) for key in expected for model in MODELS}:
                    raise BuildError("Every native fixture needs its original complete forecast pair")
                matches = []
                for row in rows:
                    key = identity(row)
                    scheduled = instant(row["kickoff_at_utc"])
                    if key in fixtures or key in excluded or row["season"] != year or row["status"] != "scheduled" or expected[key]["status"] != "scheduled" or any(row[k] != expected[key][k] for k in ("season", "home", "away")) or scheduled != instant(expected[key]["kickoff_at_utc"]) or not issued < scheduled or instant(row["verified_at_utc"]) > cutoff or not start <= scheduled.astimezone(LONDON).date() <= start + timedelta(days=6):
                        raise BuildError("Original native scheduled fixture differs")
                    fixtures[key] = (row, payload)
                    corrections[key] = []
                    matches.append({"fixture_id": key, "home": _team(row["home"], meta["mode"]), "away": _team(row["away"], meta["mode"]),
                        "issued_at_utc": payload["issued_at_utc"], "kickoff_at_utc": row["kickoff_at_utc"], "original_kickoff_at_utc": row["kickoff_at_utc"],
                        "schedule_checked_at_utc": row["verified_at_utc"], "cutoff": payload["shared_london_cutoff_date"], "cutoff_at_utc": payload["data_cutoff_at_utc"],
                        "status": "scheduled", "actual_full_time": None, "forecast": pairs[(key, MODEL)], "marks": None, "corrections": corrections[key]})
                slates.append({"id": payload["slate_id"], "season": year, "start": start.isoformat(), "end": (start + timedelta(days=6)).isoformat(),
                    "kind": "issued" if meta["mode"] == "real" else "preview", "competition": "Premier League" if meta["mode"] == "real" else "Fictional League",
                    "model": "Team-strength Poisson", "matches": matches, "published": None})
                references.append(reference)
            elif event["kind"] == "facts":
                observed, reviewed = instant(payload["observed_at_utc"]), instant(payload["reviewed_at_utc"])
                if not last_observed <= observed <= reviewed <= instant(payload["recorded_at_utc"]) or re.fullmatch(r"[0-9a-f]{64}", payload["snapshot_sha256"]) is None or event["key"] != "facts:" + payload["snapshot_sha256"]:
                    raise BuildError("Native fact event chronology or identity differs")
                last_observed = observed
                rows = payload["facts"]
                source = payload["source_snapshot"]
                if source["schema_version"] != IDENTITY + ".facts" or type(source["protocol_version"]) is not int or source["protocol_version"] != VERSION or source["rules_sha256"] != RULES_SHA256 or source["mode"] != meta["mode"] or source["source_id"] != meta["source_id"] or source["observed_at_utc"] != payload["observed_at_utc"] or source["reviewed_at_utc"] != payload["reviewed_at_utc"]:
                    raise BuildError("Native fact source envelope differs")
                updates = {identity(r): r for r in source["updates"]}
                if len(updates) != len(source["updates"]) or set(updates) != set(fixtures) or len(rows) != len(fixtures):
                    raise BuildError("Native factual census must cover every issued identity")
                seen, changes = set(), []
                for fact in rows:
                    key = fact["result"]["fixture_id"]
                    if key in seen or key not in fixtures:
                        raise BuildError("Duplicate or unknown native fact")
                    fixture, issue = fixtures[key]
                    _fact(fact, fixture, instant(issue["issued_at_utc"]), meta["mode"], observed, reviewed)
                    result = {k: updates[key][k] for k in RESULT_FIELDS}
                    if result != fact["result"]:
                        raise BuildError("Native accepted fact differs from its factual snapshot")
                    old = latest.get(key)
                    changed = old is not None and old["result"] != result
                    if old is None or changed:
                        update = updates[key]
                        if fact["document"] != source["documents"][update["document"]] or fact["reviewed_by"] != source["reviewed_by"] or fact["reviewed_at_utc"] != source["reviewed_at_utc"] or fact["supersedes"] != update["supersedes"] or fact["correction_reason"] != update["correction_reason"]:
                            raise BuildError("Native fact verification does not match the accepted snapshot")
                    if changed:
                        if fact["supersedes"] != old["fact_sha256"] or not isinstance(fact["correction_reason"], str) or not fact["correction_reason"].strip():
                            raise BuildError("Native correction parent or attribution differs")
                        changes.append({"fixture_id": key, "before": old["result"], "after": result, "parent_fact_sha256": old["fact_sha256"], "reason": fact["correction_reason"]})
                        corrections[key].append({"at": fact["reviewed_at_utc"], "reason": fact["correction_reason"], "before": _score(old["result"]), "after": _score(result), "before_status": old["result"]["status"], "after_status": result["status"]})
                    elif old is not None and fact != old:
                        raise BuildError("Unchanged native facts must retain their original identity")
                    elif old is None and (fact["supersedes"] is not None or fact["correction_reason"] is not None):
                        raise BuildError("An initial native fact cannot invent a correction parent")
                    latest[key], latest_events[key] = fact, payload
                    seen.add(key)
                if sorted(changes, key=lambda x: x["fixture_id"]) != sorted(payload["changes"], key=lambda x: x["fixture_id"]):
                    raise BuildError("Native append-only correction trail differs")
        for slate in slates:
            for match in slate["matches"]:
                key = match["fixture_id"]
                if key in latest:
                    fact, event = latest[key], latest_events[key]
                    result = fact["result"]
                    match.update(status=_status(result), actual_full_time=_score(result),
                        result_verified_at_utc=fact["reviewed_at_utc"], result_reviewed_at_utc=event["reviewed_at_utc"], result_observed_as_of_utc=event["observed_at_utc"])
                    if result["status"] in ("awarded", "abandoned"):
                        match["status_label"] = "Administrative award · void" if result["status"] == "awarded" else "Abandoned · under review"
                    if match["actual_full_time"] is not None:
                        match["played_date_london"] = result["played_date"]
                        match["marks"] = marks_for(match["forecast"], match["actual_full_time"])
                # Later qualified schedule references can annotate a changed date;
                # they never overwrite original kickoff or create sporting results.
                for reference in references:
                    if instant(reference["observed_at_utc"]) <= instant(match["issued_at_utc"]):
                        continue
                    row = next((r for r in reference["fixtures"] if r["fixture_id"] == key), None)
                    if row and row.get("kickoff_at_utc") and instant(row["kickoff_at_utc"]) != instant(match["original_kickoff_at_utc"]):
                        identity(row)
                        match["reviewed_kickoff_at_utc"] = row["kickoff_at_utc"]
                        match["schedule_reviewed_at_utc"] = reference["observed_at_utc"]
            slate["matches"].sort(key=lambda m: (instant(m["original_kickoff_at_utc"]), m["fixture_id"]))
        return sorted(slates, key=lambda s: s["id"], reverse=True)
    except (OSError, KeyError, TypeError, ValueError, IndexError) as exc:
        if isinstance(exc, BuildError):
            raise
        raise BuildError("Malformed or incompatible native cohort display export") from exc
