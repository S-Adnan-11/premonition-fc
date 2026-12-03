"""Offline publication bundles around the existing fictional display contracts."""
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path

from display import digest
from fictional import sample, save_input
from results_fictional import save_results


def write(path, value):
    Path(path).write_text(json.dumps(value, indent=2)+"\n", encoding="utf-8")


def save_product(root, *, history=False):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    source, record, pin, results = save_results(root/"issued")
    config = {"schema_version":"premonition-fc.publication.v1", "title":"Premonition",
              "description":"Choose a match. See the saved model pick, all three outcome probabilities and the most likely scores.",
              "sources":[{"kind":"issued", "input":source.relative_to(root).as_posix(), "input_sha256":digest(source),
                          "record":record.relative_to(root).as_posix(), "record_sha256":pin,
                          "results":results.relative_to(root).as_posix(), "results_sha256":digest(results), "publication":None}],
              "windows":[{"slate_id":"2026-27:2026-12-01", "season":"2026-27", "start_date_london":"2026-12-01", "end_date_london":"2026-12-07",
                          "state":"missed", "reason":"The complete input checks were not finished before this window started.", "checked_at_utc":"2026-12-03T10:00:00Z"},
                         {"slate_id":"2026-27:2026-12-08", "season":"2026-27", "start_date_london":"2026-12-08", "end_date_london":"2026-12-14",
                          "state":"paused", "reason":"The next complete slate is awaiting input verification. No prediction has been issued.", "checked_at_utc":"2026-12-03T10:00:00Z"}], "assets":None}
    if history:
        for year, start in (("2024-25",date(2024,8,13)), ("2025-26",date(2025,8,12))):
            fixtures, updates = [], []
            for week in range(19):
                day = start+timedelta(days=7*week)
                data = sample()
                data["season"] = year
                data["slate"] = {"id":year+":"+day.isoformat(), "start_date_london":day.isoformat(), "end_date_london":(day+timedelta(days=6)).isoformat(), "simulated_issue_date_london":day.isoformat()}
                rows = []
                for home in range(20):
                    away = (home+week+1)%20
                    row = deepcopy(data["matches"][home%2])
                    row["home"] = {"id":f"fictional-club-{home}", "name":f"Fictional Club {home}"}
                    row["away"] = {"id":f"fictional-club-{away}", "name":f"Fictional Club {away}"}
                    row["fixture_id"] = f"{year}:fictional-club-{home}:fictional-club-{away}"
                    row["played_date_london"] = day.isoformat()
                    rows.append(row)
                data["matches"] = rows
                for row in rows:
                    kickoff=day.isoformat()+"T15:00:00Z"
                    fixtures.append({key:row[key] for key in ("fixture_id","home","away","forecast")} | {"issued_at_utc":(day-timedelta(days=1)).isoformat()+"T10:00:00Z","kickoff_at_utc":kickoff})
                    updates.append({key:row[key] for key in ("fixture_id","status","actual_full_time")} | {"kickoff_at_utc":kickoff})
            folder=root/"history"/year;folder.mkdir(parents=True,exist_ok=True)
            saved=folder/"issued_forecasts.json"
            write(saved,{"schema_version":"premonition-fc.saved-preview-forecasts.v1","mode":"fictional_preview","competition":"Fictional League","season":year,"presentation_model":"team_strength_poisson","fixtures":fixtures})
            path=folder/"preview.json"
            write(path,{"schema_version":"premonition-fc.prospective-preview.v1","mode":"fictional_preview","label":"Fictional preview","issued_file":saved.name,"issued_sha256":digest(saved),"updates":updates})
            config["sources"].append({"kind":"preview", "input":path.relative_to(root).as_posix(), "input_sha256":digest(path), "publication":None})
    path = root/"publication.json"
    write(path,config)
    return path
