"""Fictional package, browser boundary and crash/recovery acceptance checks."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from unittest.mock import patch

from premonition_release import core
from premonition_release.core import ReleaseError, package, promote, sha256, verify, verify_package
from premonition_release.preview import preview_server
from premonition_release.recovery import database_backup, database_restore, restore_inputs, snapshot


SHA = "a" * 40
CSS = "premonition-123456abcdef.css"
JS = "premonition-abcdef123456.js"
HTML = ('<!doctype html><html lang="en"><head><title>Premonition</title>'
        f'<link rel="stylesheet" href="{CSS}"><script src="{JS}" defer></script>'
        '</head><body><main id="content"><h1>Saved predictions</h1>'
        '<a href="match-2026-27-north--south.html">North v South</a>'
        '<a href="https://www.premierleague.com/">League source</a>'
        '<details><summary>Prediction</summary>Draw 38.5%</details></main></body></html>')


def tree(path):
    return {p.relative_to(path).as_posix():p.read_bytes() for p in path.rglob("*") if p.is_file()}


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="premonition-release-test-")
        self.root = Path(self.tmp.name)
        self.site = self.root/"site"
        self.site.mkdir()
        self.write("index.html", HTML)
        self.write("match-2026-27-north--south.html", '<!doctype html><html lang="en"><head><title>North v South</title></head><body><main><h1>North v South</h1><a href="index.html#content">Slate</a></main></body></html>')
        self.write(CSS, "body{color:#172220;background:#fff} :focus-visible{outline:3px solid #146746}")
        self.write(JS, "document.querySelector('main').dataset.ready = 'true';\n")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        path=self.site/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(text,encoding="utf-8")

    def make(self, name="package"):
        result=self.root/name
        package(self.site,result,SHA,expected_files=list(tree(self.site)))
        return result

    def test_deterministic_package_inventory_and_budget(self):
        one,two=self.make("one"),self.make("two")
        self.assertEqual(tree(one),tree(two))
        result=verify_package(one)
        self.assertEqual(result["source_sha"],SHA)
        self.assertEqual({i["path"] for i in result["files"]},set(tree(self.site)))
        self.assertLess(result["initial_gzip_bytes"],200_000)
        self.assertNotIn("generated_at",json.dumps(result))
        (one/"public/index.html").write_text(HTML+"tampered",encoding="utf-8")
        with self.assertRaises(ReleaseError): verify_package(one)

    def test_release_metadata_and_lock_cannot_import_linked_private_content(self):
        source=self.make()
        private=self.root/"private.txt"
        private.write_text("fictional-private-evidence",encoding="utf-8")
        (source/"README.txt").unlink()
        os.link(private,source/"README.txt")
        with self.assertRaises(ReleaseError): verify_package(source)
        (source/"README.txt").unlink()
        (source/"README.txt").write_text("unexpected copied private notes",encoding="utf-8")
        with self.assertRaises(ReleaseError): verify_package(source)
        # A lock path must be checked before opening it, including directory aliases.
        linked=self.root/"linked-lock"
        try:
            linked.symlink_to(private)
        except OSError:
            # The directory junction exercise below covers this Windows path component.
            linked=self.root/"linked-lock-dir"
            real=self.root/"real-lock-dir"
            real.mkdir()
            subprocess.run(["cmd","/c","mklink","/J",str(linked),str(real)],capture_output=True,check=True)
            linked=linked/"promotion.lock"
        try:
            with self.assertRaises(ReleaseError):
                with core.exclusive_lock(linked): pass
            self.assertEqual(private.read_text(),"fictional-private-evidence")
        finally:
            if linked.name == "promotion.lock": os.rmdir(linked.parent)
            else: linked.unlink()
        empty=self.root/"other-empty-file"
        empty.write_bytes(b"")
        hardlink=self.root/"hardlinked-lock"
        os.link(empty,hardlink)
        with self.assertRaises(ReleaseError):
            with core.exclusive_lock(hardlink): pass
        self.assertEqual(empty.read_bytes(),b"")

    def test_normal_cli_package_and_verify(self):
        output=self.root/"cli-package"
        inventory=self.root/"files.json"
        inventory.write_text(json.dumps(list(tree(self.site))),encoding="utf-8")
        run=subprocess.run([sys.executable,"-B","-m","premonition_release","package","--site",str(self.site),"--output",str(output),"--source-sha",SHA,"--allowlist",str(inventory)],capture_output=True,text=True)
        self.assertEqual(run.returncode,0,run.stdout+run.stderr)
        self.assertEqual(json.loads(run.stdout)["status"],"pass")
        run=subprocess.run([sys.executable,"-B","-m","premonition_release","verify","--site",str(output)],capture_output=True,text=True)
        self.assertEqual(run.returncode,0,run.stdout+run.stderr)
        self.assertEqual(json.loads(run.stdout)["result"]["source_sha"],SHA)

    def test_public_allowlist_and_exact_builder_inventory(self):
        for name in ("operator-status.html","events.json",".env","forecast.sqlite","reports/log.txt"):
            path=self.site/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text("private fictional content",encoding="utf-8")
            with self.subTest(name=name),self.assertRaises(ReleaseError): verify(self.site)
            path.unlink()
        with self.assertRaises(ReleaseError): verify(self.site,expected_files=["index.html"])
        with self.assertRaises(ReleaseError): package(self.site,self.root/"no-list",SHA)

    def test_untrusted_markup_resources_and_browser_sinks_fail(self):
        payloads = ('<script>alert(1)</script>', '<img src="https://attacker.test/leak">',
                    '<a href="javascript:alert(1)">Click</a>', '<img src="favicon.svg" onerror="alert(1)">',
                    '<iframe src="index.html"></iframe>', '<p style="color:red">inline</p>',
                    '<meta http-equiv="refresh" content="0;url=https://attacker.test">')
        for payload in payloads:
            self.write("index.html",HTML.replace("</main>",payload+"</main>"))
            with self.subTest(payload=payload),self.assertRaises(ReleaseError): verify(self.site)
        self.write("index.html",HTML)
        self.write(JS,"document.body.innerHTML = location.hash;")
        with self.assertRaises(ReleaseError): verify(self.site)
        self.write(JS,"fetch('https://attacker.test');")
        with self.assertRaises(ReleaseError): verify(self.site)

    def test_escaped_text_and_independent_secret_canary(self):
        self.write("index.html",HTML.replace("Saved predictions","&lt;script&gt;inert&lt;/script&gt;"))
        verify(self.site)
        canary="fictional-private-token-DO-NOT-EMIT"
        self.write("index.html",HTML.replace("Saved predictions",canary))
        with self.assertRaisesRegex(ReleaseError,"private canary"):
            package(self.site,self.root/"rejected",SHA,expected_files=list(tree(self.site)),forbidden_values=[canary])
        self.assertFalse((self.root/"rejected").exists())
        self.write("index.html",HTML.replace("Saved predictions",r"C:\private\evidence.json"))
        with self.assertRaises(ReleaseError): verify(self.site)

    def test_broken_links_fragments_css_and_encoded_paths(self):
        for value in ("missing.html","index.html#missing","%2e%2e/private.html","%252e%252e/private.html","https://attacker.test/file.js"):
            tag = f'<script src="{value}"></script>' if value.endswith("file.js") else f'<a href="{value}">link</a>'
            self.write("index.html",HTML.replace("</main>",tag+"</main>"))
            with self.subTest(value=value),self.assertRaises(ReleaseError): verify(self.site)
        self.write("index.html",HTML)
        self.write(CSS,"body{background:url(https://attacker.test/a.png)}")
        with self.assertRaises(ReleaseError): verify(self.site)

    def test_active_svg_is_rejected(self):
        bad = ('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
               '<svg xmlns="http://www.w3.org/2000/svg"><use href="https://attacker.test/icon.svg#x"/></svg>',
               '<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///private">]><svg>&x;</svg>',
               '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>')
        for value in bad:
            self.write("favicon.svg",value)
            with self.subTest(value=value),self.assertRaises(ReleaseError): verify(self.site)
        self.write("favicon.svg",'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><path fill="#123456" d="M0 0h64v64H0z"/></svg>')
        verify(self.site)

    def test_output_worktree_existing_and_hardlink_defenses(self):
        output=self.root/"existing"
        output.mkdir()
        (output/"keep").write_text("last good",encoding="utf-8")
        with self.assertRaises(ReleaseError): package(self.site,output,SHA,expected_files=list(tree(self.site)))
        self.assertEqual((output/"keep").read_text(),"last good")
        repo=self.root/"worktree"
        repo.mkdir()
        (repo/".git").write_text("gitdir: fictional",encoding="utf-8")
        with self.assertRaises(ReleaseError): package(self.site,repo/"output",SHA,expected_files=list(tree(self.site)))
        with self.assertRaises(ReleaseError): package(self.site,self.root/"staging"/".."/"traversed",SHA,expected_files=list(tree(self.site)))
        link=self.site/"styles.css"
        os.link(self.site/CSS,link)
        with self.assertRaises(ReleaseError): verify(self.site)
        link.unlink()

    def test_directory_symlink_or_junction_is_rejected(self):
        link=self.root/"linked-site"
        try:
            link.symlink_to(self.site,target_is_directory=True)
        except OSError:
            # Windows junctions do not require developer mode or symlink privileges.
            if os.name != "nt": raise
            command = ["cmd", "/c", "mklink", "/J", str(link),str(self.site)]
            create=subprocess.run(command,capture_output=True,text=True)
            if create.returncode: self.skipTest("No host privilege to create symlink/junction")
        try:
            with self.assertRaises(ReleaseError): verify(link)
        finally:
            if hasattr(link,"is_junction") and link.is_junction(): os.rmdir(link)
            else: link.unlink()

    def test_source_change_mid_package_never_promotes(self):
        original=core.verify
        def mutate(*args,**kwargs):
            review=original(*args,**kwargs)
            self.write("index.html",HTML+"changed")
            return review
        with patch.object(core,"verify",side_effect=mutate),self.assertRaises(ReleaseError):
            package(self.site,self.root/"changed",SHA,expected_files=list(tree(self.site)))
        self.assertFalse((self.root/"changed").exists())

    def test_promotion_failure_preserves_previous_and_old_versions(self):
        source=self.make()
        releases=self.root/"releases"
        first=promote(source,releases,"first")
        before=(releases/"current.json").read_bytes()
        with patch.object(core.shutil,"copytree",side_effect=OSError("fictional disk full")),self.assertRaises(OSError):
            promote(source,releases,"failed")
        self.assertEqual((releases/"current.json").read_bytes(),before)
        second=promote(source,releases,"second")
        self.assertEqual(second["previous_version"],first["version"])
        self.assertTrue((releases/"first/public/index.html").exists())
        with self.assertRaises(ReleaseError): promote(source,releases,"second")
        rollback=promote(releases/"first",releases,"rollback-first")
        self.assertEqual(rollback["previous_version"],"second")
        self.assertEqual(tree(releases/"first"),tree(releases/"rollback-first"))
        with self.assertRaises(ReleaseError): promote(source,source/"nested-releases","recursive")
        self.assertFalse((source/"nested-releases").exists())

    def test_process_lock_blocks_overlap_and_recovers_after_crash(self):
        source=self.make()
        releases=self.root/"releases"
        releases.mkdir()
        script="from premonition_release.core import exclusive_lock; import sys;\nwith exclusive_lock(sys.argv[1]):\n print('locked', flush=True)\n sys.stdin.read()\n"
        child=subprocess.Popen([sys.executable,"-B","-c",script,str(releases/"promotion.lock")],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(),"locked")
            with self.assertRaises(ReleaseError): promote(source,releases,"blocked")
        finally:
            child.kill()
            child.communicate(timeout=10)
        self.assertEqual(promote(source,releases,"after-crash")["version"],"after-crash")

    def test_loopback_headers_manifest_and_private_requests(self):
        self.write("404.html",HTML.replace("Saved predictions","Find a saved match"))
        source=self.make()
        server=preview_server(source,0)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        def request(path,host=None,method="GET"):
            conn=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=10)
            conn.request(method,path,headers={} if host is None else {"Host":host})
            response=conn.getresponse()
            result=(response.status,dict(response.getheaders()),response.read())
            conn.close()
            return result
        try:
            status,headers,body=request("/")
            self.assertEqual(status,200)
            self.assertIn(b"Saved predictions",body)
            self.assertEqual(headers["Content-Security-Policy"],core.CSP)
            self.assertNotIn("unsafe-inline",headers["Content-Security-Policy"])
            self.assertEqual(request("/"+CSS)[1]["Cache-Control"],"public, max-age=31536000, immutable")
            self.assertEqual(request("/",method="HEAD")[2],b"")
            for path in ("/_headers","/release-manifest.json","/../private.txt","/%2e%2e/private.txt","/public/index.html"):
                self.assertEqual(request(path)[0],404,path)
            self.assertEqual(request("/",host="attacker.test")[0],403)
            self.assertNotIn(str(source).encode(),request("/missing")[2])
            missing_status,missing_headers,missing_body=request("/missing-match.html")
            self.assertEqual(missing_status,404)
            self.assertIn(b"Find a saved match",missing_body)
            self.assertTrue(missing_headers["Content-Type"].startswith("text/html"))
            self.assertEqual(missing_headers["Content-Security-Policy"],core.CSP)
            self.assertEqual(request("/missing-match.html",method="HEAD")[2],b"")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=10)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="premonition-recovery-test-")
        self.root=Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_native_sqlite_backup_includes_committed_wal_and_fresh_restore(self):
        source=self.root/"live.sqlite"
        with closing(sqlite3.connect(source)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, digest TEXT NOT NULL)")
            writer.execute("INSERT INTO events VALUES (1,'original')")
            writer.commit()
            writer.execute("INSERT INTO events VALUES (2,'not committed')")
            original_main=source.read_bytes()
            receipt=database_backup(source,self.root/"backup.sqlite")
            self.assertEqual(source.read_bytes(),original_main)
            writer.rollback()
        result=database_restore(self.root/"backup.sqlite",self.root/"restored.sqlite",receipt["backup_sha256"])
        self.assertEqual(result["integrity"],"ok")
        with closing(sqlite3.connect(self.root/"restored.sqlite")) as restored:
            self.assertEqual(restored.execute("SELECT * FROM events").fetchall(),[(1,"original")])
        with self.assertRaises(ReleaseError): database_restore(self.root/"backup.sqlite",self.root/"restored.sqlite",receipt["backup_sha256"])
        with self.assertRaises(ReleaseError): database_restore(self.root/"backup.sqlite",self.root/"bad.sqlite","0"*64)
        self.assertFalse((self.root/"bad.sqlite").exists())

    def test_input_snapshot_restore_and_independent_pin(self):
        inputs=self.root/"inputs"
        (inputs/"proof").mkdir(parents=True)
        (inputs/"proof/display.json").write_text('{"fixture":"fictional"}',encoding="utf-8")
        (inputs/"build.py").write_text("print('fictional offline builder')",encoding="utf-8")
        pins={p.relative_to(inputs).as_posix():sha256(p.read_bytes()) for p in inputs.rglob("*") if p.is_file()}
        receipt=snapshot(inputs,pins,self.root/"backup")
        restored=self.root/"restored"
        restore_inputs(self.root/"backup",restored,receipt["manifest_sha256"])
        self.assertEqual(tree(inputs),tree(restored/"inputs"))
        (self.root/"backup/inputs/proof/display.json").write_text("tampered",encoding="utf-8")
        with self.assertRaises(ReleaseError): restore_inputs(self.root/"backup",self.root/"rejected",receipt["manifest_sha256"])
        self.assertFalse((self.root/"rejected").exists())
        for name in ("../escape.json",".env","config/private.json","ledger.sqlite"):
            with self.subTest(name=name),self.assertRaises(ReleaseError): snapshot(inputs,{name:"0"*64},self.root/"unsafe")


if __name__ == "__main__":
    unittest.main()
