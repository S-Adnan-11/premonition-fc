"""Native multi-issue, twenty-fixture exports through the public builder."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cohort import verified_cohort
from display import BuildError, digest, read_json
from product import record_stats
from premonition_fc.storage import object_digest, write_json
from cohort_v2_tests.fictional import scenario, fact_snapshot, reconcile_parents
from prospective_tests.fictional import envelope


SOURCE = Path(__file__).resolve().parents[2]


def rechain(events):
    previous = "0" * 64
    for seq, event in enumerate(events, 1):
        event["seq"], event["previous_hash"] = seq, previous
        event["event_hash"] = object_digest({k: v for k, v in event.items() if k != "event_hash"})
        previous = event["event_hash"]
    return events


class CohortDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TemporaryDirectory(prefix="premonition-cohort-display-")
        cls.root = Path(cls.temp.name)
        inputs = cls.root/"inputs"
        inputs.mkdir()
        past, original_slates, reference, _ = scenario(inputs, 26)
        rows = [r for s in original_slates for r in s["fixtures"]]
        cls.slates = []
        for index, chunk in enumerate((rows[:20], rows[20:])):
            for position, row in enumerate(chunk):
                row["kickoff_at_utc"] = ("2026-11-13T15:00:00Z" if position < 10 else "2026-11-15T17:30:00Z") if index == 0 else "2026-11-20T15:00:00Z"
            source = envelope("fixtures", chunk, "2026-11-09T12:30:00Z")
            source.update(slate_id="2026-27:" + ("2026-11-10" if index == 0 else "2026-11-17"),
                expected_fixture_ids=[r["fixture_id"] for r in chunk], omissions=[],
                earliest_verified_kickoff_at_utc=min(r["kickoff_at_utc"] for r in chunk))
            cls.slates.append(source)
            write_json(inputs/f"complete-{index}.json", source)
            for row in chunk:
                saved = next(r for r in reference["fixtures"] if r["fixture_id"] == row["fixture_id"])
                saved.update(slate_id=source["slate_id"], kickoff_at_utc=row["kickoff_at_utc"])
        write_json(inputs/"reference.json", reference)
        guard = cls.root/"network-guard"
        guard.mkdir()
        (guard/"sitecustomize.py").write_text(
            "import socket\ndef blocked(*a, **k):\n raise AssertionError('Offline native display rehearsal forbids network')\n"
            "socket.create_connection=blocked\nsocket.socket.connect=blocked\nsocket.socket.connect_ex=blocked\n", encoding="utf-8")
        cls.env = dict(os.environ, PYTHONPATH=str(guard)+os.pathsep+str(SOURCE), PYTHONDONTWRITEBYTECODE="1")
        cls.commands = []
        def run(module, *args):
            command = [sys.executable, "-B", "-m", module, *map(str, args)]
            result = subprocess.run(command, cwd=SOURCE, env=cls.env, capture_output=True, text=True)
            if result.returncode or "Error in sitecustomize" in result.stderr:
                raise AssertionError("Normal native CLI failed: " + result.stdout + result.stderr)
            cls.commands.append({"module": module, "command": str(args[0]), "exit_code": result.returncode})
        cls.run_cli = staticmethod(run)
        legacy = cls.root/"fictional-parent.sqlite"
        run("prospective_trial", "freeze", "--ledger", legacy, "--history", inputs/"history.json", "--cutoff", "2026-11-09T12:00:00Z", "--mode", "synthetic", "--clock", "2026-11-09T12:00:00Z")
        run("prospective_trial", "export", "--ledger", legacy, "--output", cls.root/"parent")
        cls.parent = cls.root/"parent/events.json"
        cls.parent_pin = digest(cls.parent)
        run("prospective_v2", "draft", "--parent", cls.parent, "--parent-sha256", cls.parent_pin, "--mode", "synthetic", "--clock", "2026-11-09T12:40:00Z", "--output", cls.root/"draft.json")
        ledger = cls.root/"fictional-v2.sqlite"
        run("prospective_v2", "register", "--ledger", ledger, "--draft", cls.root/"draft.json", "--parent", cls.parent, "--parent-sha256", cls.parent_pin,
            "--fixtures", inputs/"complete-0.json", "--history", inputs/"history.json", "--reference", inputs/"reference.json", "--clock", "2026-11-09T12:45:00Z")
        for index in range(2):
            run("prospective_v2", "issue", "--ledger", ledger, "--fixtures", inputs/f"complete-{index}.json", "--history", inputs/"history.json", "--reference", inputs/"reference.json", "--clock", f"2026-11-09T13:0{index}:00Z")
        run("prospective_v2", "export", "--ledger", ledger, "--output", cls.root/"original")
        cls.original = cls.root/"original/events.json"
        cls.original_pin = digest(cls.original)
        facts = fact_snapshot(inputs, cls.slates)
        facts["updates"][0].update(home_goals=0, away_goals=0)
        for index, status in enumerate(("postponed", "suspended", "abandoned", "cancelled", "awarded", "unresolved", "scheduled"), 1):
            facts["updates"][index].update(status=status, home_goals=None, away_goals=None, played_date=None, available_at_utc=None,
                basis="official_cancellation" if status == "cancelled" else "administrative_award" if status == "awarded" else "awaiting_review")
        write_json(inputs/"facts-first.json", facts)
        run("prospective_v2", "settle", "--ledger", ledger, "--snapshot", inputs/"facts-first.json", "--clock", facts["reviewed_at_utc"])
        run("prospective_v2", "export", "--ledger", ledger, "--output", cls.root/"first-facts")
        cls.first = cls.root/"first-facts/events.json"
        correction = deepcopy(facts)
        observed = datetime.fromisoformat(correction["observed_at_utc"]) + timedelta(days=3)
        correction.update(observed_at_utc=observed.isoformat(), reviewed_at_utc=(observed+timedelta(minutes=1)).isoformat())
        correction["documents"]["official"]["observed_at_utc"] = correction["observed_at_utc"]
        correction["updates"][0]["home_goals"] = 1
        correction["updates"][1].update(status="completed", home_goals=0, away_goals=0, played_date="2026-11-25", available_at_utc="2026-11-25T18:00:00Z", basis="official_replay")
        reconcile_parents(correction, read_json(cls.first))
        correction["updates"][0]["correction_reason"] += " <script>inert factual note</script>"
        write_json(inputs/"facts-corrected.json", correction)
        run("prospective_v2", "settle", "--ledger", ledger, "--snapshot", inputs/"facts-corrected.json", "--clock", correction["reviewed_at_utc"])
        run("prospective_v2", "export", "--ledger", ledger, "--output", cls.root/"latest")
        cls.latest = cls.root/"latest/events.json"
        cls.latest_pin = digest(cls.latest)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.case = TemporaryDirectory(prefix="premonition-cohort-case-")
        self.addCleanup(self.case.cleanup)
        self.directory = Path(self.case.name)

    def view(self, latest=None, original=None, parent=None):
        latest, original, parent = latest or self.latest, original or self.original, parent or self.parent
        return verified_cohort(latest, digest(latest), parent, digest(parent), original, digest(original))

    def altered(self, mutate, name="modified.json", source=None):
        events = read_json(source or self.latest)
        mutate(events)
        target = self.directory/name
        write_json(target, rechain(events))
        return target

    def test_native_twenty_fixture_multi_issue_original_probabilities_and_corrections(self):
        before = {p: digest(p) for p in (self.parent, self.original, self.latest)}
        slates = self.view()
        self.assertEqual(sorted(len(s["matches"]) for s in slates), [6, 20])
        self.assertTrue(all(s["kind"] == "preview" and s["competition"] == "Fictional League" for s in slates))
        self.assertEqual(record_stats(slates)["issued"], 0)
        originals = {r["fixture_id"]: (r, event["payload"]) for event in read_json(self.original) if event["kind"] == "issue" for r in event["payload"]["forecasts"] if r["model"] == "team_strength_poisson"}
        matches = {r["fixture_id"]: r for s in slates for r in s["matches"]}
        for key, match in matches.items():
            saved, issue = originals[key]
            self.assertEqual(list(match["forecast"]["probabilities"].values()), saved["probabilities"])
            self.assertEqual(match["forecast"]["scorelines"], saved["scorelines"])
            self.assertEqual(match["issued_at_utc"], issue["issued_at_utc"])
            self.assertEqual(match["cutoff_at_utc"], issue["data_cutoff_at_utc"])
            self.assertTrue(match["home"]["name"].startswith("Fictional "))
            self.assertNotIn("completed_at_utc", match)
        first = self.slates[0]["fixtures"]
        zero = matches[first[1]["fixture_id"]]
        self.assertEqual(zero["actual_full_time"], {"home_goals": 0, "away_goals": 0})
        self.assertEqual(zero["played_date_london"], "2026-11-25")
        self.assertEqual(zero["marks"]["outcome"], "correct" if max(range(3), key=originals[zero["fixture_id"]][0]["probabilities"].__getitem__) == 1 else "incorrect")
        corrected = matches[first[0]["fixture_id"]]
        self.assertEqual(corrected["corrections"][0]["before"], {"home_goals": 0, "away_goals": 0})
        self.assertEqual(corrected["corrections"][0]["after"], {"home_goals": 1, "away_goals": 0})
        award = matches[first[5]["fixture_id"]]
        self.assertEqual(award["status"], "cancelled")
        self.assertEqual(award["status_label"], "Administrative award · void")
        self.assertIsNone(award["marks"])
        self.assertEqual(matches[first[3]["fixture_id"]]["status_label"], "Abandoned · under review")
        self.assertEqual(before, {p: digest(p) for p in before})

    def test_elapsed_schedule_never_invents_live_state_and_zero_is_completed(self):
        pending = self.directory/"original-copy.json"
        shutil.copyfile(self.original, pending)
        self.assertTrue(all(m["status"] == "scheduled" and m["actual_full_time"] is None for s in self.view(latest=pending) for m in s["matches"]))
        first = {m["fixture_id"]: m for s in self.view(latest=self.first) for m in s["matches"]}
        match = first[self.slates[0]["fixtures"][0]["fixture_id"]]
        self.assertEqual(match["status"], "completed")
        self.assertEqual(match["actual_full_time"], {"home_goals": 0, "away_goals": 0})
        self.assertIsNotNone(match["marks"])

    def test_recomputed_latest_pin_cannot_replace_original_forecasts_or_append_unanchored_issue(self):
        def change(events):
            event = next(e for e in events if e["kind"] == "issue")
            event["payload"]["forecasts"][0]["probabilities"] = [.6, .2, .2]
        changed = self.altered(change)
        with self.assertRaisesRegex(BuildError, "original issuance checkpoint"):
            self.view(latest=changed)
        events = read_json(self.original)
        first_issue = self.directory/"first-issue.json"
        write_json(first_issue, events[:2])
        with self.assertRaisesRegex(BuildError, "later issue"):
            self.view(original=first_issue)
        with self.assertRaises(BuildError):
            verified_cohort(self.latest, self.latest_pin, self.parent, "0" * 64, self.original, self.original_pin)

    def test_native_fingerprints_and_numerical_fit_checks_cannot_be_replaced(self):
        for field in ("runtime", "v2_code_sha256", "fit"):
            def change(events):
                payload = events[0]["payload"]
                if field == "runtime": payload[field] = {"invalid": True}
                elif field == "fit": payload[field]["strength"]["intercept"] += .1
                else: payload[field] = "a" * 64
                registration = rechain(events)[0]["event_hash"]
                for event in events[1:]: event["payload"]["registration_hash"] = registration
            altered = self.altered(change, field + "-original.json", self.original)
            latest = self.directory/(field + "-latest.json")
            shutil.copyfile(altered, latest)
            with self.subTest(field=field), self.assertRaises(BuildError): self.view(latest=latest, original=altered)

    def test_invalid_factual_census_scores_and_correction_parent_fail(self):
        def duplicate(events): events[-1]["payload"]["facts"][1] = deepcopy(events[-1]["payload"]["facts"][0])
        def bad_parent(events):
            fact = next(f for f in events[-1]["payload"]["facts"] if f["supersedes"])
            fact["supersedes"] = "0" * 64
            fact["fact_sha256"] = object_digest({k: v for k, v in fact.items() if k != "fact_sha256"})
        def false_zero(events):
            fact = next(f for f in events[-1]["payload"]["facts"] if f["result"]["status"] == "completed")
            fact["result"]["home_goals"] = False
            fact["fact_sha256"] = object_digest({k: v for k, v in fact.items() if k != "fact_sha256"})
        def mixed_version(events): events[-1]["payload"]["source_snapshot"]["protocol_version"] = 1
        def changed_verification(events):
            fact = next(f for f in events[-1]["payload"]["facts"] if f["supersedes"])
            fact["reviewed_by"] = "Different fictional verifier"
            fact["fact_sha256"] = object_digest({k: v for k, v in fact.items() if k != "fact_sha256"})
        for index, change in enumerate((duplicate, bad_parent, false_zero, mixed_version, changed_verification)):
            altered = self.altered(change, f"bad-fact-{index}.json")
            with self.subTest(index=index), self.assertRaises(BuildError): self.view(latest=altered)

    def test_normal_product_cli_routes_escape_notes_and_exclude_synthetic_record(self):
        config = {"schema_version": "premonition-fc.publication.v1", "title": "Premonition fictional native verification",
            "description": "Fictional native saved forecasts and reviewed facts.", "sources": [{"kind": "cohort", "input": "latest/events.json", "input_sha256": self.latest_pin,
                "parent": "parent/events.json", "parent_sha256": self.parent_pin, "original": "original/events.json", "original_sha256": self.original_pin, "publication": None}], "windows": [], "assets": None}
        config_path = self.root/"cohort-product.json"
        write_json(config_path, config)
        output = self.directory/"product"
        done = subprocess.run([sys.executable, "-B", str(SOURCE/"site/build.py"), "--product", str(config_path), "--product-sha256", digest(config_path), "--output", str(output)], cwd=SOURCE, env=self.env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(list(output.glob("match-*.html"))), 26)
        self.assertEqual(len(list(output.glob("slate-*.html"))), 2)
        slate = (output/"slate-2026-27-2026-11-10.html").read_text(encoding="utf-8")
        self.assertIn("20 matches", slate)
        self.assertIn("Fictional preview", slate)
        match = self.slates[0]["fixtures"][0]
        body = (output/("match-2026-27-" + match["home"] + "--" + match["away"] + ".html")).read_text(encoding="utf-8")
        self.assertIn("&lt;script&gt;inert factual note&lt;/script&gt;", body)
        self.assertNotIn("<script>inert factual note</script>", body)
        self.assertIn("No public publication receipt recorded", body)
        record = (output/"record.html").read_text(encoding="utf-8")
        self.assertIn("0 genuine saved forecasts", record)
        for field in ("parent_export_sha256", "fit_sha256", "feature_traces", "fact_sha256", "source_snapshot", "form_poisson"):
            self.assertNotIn(field, "".join(p.read_text(encoding="utf-8") for p in output.glob("*.html")))


if __name__ == "__main__":
    unittest.main()
