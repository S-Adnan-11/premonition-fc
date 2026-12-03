"""Deterministic visitor routes over validated saved display contracts."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from html import escape
import math
from pathlib import Path
import re
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from display import BuildError, digest, object_fields, read_json
from issued import utc, verified_issued, trusted_issue
from preview import marks_for, verified_preview
from results import local_file
from render import ORDER, day_label, range_label, render_time, SOURCE_REVISION

VERSION = "premonition-fc.publication.v1"
LOGO_VERSION = "premonition-fc.logo-register.v1"
LABELS = {"issued": "Issued forecasts", "replay": "Historical replay", "preview": "Fictional preview"}
STATES = {"scheduled": "Result pending", "completed": "Reviewed final", "postponed": "Postponed",
          "cancelled": "Cancelled · void", "unresolved": "Result under review", "suspended": "Suspended · under review"}
ASSETS = Path(__file__).parent / "assets"


def text(value, label="text", maximum=500):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or any(ord(c) < 32 for c in value):
        raise BuildError(f"Invalid {label}")
    if re.search(r"(?<![A-Za-z])[A-Za-z]:[\\/]|/(?:Users|home|workspace)/|api[_-]?key|raw_payload", value, re.I):
        raise BuildError(f"Private content in {label}")
    return value


def season(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}", value) or int(value[5:]) != (int(value[:4])+1) % 100:
        raise BuildError("Invalid season")
    return value


def slug(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value):
        raise BuildError("Invalid public identity")
    return value


def slate_route(slate):
    return f"slate-{slate['season']}-{slate['start']}.html"


def match_route(match):
    return f"match-{season(match['fixture_id'].split(':')[0])}-{slug(match['home']['id'])}--{slug(match['away']['id'])}.html"


def checked_file(root, name, pin=None):
    path = local_file(root, name)
    current = root
    for part in Path(name).parts:
        current = current/part
        if current.is_symlink() or current.is_junction():
            raise BuildError("Input aliases are not allowed")
    if not path.is_file():
        raise BuildError("Missing publication input")
    if pin is not None and (not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin) or digest(path) != pin):
        raise BuildError("Publication input checksum changed")
    return path


def london(value):
    stamp = utc(value).astimezone(ZoneInfo("Europe/London"))
    return f"{stamp.day} {stamp:%B %Y · %H:%M %Z}"


def kickoff_html(match):
    value = match.get("reviewed_kickoff_at_utc") or match.get("kickoff_at_utc")
    if value:
        return f'<time data-kickoff datetime="{escape(value, quote=True)}">{london(value)}</time>'
    return escape(day_label(match["played_date_london"])) + " · kickoff time unavailable"


def logo_bytes(path):
    raw = path.read_bytes()
    if len(raw) > 250_000:
        raise BuildError("Logo exceeds asset budget")
    suffix = path.suffix.lower()
    if suffix == ".svg":
        if re.search(br"<!DOCTYPE|<!ENTITY|<\?xml-stylesheet", raw, re.I):
            raise BuildError("Active SVG declaration")
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as exc:
            raise BuildError("Malformed logo SVG") from exc
        allowed = {"svg", "g", "path", "circle", "ellipse", "rect", "polygon", "polyline", "line", "defs", "clipPath", "mask", "linearGradient", "radialGradient", "stop", "title", "desc", "use"}
        if root.tag.split("}")[-1] != "svg":
            raise BuildError("Expected an SVG image")
        for node in root.iter():
            if node.tag.split("}")[-1] not in allowed:
                raise BuildError("Unsafe SVG element")
            for key, value in node.attrib.items():
                key = key.split("}")[-1].lower()
                if key.startswith("on") or key in ("style", "src") or re.search(r"(?:https?:|javascript:|data:|//|@import)", value, re.I):
                    raise BuildError("Unsafe SVG attribute")
                if key == "href" and not re.fullmatch(r"#[A-Za-z_][\w.-]*", value):
                    raise BuildError("SVG references must stay inside the image")
                for ref in re.findall(r"url\(([^)]+)\)", value, re.I):
                    if not re.fullmatch(r"#[A-Za-z_][\w.-]*", ref):
                        raise BuildError("External SVG reference")
        view = root.get("viewBox", "").split()
        if len(view) != 4 or any(not math.isfinite(float(v)) for v in view) or float(view[2]) <= 0 or float(view[3]) <= 0:
            raise BuildError("Logo SVG needs a finite positive viewBox")
    elif suffix in (".png", ".webp"):
        from PIL import Image
        import io
        try:
            with Image.open(io.BytesIO(raw)) as image:
                if image.format not in ("PNG", "WEBP") or max(image.size) > 2048 or min(image.size) < 1:
                    raise BuildError("Invalid logo raster dimensions")
                image.verify()
        except (OSError, ValueError) as exc:
            raise BuildError("Invalid logo raster") from exc
    else:
        raise BuildError("Unsupported logo format")
    return raw


def load_logos(path, usage):
    if path is None:
        return {}, {}
    register = read_json(path)
    object_fields(register, ("schema_version", "assets"), "logo register")
    if register["schema_version"] != LOGO_VERSION or not isinstance(register["assets"], list):
        raise BuildError("Invalid logo register")
    logos, files = {}, {}
    for row in register["assets"]:
        object_fields(row, ("id", "kind", "seasons", "file", "sha256", "source_url", "asset_version", "use_basis", "attribution", "approval"), "logo")
        identity = slug(row["id"])
        if row["kind"] not in ("club", "competition") or row["approval"] not in ("public", "private_review"):
            raise BuildError("Invalid logo use disposition")
        if usage != "private-review" and row["approval"] != "public":
            raise BuildError("Logo publication rights remain unresolved; use private-review for local inspection")
        if not isinstance(row["seasons"], list) or not row["seasons"] or len(set(row["seasons"])) != len(row["seasons"]):
            raise BuildError("Logo needs explicit season mapping")
        url = urlsplit(text(row["source_url"], "logo source", 2000))
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.port:
            raise BuildError("Unsafe logo source URL")
        for key in ("asset_version", "use_basis", "attribution"):
            text(row[key], key, 1000)
        source = checked_file(path.parent, row["file"], row["sha256"])
        raw = logo_bytes(source)
        target = f"logos/{identity}-{digest(source)[:12]}{source.suffix.lower()}"
        files[target] = raw
        for year in row["seasons"]:
            key = (identity, season(year))
            if key in logos:
                raise BuildError("Conflicting season logo mapping")
            logos[key] = {**row, "target": target}
    return logos, files


def publication(root, entry, ids):
    if entry is None:
        return {}
    references = entry if isinstance(entry,list) else [entry]
    if not references:
        raise BuildError("Publication references must not be empty")
    dates = {}
    for reference in references:
        object_fields(reference, ("file", "sha256"), "publication receipt reference")
        receipt = read_json(checked_file(root, reference["file"], reference["sha256"]))
        object_fields(receipt, ("schema_version", "first_published_at_utc", "fixture_ids", "public_url"), "publication receipt")
        fixtures = receipt["fixture_ids"]
        if receipt["schema_version"] != "premonition-fc.publication-receipt.v1" or not isinstance(fixtures,list) or not fixtures or any(not isinstance(f,str) for f in fixtures) or len(set(fixtures)) != len(fixtures) or not set(fixtures) <= set(ids) or set(fixtures)&set(dates):
            raise BuildError("Publication fixture census differs or repeats an earlier first appearance")
        if utc(receipt["first_published_at_utc"]) > datetime.now(timezone.utc):
            raise BuildError("Publication receipt is in the future")
        url = urlsplit(receipt["public_url"])
        if url.scheme != "https" or not url.hostname or url.username or url.password:
            raise BuildError("Invalid public publication URL")
        dates.update({fixture:receipt["first_published_at_utc"] for fixture in fixtures})
    if set(dates) != set(ids):
        raise BuildError("Publication receipts must cover the complete selected fixture census")
    return dates


def load_product(path, pin, usage="public"):
    from build import verified_input, verified_archive
    original_path = Path(path).absolute()
    if any(part.is_symlink() or part.is_junction() for part in (original_path, *original_path.parents)):
        raise BuildError("Publication input must not traverse symlinks or junctions")
    path = original_path.resolve()
    if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin) or digest(path) != pin:
        raise BuildError("Supply the independently pinned publication configuration checksum")
    config = read_json(path)
    object_fields(config, ("schema_version", "title", "description", "sources", "windows", "assets"), "publication")
    if config["schema_version"] != VERSION:
        raise BuildError("Wrong publication version")
    text(config["title"], "publication title", 120)
    text(config["description"], "publication description", 500)
    if not isinstance(config["sources"], list) or not isinstance(config["windows"], list):
        raise BuildError("Publication sources and windows must be arrays")
    slates = []
    for entry in config["sources"]:
        if not isinstance(entry, dict) or entry.get("kind") not in ("issued", "replay", "archive", "preview", "cohort"):
            raise BuildError("Unknown publication source")
        kind = entry["kind"]
        fields = {"kind", "input", "input_sha256", "publication"} | ({"record", "record_sha256", "results", "results_sha256"} if kind == "issued" else {"parent", "parent_sha256", "original", "original_sha256"} if kind == "cohort" else set())
        object_fields(entry, fields, "publication source")
        source = checked_file(path.parent, entry["input"], entry["input_sha256"])
        if kind == "issued":
            record = checked_file(path.parent, entry["record"], entry["record_sha256"])
            if (entry["results"] is None) != (entry["results_sha256"] is None):
                raise BuildError("Result history needs its independent accepted checksum")
            results = checked_file(path.parent, entry["results"], entry["results_sha256"]) if entry["results"] is not None else None
            data = verified_issued(source, record, entry["record_sha256"], results_path=results)
            issue = trusted_issue(record, entry["record_sha256"])[1]["payload"]
            originals = {m["fixture_id"]: m for m in data["matches"]}
            corrections = {key: [] for key in originals}
            fact_times = {}
            if results:
                previous = {}
                for ref in read_json(results)["reviews"]:
                    review = read_json(checked_file(results.parent, ref["file"], ref["sha256"]))
                    for row in review["results"]:
                        fact_times[row["fixture_id"]] = {"result_verified_at_utc": row["verified_at_utc"], "result_reviewed_at_utc": review["reviewed_at_utc"], "result_observed_as_of_utc": review["snapshot_as_of_utc"]}
                        if row["correction"]:
                            corrections[row["fixture_id"]].append({"at": row["verified_at_utc"], "reason": text(row["correction"]["reason"], "correction reason", 2000), "before": previous[row["fixture_id"]]["actual_full_time"], "after": row["actual_full_time"]})
                        previous[row["fixture_id"]] = row
            start = date.fromisoformat(data["slate_id"].split(":")[1])
            items = [{"id": data["slate_id"], "season": data["season"], "start": start.isoformat(), "end": (start+timedelta(days=6)).isoformat(),
                      "kind": kind, "competition": data["competition"], "model": "Team-strength Poisson", "matches": [{**m, **fact_times.get(m["fixture_id"],{}), "cutoff": issue["shared_london_cutoff_date"], "cutoff_at_utc": issue["data_cutoff_at_utc"], "corrections": corrections[m["fixture_id"]]} for m in data["matches"]]}]
        elif kind == "cohort":
            from cohort import verified_cohort
            parent = checked_file(path.parent, entry["parent"], entry["parent_sha256"])
            original = checked_file(path.parent, entry["original"], entry["original_sha256"])
            items = verified_cohort(source,entry["input_sha256"],parent,entry["parent_sha256"],original,entry["original_sha256"])
        elif kind == "preview":
            data = verified_preview(source)
            buckets = {}
            for match in data["matches"]:
                day = utc(match["original_kickoff_at_utc"]).astimezone(ZoneInfo("Europe/London")).date()
                start = day-timedelta(days=(day.weekday()-1)%7)
                buckets.setdefault((match["fixture_id"].split(":")[0], start), []).append(match)
            items = [{"id": f"{year}:{start.isoformat()}", "season": year, "start": start.isoformat(), "end": (start+timedelta(days=6)).isoformat(), "kind": kind,
                      "competition": data["competition"], "model": "Team-strength Poisson", "matches": matches} for (year, start), matches in buckets.items()]
        else:
            data = verified_archive(source) if kind == "archive" else [verified_input(source)]
            items = [{"id": d["slate"]["id"], "season": d["season"], "start": d["slate"]["start_date_london"], "end": d["slate"]["end_date_london"], "kind": "replay",
                      "competition": d["competition"]["name"], "model": d["presentation_model"]["name"], "simulated_issue": d["slate"]["simulated_issue_date_london"], "matches": d["matches"]} for d in data]
        published = publication(path.parent, entry["publication"], [m["fixture_id"] for item in items for m in item["matches"]])
        for item in items:
            if any(m.get("issued_at_utc") and m["fixture_id"] in published and utc(m["issued_at_utc"]) > utc(published[m["fixture_id"]]) for m in item["matches"]):
                raise BuildError("Public appearance cannot precede original forecast issuance")
            item["published"] = None
            for match in item["matches"]:
                match["first_published_at_utc"] = published.get(match["fixture_id"])
                match_route(match)
                for side in ("home", "away"):
                    text(match[side]["name"], "club name", 150)
                if match["status"] not in STATES:
                    raise BuildError("Unsupported accepted lifecycle status")
            slates.append(item)
    for row in config["windows"]:
        object_fields(row, ("slate_id", "season", "start_date_london", "end_date_london", "state", "reason", "checked_at_utc"), "issue window")
        year = season(row["season"])
        start, end = date.fromisoformat(row["start_date_london"]), date.fromisoformat(row["end_date_london"])
        if start.weekday() != 1 or end != start+timedelta(days=6) or row["slate_id"] != year+":"+start.isoformat() or row["state"] not in ("paused", "missed", "upcoming"):
            raise BuildError("Invalid complete issue window")
        utc(row["checked_at_utc"])
        text(row["reason"], "window reason")
        slates.append({"id": row["slate_id"], "season": year, "start": start.isoformat(), "end": end.isoformat(), "kind": row["state"], "reason": row["reason"], "checked": row["checked_at_utc"], "matches": [], "competition": "Premier League", "published": None})
    ids, fixtures = set(), set()
    for item in slates:
        if item["id"] in ids:
            raise BuildError("Duplicate slate identity")
        ids.add(item["id"])
        for match in item["matches"]:
            if match["fixture_id"] in fixtures:
                raise BuildError("Duplicate publication fixture")
            fixtures.add(match["fixture_id"])
    asset_path = None
    if config["assets"] is not None:
        object_fields(config["assets"], ("file", "sha256"), "logo register reference")
        asset_path = checked_file(path.parent, config["assets"]["file"], config["assets"]["sha256"])
    logos, files = load_logos(asset_path, usage)
    return config, sorted(slates, key=lambda s: s["start"], reverse=True), logos, files


def score(value):
    return f"{value['home_goals']}–{value['away_goals']}" if value is not None else "No accepted final"


def outcome(match):
    key = max(ORDER, key=lambda key: match["forecast"]["probabilities"][key])
    return "Draw" if key == "draw" else match["home" if key == "home_win" else "away"]["name"]+" win"


def logo(identity, year, logos, *, league=False):
    row = logos.get((identity, year))
    img = f'<img src="{escape(row["target"], quote=True)}" alt="" width="48" height="48" loading="lazy" decoding="async">' if row else ''
    return f'<span class="crest{(" league-crest" if league else "")}{(" crest-unavailable" if not row else "")}" aria-hidden="true">{img}</span>'


def page(title, body, active, css, js):
    links = (("index.html", "Matches"), ("archive.html", "Archive"), ("record.html", "The record"), ("method.html", "How it works"))
    nav = ''.join(f'<a href="{href}"{(" aria-current=\"page\"" if active == href else "")}>{label}</a>' for href, label in links)
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="Saved football outcome predictions, original probabilities and independently reviewed results.">
<meta name="color-scheme" content="light"><title>{escape(title)} · Premonition</title>
<link rel="icon" href="favicon.svg" type="image/svg+xml"><link rel="stylesheet" href="{css}"><script src="{js}" defer></script></head>
<body><a class="skip-link" href="#content">Skip to content</a>
<header class="masthead"><div class="shell masthead-inner"><a class="wordmark" href="index.html" aria-label="Premonition home"><span class="brand-symbol" aria-hidden="true">p</span>premonition<span class="brand-stop">.</span></a><span class="masthead-note">Football, in probabilities.</span><nav aria-label="Main navigation">{nav}</nav></div></header>
<main id="content" tabindex="-1" class="shell">{body}</main>
<footer class="footer shell"><div><a class="footer-wordmark" href="index.html">premonition.</a><p>An independent football prediction project.<br>Saved forecasts. Reviewed results. No live scores.</p></div><div><a href="method.html">Method, limitations &amp; credits</a><p>No affiliation with the league or its clubs.<br>Forecasts describe uncertainty. They don’t remove it.</p></div></footer></body></html>'''


def filters(statuses=True, *, seasons=None):
    select = '<label>Status<select data-status><option value="">All statuses</option>'+''.join(f'<option value="{key}">{label}</option>' for key, label in STATES.items())+'</select></label>' if statuses else ''
    years = '<label>Season<select data-season><option value="">All seasons</option>'+''.join(f'<option value="{y}">{y}</option>' for y in seasons)+'</select></label>' if seasons else ''
    return f'<div class="filters" data-filters hidden><label class="search-label">Find a team<input type="search" data-search placeholder="Search a club" autocomplete="off"></label>{select}{years}<button type="button" data-reset>Reset</button><p class="filter-count" data-count role="status" aria-live="polite"></p></div><p class="empty-filter" data-empty hidden>No matches found. Try another team or reset your filters.</p>'


def marks(match):
    if match["actual_full_time"] is None:
        return '<span class="mark-neutral">No final marks</span>'
    values = marks_for(match["forecast"], match["actual_full_time"])
    return ''.join(f'<span class="mark mark-{value}" data-mark="{key}">{"Outcome" if key == "outcome" else "Exact score"}: {value}</span>' for key, value in values.items())


def forecast(match, *, opened=False):
    probabilities = match["forecast"]["probabilities"]
    cells = ''.join(f'<div class="probability" data-outcome="{key}" data-probability="{value!r}"><dt>{label}</dt><dd><strong>{value*100:.1f}%</strong><meter min="0" max="1" value="{value!r}" aria-label="{label} probability">{value*100:.1f}%</meter></dd></div>' for (key, value), label in zip(((key, probabilities[key]) for key in ORDER), ("Home win", "Draw", "Away win")))
    scores = ''.join(f'<li data-score-rank="{rank}" data-probability="{s["probability"]!r}"><span class="rank">{rank}</span><strong>{score(s)}</strong><span>{s["probability"]*100:.1f}%</span></li>' for rank, s in enumerate(match["forecast"]["scorelines"], 1))
    return f'<details class="prediction"{(" open" if opened else "")}><summary>Full prediction<span aria-hidden="true" class="disclosure-plus">+</span></summary><div class="prediction-content"><div><h3 class="small-title">Match outcome</h3><dl class="probabilities">{cells}</dl></div><div><h3 class="small-title">Ranked exact scores</h3><ol class="scorelines">{scores}</ol></div><p class="rounding">Percentages are rounded. Ranking uses the original values. The top outcome and top scoreline can disagree.</p></div></details>'


def match_card(match, slate, logos):
    home, away = match["home"], match["away"]
    names = escape(home["name"]+" "+away["name"], quote=True)
    return f'''<article class="fixture" data-filter-item data-fixture-id="{escape(match['fixture_id'], quote=True)}" data-search-text="{names}" data-status="{match['status']}" data-season="{slate['season']}">
<div class="fixture-top"><span class="state state-{match['status']}">{escape(match.get('status_label',STATES[match['status']]))}</span><span class="fixture-date">{kickoff_html(match)}</span></div>
<div class="fixture-main"><h3 class="teams"><a href="{match_route(match)}"><span class="team">{logo(home['id'], slate['season'], logos)}<span data-home-name>{escape(home['name'])}</span><span class="side">Home</span></span><span class="team">{logo(away['id'], slate['season'], logos)}<span data-away-name>{escape(away['name'])}</span><span class="side">Away</span></span></a></h3>
<div class="prediction-glance"><span class="overline">Model pick</span><strong data-predicted-outcome>{escape(outcome(match))}</strong><span>Top score <b data-predicted-score>{score(match['forecast']['scorelines'][0])}</b></span></div>
<div class="result-glance"><span class="overline">{('Reviewed final' if match['actual_full_time'] is not None else 'Saved status')}</span><strong{(' data-actual-score' if match['actual_full_time'] is not None else '')}>{score(match['actual_full_time']) if match['actual_full_time'] is not None else ('Void' if match['status']=='cancelled' else 'Pending')}</strong>{marks(match)}</div></div>{forecast(match)}
<div class="fixture-foot"><a href="{match_route(match)}">Match details</a><span>{('Issued '+render_time(match['issued_at_utc']) if match.get('issued_at_utc') else 'Historical replay · simulated issue '+escape(slate.get('simulated_issue','')))}</span></div></article>'''


def slate_header(slate, logos):
    label = LABELS.get(slate["kind"], {"missed": "Missed window", "paused": "Issue paused", "upcoming": "Awaiting issue"}.get(slate["kind"]))
    count = f' · {len(slate["matches"])} matches' if slate["matches"] else ''
    return f'<div class="competition">{logo("premier-league", slate["season"], logos, league=True)}<div><span class="overline">{escape(slate["competition"])} · {slate["season"]}</span><p>{range_label(slate["start"], slate["end"])}</p></div><a class="mode-label" href="{slate_route(slate)}" aria-label="Open full slate: {range_label(slate["start"],slate["end"])}">{label}{count}</a></div>'


def window(slate, *, compact=False):
    heading = {"paused":"The next issue is paused.","missed":"No forecast was issued.","upcoming":"The next slate is taking shape."}[slate["kind"]]
    content = f'<p>{escape(slate["reason"])}</p><p class="muted">Status recorded {render_time(slate["checked"])}. Existing saved forecasts remain available.</p><a href="archive.html">Browse saved slates</a>'
    if compact:
        short = {"paused":"Issue paused", "missed":"No issue saved", "upcoming":"Not issued yet"}[slate["kind"]]
        return f'<details class="window-compact"><summary><span>Next slate · {range_label(slate["start"],slate["end"])}</span><strong>{short}</strong><span class="window-toggle">Details</span></summary><div>{content}</div></details>'
    return f'<section class="window-note"><h2>{heading}</h2><p class="window-period">{escape(slate["season"])} · {range_label(slate["start"],slate["end"])}</p>{content}</section>'


def slate_body(slate, logos):
    if not slate["matches"]:
        return window(slate)
    cards = ''.join(match_card(m, slate, logos) for m in slate["matches"])
    return f'{slate_header(slate, logos)}<h2 class="sr-only">Saved fixture predictions</h2><section data-filter-scope>{filters()}<div class="fixture-list">{cards}</div></section><p class="section-note after-list">Kickoffs shown in Europe/London (GMT or BST). Status reflects accepted saved observations, never elapsed scheduled time. <a href="method.html">Read the method and limitations</a>.</p>'


def match_body(match, slate, logos):
    original = match.get("original_kickoff_at_utc") or match.get("kickoff_at_utc")
    facts = []
    if match.get("issued_at_utc"):
        facts.append(("Original issue", render_time(match["issued_at_utc"])))
    else:
        facts.append(("Simulated issue", escape(slate.get("simulated_issue", "Unknown"))+" · historical replay"))
    if match.get("cutoff"):
        facts.append(("Shared data cutoff", day_label(match["cutoff"])+" · London date; eligible past results only"))
    if match.get("cutoff_at_utc"):
        facts.append(("Issue information cutoff", render_time(match["cutoff_at_utc"])))
    if original:
        facts.append(("Kickoff checked at issue", f'<time datetime="{escape(original,quote=True)}">{london(original)}</time>'))
    if match.get("schedule_checked_at_utc"):
        facts.append(("Schedule check", render_time(match["schedule_checked_at_utc"])+" · saved observation, not a current live check"))
    if match.get("reviewed_kickoff_at_utc") and match["reviewed_kickoff_at_utc"] != original:
        facts.append(("Later reviewed schedule", london(match["reviewed_kickoff_at_utc"])+" · original forecast retained"))
    if match.get("result_verified_at_utc"):
        facts.append(("Result verification", render_time(match["result_verified_at_utc"])))
    if match.get("result_reviewed_at_utc"):
        facts.append(("Factual review", render_time(match["result_reviewed_at_utc"])))
    if match.get("result_observed_as_of_utc"):
        facts.append(("Result snapshot as of", render_time(match["result_observed_as_of_utc"])))
    first_public = match.get("first_published_at_utc")
    facts.append(("First public appearance", render_time(first_public) if first_public else "No public publication receipt recorded. Local issue time does not establish prior publication."))
    corrections = ''.join(f'<li><strong>{render_time(c["at"])}</strong><p>{escape(c["reason"])}</p><p>Previous fact: {score(c["before"])}. Corrected fact: {score(c["after"])}.</p></li>' for c in match.get("corrections", []))
    correction_html = f'<section class="prose-panel"><h2>Factual correction history</h2><ol class="corrections">{corrections}</ol><p>The original model forecast is unchanged.</p></section>' if corrections else ''
    return f'<a class="back-link" href="{slate_route(slate)}">Back to the full slate</a>{slate_header(slate,logos)}<div class="page-heading"><h1>{escape(match["home"]["name"])}<span class="versus-word"> versus </span>{escape(match["away"]["name"])}</h1><p>{escape(slate["model"])} · {LABELS[slate["kind"]]}. Same forecast before, during and after the match.</p></div>{match_card(match,slate,logos)}<section class="prose-panel"><h2>The timeline</h2><dl class="timeline">'+''.join(f'<div><dt>{label}</dt><dd>{value}</dd></div>' for label,value in facts)+f'</dl><p>A scheduled kickoff passing does not prove that play started or finished. No live reforecast or minute clock is used.</p></section>{correction_html}<p class="reading-link"><a href="method.html#marks">Why the outcome and exact-score marks can differ</a></p>'


def record_stats(slates, year=None):
    rows = [m for s in slates if s["kind"] == "issued" and (year is None or s["season"] == year) for m in s["matches"]]
    completed = [m for m in rows if m["status"] == "completed" and m["actual_full_time"] is not None]
    counts = Counter(m["status"] for m in rows)
    # Use the same frozen scoring function as the native saved-forecast record.
    # This is selected-model description, with no paired comparison or fitting.
    scored = []
    if completed:
        from model_iteration.diagnostics import score as score_saved
        scored = score_saved([{"fixture_id": m["fixture_id"], "model": "public_selected", "probabilities": [m["forecast"]["probabilities"][key] for key in ORDER]} for m in completed],
                             [{"fixture_id": m["fixture_id"], **m["actual_full_time"]} for m in completed])
    losses = [row["log_loss"] for row in scored]
    return {"issued":len(rows),"completed":len(completed),"outcome":sum(row["result_correct"] for row in scored),
            "exact":sum(marks_for(m["forecast"],m["actual_full_time"])["exact_score"]=="correct" for m in completed),"log_loss":sum(losses)/len(losses) if losses else None,
            "pending":sum(counts[k] for k in ("scheduled","postponed")),"unresolved":sum(counts[k] for k in ("unresolved","suspended")),"void":counts["cancelled"],
            "dates":sorted(m["played_date_london"] for m in completed if m.get("played_date_london"))}


def record_body(slates):
    def section(year=None):
        stats = record_stats(slates, year)
        n = stats["completed"]
        boxes = (("Reviewed finals",str(n),f'{stats["issued"]} genuine saved forecasts'), ("Correct outcomes",f'{stats["outcome"]}/{n}', f'{stats["outcome"]/n:.1%}' if n else "No completed sample"),
                 ("First-score hits",f'{stats["exact"]}/{n}',f'{stats["exact"]/n:.1%}' if n else "No completed sample"), ("Log loss",f'{stats["log_loss"]:.4f}' if n else "—","Lower is better; all three outcomes"))
        cards = ''.join(f'<div class="stat"><dt>{label}</dt><dd>{value}</dd><p>{note}</p></div>' for label,value,note in boxes)
        dates = f'{day_label(stats["dates"][0])} to {day_label(stats["dates"][-1])}' if stats["dates"] else "No reviewed completed dates"
        return f'<section class="record-cohort"><h2>{escape(year or "All genuine issued forecasts")}</h2><p>Selected team-strength Poisson model · {dates}</p><dl class="stats">{cards}</dl><p class="denominators">Excluded from completed-score denominators: <strong>{stats["pending"]} pending</strong> · <strong>{stats["unresolved"]} unresolved</strong> · <strong>{stats["void"]} void</strong>. Historical replays and fictional previews are excluded.</p></section>'
    years = sorted({s["season"] for s in slates if s["kind"]=="issued"}, reverse=True)
    yearly = ''.join(f'<details class="season-record"><summary>{year} season cohort</summary>{section(year)}</details>' for year in years) if len(years)>1 else ''
    return '<div class="page-heading"><h1>Keep the receipts.</h1><p>What the selected model predicted, and what the reviewed results show. A descriptive record of genuine saved forecasts.</p></div>'+section()+yearly+'''<section class="prose-panel"><h2>A record, with the right boundaries.</h2><p>Outcome accuracy checks the highest original home/draw/away probability. First-score hit rate checks the first ranked exact score. Multiclass log loss scores the probability assigned to the actual outcome; it penalizes confident misses.</p><p>Factual corrections update these descriptive figures and remain visible on match pages. They do not settle the private study or replace an earlier formal review.</p><p>The fixed candidate-versus-reference comparison waits until the registered cohort closes with 100 eligible pairs. No interim comparison is shown here.</p></section><section class="historical-note"><h2>The past is context.</h2><p>The historical replay is a retrospective experiment, not a prematch public record. The 2025/26 evaluation was already seen during development and is not an untouched holdout.</p><p>Development log loss: team-strength 1.009999; form reference 1.023019. Already-seen 2025/26: 1.038073 and 1.057370. Draws never ranked first in that comparison. These limitations remain part of the record.</p><a href="method.html">Read the method and limitations</a></section>'''


def method_body(logos):
    credits = sorted({(r["source_url"], r["attribution"]) for r in logos.values()})
    logo_credits = '<ul>'+''.join(f'<li>{escape(label)} · <a href="{escape(url,quote=True)}" rel="noreferrer">Asset source</a></li>' for url,label in credits)+'</ul>' if credits else '<p>Club and competition artwork is not included in this bundle. Missing marks retain readable club names. Asset-use approval is a release dependency.</p>'
    return f'''<div class="page-heading"><h1>A forecast.<br>Never a certainty.</h1><p>Premonition is an AI-powered football match outcome predictor, built around a frozen statistical model and a clear audit trail.</p></div>
<div class="method-grid"><section class="prose-panel"><h2>Past results in. Probabilities out.</h2><p>Eligible past results estimate each team’s scoring and conceding strengths. A Poisson model turns those rates into probabilities for exact scorelines. Adding every home-win, draw and away-win scoreline gives the three match-outcome probabilities.</p><p>The shared London cutoff keeps the same eligible information boundary across a complete slate. Original predictions are saved before kickoff; visiting a page runs no inference and makes no provider request.</p><h2 id="marks">Two questions. Two marks.</h2><p>The outcome pick is the largest of the three original probabilities. The first scoreline is the most probable individual score. A collection of home-win scores can outweigh draws even when 1–1 is the single most likely score.</p><p>Each mark is checked independently. A verified 0–0 is a completed draw. Pending, suspended, unresolved and void fixtures have no sporting correctness mark.</p></section>
<aside class="method-sidebar"><span class="overline">A few useful terms</span><dl class="glossary"><dt>Data cutoff</dt><dd>The latest shared information boundary the model is allowed to use.</dd><dt>Simulated issue</dt><dd>A historical replay date used in a retrospective experiment. It does not claim a real prematch publication.</dd><dt>Log loss</dt><dd>A score for probabilistic forecasts. Lower is better; confidently assigning little probability to the actual outcome costs more.</dd></dl></aside></div>
<section class="prose-panel"><h2>What stays fixed, and what can change.</h2><p>The team-strength Poisson model supplies genuine issued forecasts. Its form Poisson reference is retained for the registered scientific comparison. Historical replay retains its original presentation model.</p><p>Original probabilities, ranks and issue time stay fixed through postponements and corrections. Later schedule observations and reviewed results are separate factual records. A changed final adds an attributable correction trail.</p><p>A locally saved issue does not establish when it first appeared publicly. First-publication metadata requires a separate publication receipt.</p><h2>Limits worth reading.</h2><p>Independent Poisson goals simplify football. The model does not know lineups, injuries, red cards or tactical changes unless they are represented in its frozen inputs. It does not recalculate during play.</p><p>The historical 2025/26 evaluation was already seen. Draws never ranked first in that comparison. Historical performance does not promise future accuracy, and the formal prospective comparison requires its complete registered cohort.</p><p>Saved status may be older than the scheduled kickoff. Passing a time on the calendar does not establish that a match started or finished. This is a saved prediction service, not a live score feed.</p></section>
<section class="prose-panel"><h2>Sources &amp; artwork</h2><p>Historical data: <a href="https://github.com/openfootball/football.json/tree/{SOURCE_REVISION}" rel="noreferrer">OpenFootball</a>, <a href="https://creativecommons.org/publicdomain/zero/1.0/" rel="noreferrer">CC0 1.0</a>. Saved prospective fixture observations: <a href="https://highlightly.net/football" rel="noreferrer">Highlightly</a>, checked against official league and club sources. Reviewed final facts remain separate from provider status.</p>{logo_credits}<p>Display type: Barlow Condensed, distributed under the <a href="barlow-condensed-OFL.txt">SIL Open Font License 1.1</a>.</p><p>Club and league names and marks identify the competition and fixtures. Premonition is independent and is not endorsed by those organizations.</p></section>'''


def build_product(input_path, output_path, pin, *, asset_use="public"):
    if asset_use not in ("public","private-review"):
        raise BuildError("Invalid asset use mode")
    raw_output = Path(output_path).absolute()
    output = raw_output.resolve()
    if output.exists():
        raise BuildError("Use a fresh output directory; existing output is preserved")
    for ancestor in (raw_output,*raw_output.parents):
        if ancestor.is_symlink() or ancestor.is_junction():
            raise BuildError("Output must not traverse symlinks or junctions")
    if any((parent/".git").exists() for parent in (output,*output.parents)):
        raise BuildError("Site output must be outside Git worktrees")
    config, slates, logos, files = load_product(input_path,pin,asset_use)
    css_bytes = (ASSETS/"product.css").read_bytes()
    js_bytes = (ASSETS/"product.js").read_bytes()
    css, js = f'premonition-{sha256(css_bytes).hexdigest()[:12]}.css', f'premonition-{sha256(js_bytes).hexdigest()[:12]}.js'
    files.update({css:css_bytes,js:js_bytes,"favicon.svg":(ASSETS/"favicon.svg").read_bytes(),
                  "barlow-condensed-semibold.ttf":(ASSETS/"barlow-condensed-semibold.ttf").read_bytes(),
                  "barlow-condensed-OFL.txt":(ASSETS/"barlow-condensed-OFL.txt").read_bytes()})
    saved = [s for s in slates if s["matches"]]
    current = next((s for s in saved if s["kind"]=="issued"), saved[0] if saved else None)
    notices = [s for s in slates if not s["matches"] and (current is None or s["start"]>=current["start"])]
    intro = '<section class="hub-heading"><h1>Match predictions</h1><p>Saved model picks. Original probabilities.</p></section>'
    hub = intro+(''.join(window(s,compact=True) for s in notices[:1]))+(slate_body(current,logos) if current else '<section class="window-note"><h2>No saved forecasts yet.</h2><p>A forecast appears only after a complete original issue. Check the archive for recorded windows.</p><a href="archive.html">Open the archive</a></section>')
    pages = {"index.html":page("Matches",hub,"index.html",css,js)}
    archive_rows = ''.join(f'<article class="archive-row" data-filter-item data-search-text="{escape(" ".join(m["home"]["name"]+" "+m["away"]["name"] for m in s["matches"]),quote=True)}" data-season="{s["season"]}"><div><h2><a href="{slate_route(s)}">{range_label(s["start"],s["end"])}</a></h2><p class="archive-meta">{s["season"]} · {LABELS.get(s["kind"],s["kind"].capitalize())}</p><p>{str(len(s["matches"]))+" saved predictions" if s["matches"] else escape(s["reason"])}</p></div><a class="archive-open" href="{slate_route(s)}" aria-label="Open slate {escape(s["id"],quote=True)}">View slate</a></article>' for s in slates)
    archive = '<div class="page-heading"><h1>Every slate has a story.</h1><p>Genuine issued forecasts, historical replays and missed windows. Each keeps its own identity and evidence boundary.</p></div><section data-filter-scope>'+filters(False,seasons=sorted({s["season"] for s in slates},reverse=True))+'<div class="archive-list">'+(archive_rows or '<p class="window-note">No saved slates or recorded windows.</p>')+'</div></section>'
    pages["archive.html"] = page("Archive",archive,"archive.html",css,js)
    pages["record.html"] = page("The record",record_body(slates),"record.html",css,js)
    pages["method.html"] = page("How it works",method_body(logos),"method.html",css,js)
    pages["404.html"] = page("Page unavailable",'<div class="page-heading"><h1>This fixture isn’t here.</h1><p>The link may be incomplete, or a saved forecast may not have been issued.</p><a class="primary-link" href="index.html">Browse saved predictions</a><p><a href="archive.html">Find a slate in the archive</a></p></div>',"",css,js)
    for slate in slates:
        pages[slate_route(slate)] = page(range_label(slate["start"],slate["end"]),'<a class="back-link" href="archive.html">Back to the archive</a><div class="page-heading compact"><h1>'+range_label(slate["start"],slate["end"])+"</h1></div>"+slate_body(slate,logos),"",css,js)
        for match in slate["matches"]:
            pages[match_route(match)] = page(match["home"]["name"]+" vs "+match["away"]["name"],match_body(match,slate,logos),"",css,js)
    files.update({name:html.encode("utf-8") for name,html in pages.items()})
    for name, raw in files.items():
        if name.endswith((".html",".css",".js")) and re.search(br"(?<![A-Za-z])[A-Za-z]:[\\/]|/(?:Users|home|workspace)/|raw_payload|models\.joblib|paired-internals|fit-parameters",raw,re.I):
            raise BuildError("Private content in public output")
    output.mkdir(parents=True)
    for name,raw in sorted(files.items()):
        target=output/name
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(raw)
    missing = sorted({m[side]["id"]+":"+s["season"] for s in slates for m in s["matches"] for side in ("home","away") if (m[side]["id"],s["season"]) not in logos} | {"premier-league:"+s["season"] for s in slates if ("premier-league",s["season"]) not in logos})
    return {"matches":sum(len(s["matches"]) for s in slates),"slates":len(slates),"files":sorted(files),"missing_logos":missing,"asset_use":asset_use}
