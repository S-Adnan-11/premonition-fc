# Premonition local releases

These commands verify and package existing static output. They do not deploy, register hosting, run a model or contact a data provider. Use the project's locked Python environment and keep all output outside Git worktrees.

```powershell
python -B -m premonition_release verify --site D:\football-review\built
python -B -m premonition_release package --site D:\football-review\built --output D:\football-review\candidate --source-sha <full-tested-git-sha> --allowlist D:\football-review\public-files.json
python -B -m premonition_release verify --site D:\football-review\candidate
python -B -m premonition_release preview --site D:\football-review\candidate --port 8765
```

Open `http://127.0.0.1:8765/`. The preview listens only on loopback, accepts loopback Host headers and serves only verified manifest members held in memory. It applies the proposed CSP, MIME, referrer, framing, permissions and cache headers. Stop it with Ctrl+C. A future host must apply the supplied `_headers` policy in its supported configuration format; local checks cannot certify a host that has not been selected.

The package contains `public/`, `release-manifest.json` and `README.txt`. Serve only `public/`; `_headers` is host configuration and is withheld by the local preview. The manifest contains the source identity and each public file's hash, size, MIME and deterministic gzip size. It contains no local timestamps or input paths. Package generation validates all files before atomically renaming a fresh staging directory into place. An existing output is preserved.

The verifier accepts the documented product routes, historical slate pages, shared styles, content-hashed scripts/styles and self-hosted logo assets. It rejects unexpected files, private field/path patterns, broken links/fragments, external resources, inline browser execution, active SVG, traversal and link/junction/hardlink inputs. Packaging requires `--allowlist <json-file>` containing the exact array of paths returned by the builder. An independent canary can also be supplied through the Python API's `forbidden_values` argument. These checks complement source and browser review; pattern matching is not a general vulnerability proof.

The main index plus all shared assets, excluding the optional licensed font, must remain within 200,000 deterministic gzip bytes. This conservative budget includes all packaged logos. Content-hashed assets receive long-lived immutable cache headers. HTML and unversioned assets require revalidation. No inline or third-party script/style exception is included in CSP.

## Local selection and rollback

```powershell
python -B -m premonition_release promote --package D:\football-review\candidate --releases D:\football-review\selected --name candidate-1
```

Selection copies and revalidates a version, then atomically replaces `current.json`. The pointer records the manifest pin and previous version. An operating-system lock rejects overlapping promotions and releases automatically if a process exits. Old versions remain intact. Failure before pointer replacement preserves the previous selection; a copied unselected version can be inspected and retained. To roll back, promote the earlier verified package under a fresh version name. Never modify a selected version in place.

## Private recovery

```powershell
python -B -m premonition_release backup --database D:\football-review\ledger.sqlite --output D:\football-review\backup.sqlite
python -B -m premonition_release restore --backup D:\football-review\backup.sqlite --backup-sha256 <independently-retained-backup-pin> --output D:\football-review\restored.sqlite
python -B -m premonition_release snapshot --input-root D:\football-review\accepted --index D:\football-review\input-pins.json --output D:\football-review\input-backup
python -B -m premonition_release restore-inputs --backup D:\football-review\input-backup --manifest-sha256 <independently-retained-manifest-pin> --output D:\football-review\recovered
```

Database backup uses SQLite's online backup API against a read-only source and verifies the destination with `integrity_check`. It includes committed WAL data, excludes uncommitted transactions and writes a standalone backup. Restore checks an independently retained pin and uses the same API into a fresh destination. SQLite structural integrity does not establish sporting/event integrity: run the existing version-appropriate native export/verification against the restored database before resuming operations. Keep the original database untouched.

`input-pins.json` is an explicit mapping of relative paths to independently reviewed SHA-256 values. Snapshot copies only those files, excluding configuration/credential paths and live SQLite/WAL/SHM. Restored inputs appear under `recovered/inputs/`. Rebuild using the same tested source, locked runtime, original event anchor and accepted input pins, with network unavailable; compare the rebuilt public manifest and bytes. A new adjoining local checksum is not a replacement for the independent forecast anchor.

Capture command JSON receipts privately. They distinguish successful packaging/selection/recovery from failure and never include arbitrary source values or absolute paths. The selected artifact and manifest are deterministic; a private operator receipt supplies execution timing.

```powershell
python -B -m unittest discover -s release_tests -v
```

The suite exercises the normal CLI, deterministic bytes, public inventory and canary boundaries, script/SVG/URL defenses, Windows junctions, hardlinks, concurrent process lock/crash release, promotion failure, loopback headers and hidden files, WAL-consistent backup, independent restore pins and input recovery. Browser layout, logo rights and native trial semantics are verified by their own suites and release evidence.
