"""Visitor routes and trust/failure behavior through the normal product builder."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from display import BuildError, digest, read_json
from product import build_product, load_product, london, match_route, record_stats
from product_fictional import save_product, write
from results_fictional import append_correction, change_review


class ProductTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory(prefix="premonition-product-")
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.config=save_product(self.root/"inputs")
        self.pin=digest(self.config)

    def build(self,name="output",**kwargs):
        return build_product(self.config,self.root/name,self.pin,**kwargs)

    def test_normal_cli_routes_original_floats_and_no_private_envelopes(self):
        result=subprocess.run([sys.executable,"-B",str(Path(__file__).resolve().parents[1]/"build.py"),"--product",str(self.config),"--product-sha256",self.pin,"--output",str(self.root/"cli")],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        root=self.root/"cli"
        pages={p.name:p.read_text(encoding="utf-8") for p in root.glob("*.html")}
        self.assertEqual(len(pages),18)
        for name in ("index.html","archive.html","record.html","method.html","404.html","slate-2026-27-2026-11-17.html"):
            self.assertIn(name,pages)
        page=pages["match-2026-27-fictional-home-a--fictional-away-a.html"]
        self.assertIn('data-probability="0.500004"',page)
        self.assertIn("2026-11-14T10:20:48.765432+00:00",page)
        self.assertIn("0–0",page)
        self.assertIn("No public publication receipt recorded",page)
        self.assertIn("Shared data cutoff",page)
        self.assertIn("Result verification",page)
        self.assertIn("GMT",page)
        self.assertNotIn("paired-internals",''.join(pages.values()))
        self.assertNotIn("fit-parameters",''.join(pages.values()))
        self.assertNotIn("source_hashes",''.join(pages.values()))
        self.assertNotIn('style="',page)
        self.assertNotIn("Private ops",''.join(pages.values()))

    def test_independent_descriptive_record_zeros_and_exclusions(self):
        _,slates,_,_=load_product(self.config,self.pin)
        stats=record_stats(slates)
        self.assertEqual({key:stats[key] for key in ("issued","completed","outcome","exact","pending","unresolved","void")},{"issued":10,"completed":3,"outcome":1,"exact":1,"pending":5,"unresolved":1,"void":1})
        import math
        self.assertAlmostEqual(stats["log_loss"],(-2*math.log(.299997)-math.log(.500004))/3)
        self.assertEqual(record_stats(slates,"2025-26")["completed"],0)
        result=self.build()
        body=(self.root/"output/record.html").read_text(encoding="utf-8")
        self.assertIn("10 genuine saved forecasts",body)
        self.assertIn("5 pending",body)
        self.assertTrue(result["missing_logos"])

    def test_reviewed_correction_is_additive_and_forecast_stays_original(self):
        append_correction(self.config.parent/"issued/results.json")
        config=read_json(self.config);config["sources"][0]["results_sha256"]=digest(self.config.parent/"issued/results.json");write(self.config,config);self.pin=digest(self.config)
        self.build()
        body=(self.root/"output/match-2026-27-fictional-home-a--fictional-away-a.html").read_text(encoding="utf-8")
        self.assertIn("Factual correction history",body)
        self.assertIn("Previous fact: 0–0. Corrected fact: 1–0.",body)
        self.assertIn('data-probability="0.500004"',body)
        _,slates,_,_=load_product(self.config,self.pin)
        self.assertEqual(record_stats(slates)["outcome"],2)

    def test_tampered_forecast_recomputed_local_pin_fails_original_anchor(self):
        source=self.config.parent/"issued/issued_display.json"
        data=read_json(source)
        data["display"]["matches"][0]["forecast"]["probabilities"].update(home_win=.4,draw=.4,away_win=.2)
        from premonition_fc.storage import object_digest
        data["display_sha256"]=object_digest(data["display"])
        write(source,data)
        config=read_json(self.config)
        config["sources"][0]["input_sha256"]=digest(source)
        write(self.config,config)
        with self.assertRaisesRegex(BuildError,"original issue record"):
            build_product(self.config,self.root/"bad",digest(self.config))
        self.assertFalse((self.root/"bad").exists())

    def test_pinned_config_and_source_cannot_be_replaced(self):
        config=read_json(self.config)
        config["description"]="Replaced description"
        write(self.config,config)
        with self.assertRaisesRegex(BuildError,"independently pinned"):
            self.build()
        self.pin=digest(self.config)
        source=self.config.parent/"issued/issued_display.json"
        source.write_text(source.read_text()+" ",encoding="utf-8")
        with self.assertRaisesRegex(BuildError,"checksum changed"):
            self.build()

    def test_publication_receipts_preserve_individual_first_appearance(self):
        ids=[m["fixture_id"] for m in read_json(self.config.parent/"issued/issued_display.json")["display"]["matches"]]
        refs=[]
        for index,(fixtures,at) in enumerate(((ids[:5],"2026-11-15T12:00:00Z"),(ids[5:],"2026-11-16T12:00:00Z"))):
            receipt=self.config.parent/f"publication-{index}.json"
            write(receipt,{"schema_version":"premonition-fc.publication-receipt.v1","first_published_at_utc":at,"fixture_ids":fixtures,"public_url":"https://example.test/fictional-slate"})
            refs.append({"file":receipt.name,"sha256":digest(receipt)})
        config=read_json(self.config);config["sources"][0]["publication"]=refs;write(self.config,config)
        build_product(self.config,self.root/"published",digest(self.config))
        for suffix,at in (("a","2026-11-15T12:00:00Z"),("j","2026-11-16T12:00:00Z")):
            body=(self.root/f"published/match-2026-27-fictional-home-{suffix}--fictional-away-{suffix}.html").read_text(encoding="utf-8")
            self.assertIn(f'<dt>First public appearance</dt><dd><time datetime="{at}">',body)
        receipt=self.config.parent/refs[0]["file"]
        value=read_json(receipt);value["first_published_at_utc"]="2026-11-13T12:00:00Z";write(receipt,value)
        config["sources"][0]["publication"][0]["sha256"]=digest(receipt);write(self.config,config)
        with self.assertRaisesRegex(BuildError,"cannot precede original"):
            build_product(self.config,self.root/"retroactive-publication",digest(self.config))
        self.assertFalse((self.root/"retroactive-publication").exists())

    def test_paused_missed_empty_and_elapsed_schedule_remain_honest(self):
        self.build()
        root=self.root/"output"
        hub=(root/"index.html").read_text(encoding="utf-8")
        self.assertIn("Issue paused",hub)
        self.assertIn("The complete input checks",(root/"slate-2026-27-2026-12-01.html").read_text())
        self.assertIn("Result pending",hub)
        self.assertNotIn("In progress",hub)
        config=read_json(self.config);config["sources"]=[];config["windows"]=[]
        write(self.config,config)
        build_product(self.config,self.root/"empty",digest(self.config))
        self.assertIn("No saved forecasts yet",(self.root/"empty/index.html").read_text())
        self.assertIn("No saved slates",(self.root/"empty/archive.html").read_text())

    def test_duplicate_identity_private_paths_and_traversal_fail_before_output(self):
        original=read_json(self.config)
        variants=[]
        duplicate=deepcopy(original);duplicate["sources"]*=2;variants.append(duplicate)
        traversal=deepcopy(original);traversal["sources"][0]["input"]="../escape.json";variants.append(traversal)
        private=deepcopy(original);private["description"]=r"Saved at C:\Users\someone\private";variants.append(private)
        for config in variants:
            write(self.config,config)
            with self.assertRaises(BuildError):
                build_product(self.config,self.root/"invalid",digest(self.config))
            self.assertFalse((self.root/"invalid").exists())

    def test_logo_register_identity_rights_and_active_svg_rejection(self):
        folder=self.config.parent
        svg=folder/"club.svg"
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 20"><path d="M0 0h10v20H0z" fill="#123456"/></svg>')
        row={"id":"fictional-home-a","kind":"club","seasons":["2026-27"],"file":svg.name,"sha256":digest(svg),"source_url":"https://example.test/fictional-logo","asset_version":"Fictional offline test artwork","use_basis":"Fictional geometry for validation only","attribution":"Fictional test fixture","approval":"private_review"}
        register=folder/"logos.json";write(register,{"schema_version":"premonition-fc.logo-register.v1","assets":[row]})
        config=read_json(self.config);config["assets"]={"file":register.name,"sha256":digest(register)};write(self.config,config);self.pin=digest(self.config)
        with self.assertRaisesRegex(BuildError,"publication rights"):
            self.build()
        result=self.build("review",asset_use="private-review")
        self.assertTrue(any(f.startswith("logos/") for f in result["files"]))
        page=(self.root/"review/index.html").read_text(encoding="utf-8")
        self.assertIn('alt="" width="48" height="48"',page)
        self.assertIn("Fictional Home A",page)
        for payload in ('<script>alert(1)</script>','<image href="https://evil.test/image.png"/>','<path onload="alert(1)"/>','<path fill="url(https://evil.test/x)"/>'):
            svg.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 20">{payload}</svg>')
            row["sha256"]=digest(svg);write(register,{"schema_version":"premonition-fc.logo-register.v1","assets":[row]})
            config["assets"]["sha256"]=digest(register);write(self.config,config)
            with self.assertRaises(BuildError):
                build_product(self.config,self.root/"active",digest(self.config),asset_use="private-review")
            self.assertFalse((self.root/"active").exists())

    def test_determinism_and_existing_output_preservation(self):
        a=self.build("a");b=self.build("b")
        self.assertEqual(a["files"],b["files"])
        self.assertEqual({n:(self.root/"a"/n).read_bytes() for n in a["files"]},{n:(self.root/"b"/n).read_bytes() for n in b["files"]})
        with self.assertRaisesRegex(BuildError,"existing output is preserved"):
            self.build("a")
        worktree=self.root/"worktree";worktree.mkdir();(worktree/".git").write_text("gitdir: external")
        with self.assertRaisesRegex(BuildError,"outside Git worktrees"):
            build_product(self.config,worktree/"output",self.pin)

    def test_london_zone_boundaries(self):
        self.assertIn("GMT",london("2026-03-29T00:30:00Z"))
        self.assertIn("02:30 BST",london("2026-03-29T01:30:00Z"))
        self.assertIn("BST",london("2026-10-25T00:30:00Z"))
        self.assertIn("GMT",london("2026-10-25T01:30:00Z"))

    def test_suspended_is_explicit_reviewed_fact_with_no_score_or_marks(self):
        results=self.config.parent/"issued/results.json"
        change_review(results,lambda review:review["results"][6].update(status="suspended"))
        config=read_json(self.config);config["sources"][0]["results_sha256"]=digest(results);write(self.config,config)
        build_product(self.config,self.root/"suspended",digest(self.config))
        page=(self.root/"suspended/match-2026-27-fictional-home-g--fictional-away-g.html").read_text(encoding="utf-8")
        self.assertIn("Suspended · under review",page)
        self.assertNotIn("data-actual-score",page)
        self.assertNotIn('data-mark="',page)
        _,slates,_,_=load_product(self.config,digest(self.config))
        self.assertEqual(record_stats(slates)["unresolved"],2)

    def test_top_level_configuration_symlink_is_rejected(self):
        alias=self.root/"aliased-publication.json"
        try:
            alias.symlink_to(self.config)
        except (OSError,NotImplementedError):
            if os.name != "nt":
                raise
            alias_folder=self.root/"aliased-bundle"
            subprocess.run(["cmd","/c","mklink","/J",str(alias_folder),str(self.config.parent)],capture_output=True,check=True)
            alias=alias_folder/self.config.name
        try:
            with self.assertRaisesRegex(BuildError,"symlinks or junctions"):
                build_product(alias,self.root/"alias-output",self.pin)
            if alias.name == self.config.name:
                with self.assertRaisesRegex(BuildError,"symlinks or junctions"):
                    build_product(self.config,alias.parent/"new-output",self.pin)
        finally:
            if alias.name == self.config.name:
                os.rmdir(alias.parent)
            else:
                alias.unlink()
        self.assertFalse((self.root/"alias-output").exists())
        self.assertEqual(digest(self.config),self.pin)

    def test_long_append_only_correction_history_preserves_original_forecast(self):
        from datetime import datetime,timedelta,timezone
        from premonition_fc.storage import object_digest
        results=self.config.parent/"issued/results.json"
        manifest=read_json(results)
        previous=read_json(results.parent/manifest["reviews"][-1]["file"])
        for revision in range(30):
            current=deepcopy(previous)
            current["previous_review_sha256"]=manifest["reviews"][-1]["sha256"]
            stamp=datetime(2026,11,25,10,0,tzinfo=timezone.utc)+timedelta(minutes=revision)
            current.update(reviewed_at_utc=stamp.isoformat(),snapshot_as_of_utc=(stamp+timedelta(seconds=30)).isoformat())
            row=current["results"][0]
            row.update(actual_full_time={"home_goals":revision%2+1,"away_goals":0},verified_at_utc=stamp.isoformat(),correction={"previous_result_sha256":object_digest(previous["results"][0]),"reason":f"Fictional correction version {revision+1}."})
            filename=f"correction-{revision+1}.json";write(results.parent/filename,current)
            manifest["reviews"].append({"file":filename,"sha256":digest(results.parent/filename)})
            previous=current
        write(results,manifest)
        config=read_json(self.config);config["sources"][0]["results_sha256"]=digest(results);write(self.config,config)
        build_product(self.config,self.root/"long-history",digest(self.config))
        body=(self.root/"long-history/match-2026-27-fictional-home-a--fictional-away-a.html").read_text(encoding="utf-8")
        self.assertEqual(body.count("Previous fact:"),30)
        self.assertIn("Fictional correction version 30.",body)
        self.assertIn('data-probability="0.500004"',body)

    def test_full_seasons_twenty_fixture_slate_and_archive_capacity(self):
        config=save_product(self.root/"capacity",history=True)
        result=build_product(config,self.root/"large",digest(config))
        self.assertEqual(result["matches"],770)
        self.assertEqual(result["slates"],41)
        self.assertEqual(len(list((self.root/"large").glob("match-2025-26-*.html"))),380)
        self.assertEqual(len(list((self.root/"large").glob("match-2024-25-*.html"))),380)
        body=(self.root/"large/slate-2025-26-2025-08-12.html").read_text()
        self.assertEqual(body.count('data-fixture-id="'),20)
        self.assertLess((self.root/"large/index.html").stat().st_size,100_000)
        _,slates,_,_=load_product(config,digest(config))
        self.assertEqual(record_stats(slates)["completed"],3)


if __name__=="__main__":
    unittest.main()
