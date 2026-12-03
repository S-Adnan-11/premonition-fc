"""Strict public inventories and atomic local release selection."""
from __future__ import annotations

from contextlib import contextmanager
import gzip
import hashlib
from html.parser import HTMLParser
import json
import mimetypes
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import tempfile
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET


class ReleaseError(ValueError):
    """The selected inputs cannot form a safe local release."""


VERSION = "premonition.static-release.v1"
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
       "font-src 'self'; connect-src 'none'; object-src 'none'; base-uri 'none'; "
       "form-action 'none'; frame-ancestors 'none'")
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Resource-Policy": "same-origin",
}
PAGE = r"(?:index|archive|record|method|404|slate-[a-zA-Z0-9-]+|match-[a-z0-9-]+)\.html"
ASSET = r"(?:styles\.css|favicon\.svg|barlow-condensed-semibold\.ttf|barlow-condensed-OFL\.txt|premonition-[0-9a-f]{12}\.(?:css|js)|logos/[a-z0-9-]+-[0-9a-f]{12}\.(?:svg|png|webp))"
PUBLIC_NAME = re.compile(r"(?:" + PAGE + "|" + ASSET + r")\Z")
PRIVATE_TEXT = re.compile(
    r"(?<![A-Za-z])[A-Za-z]:[\\/]|/(?:Users|home|workspace)/|"
    r"(?:api[_-]?key|raw_payload|source_hashes|models\.joblib|BEGIN (?:RSA |OPENSSH )?PRIVATE KEY)|"
    r"(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})", re.I)
SCRIPT_SINK = re.compile(r"\b(?:eval\s*\(|Function\s*\(|document\.write\s*\(|innerHTML|outerHTML|insertAdjacentHTML\s*\(|fetch\s*\(|XMLHttpRequest|WebSocket\s*\()")
RELEASE_README = (
    "Premonition static release\n\nServe only public/. Apply public/_headers using the selected host's header configuration.\n"
    "Preview: python -B -m premonition_release preview --site <this-package> --port 8765\n"
    "Verify: python -B -m premonition_release verify --site <this-package>\n"
    "Rollback: promote an earlier verified package under a new local version name.\n"
    "Rebuild: use the exact source_sha and independently pinned accepted inputs.\n"
    "This bundle is a local artifact; it has not been deployed.\n")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def load_json(path):
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ReleaseError("Duplicate JSON key")
            value[key] = item
        return value
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ReleaseError("Nonfinite JSON value")))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ReleaseError("Cannot read release JSON") from exc


def checked_path(path, *, fresh=False, outside_git=False):
    """Check every original component before resolving links or junctions away."""
    if ".." in Path(path).parts:
        raise ReleaseError("Parent traversal is prohibited")
    path = Path(os.path.abspath(os.fspath(path)))
    for part in (path, *path.parents):
        if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
            raise ReleaseError("Links and junctions are not allowed")
        if outside_git and (part/".git").exists():
            raise ReleaseError("Operational output must be outside Git worktrees")
    if fresh and path.exists():
        raise ReleaseError("Use a fresh output; existing state is preserved")
    return path.resolve()


def relative_name(name):
    if not isinstance(name, str) or not name or "\\" in name or "%" in name:
        raise ReleaseError("Invalid relative file name")
    path = PurePosixPath(name)
    if path.is_absolute() or any(p in ("", ".", "..") for p in name.split("/")) or ":" in name:
        raise ReleaseError("Unsafe relative file name")
    return name


def local_reference(page, value, *, resource=False):
    if not isinstance(value, str) or any(ord(c) < 32 for c in value) or "\\" in value:
        raise ReleaseError("Unsafe URL")
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc:
        if not resource and parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
            return None
        raise ReleaseError("External resources and unsafe URL schemes are prohibited")
    if parsed.query:
        raise ReleaseError("Static references must not contain queries")
    decoded = unquote(parsed.path)
    if "%" in decoded or "\\" in decoded or ":" in decoded or decoded.startswith("//"):
        raise ReleaseError("Unsafe encoded URL")
    target = decoded.lstrip("/") if decoded.startswith("/") else posixpath.join(posixpath.dirname(page), decoded)
    if not decoded:
        target = page
    if target.endswith("/"):
        target += "index.html"
    target = posixpath.normpath(target)
    relative_name(target)
    return target, unquote(parsed.fragment)


class PageParser(HTMLParser):
    def __init__(self, page):
        super().__init__(convert_charrefs=True)
        self.page, self.ids, self.references, self.scripts = page, set(), [], []
        self.script = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("iframe", "object", "embed", "base"):
            raise ReleaseError("Active embedded content is prohibited")
        if any(name.lower().startswith("on") or name.lower() == "style" for name in attrs):
            raise ReleaseError("Inline event handlers and styles are prohibited")
        if "id" in attrs:
            if attrs["id"] in self.ids:
                raise ReleaseError("Duplicate HTML identity")
            self.ids.add(attrs["id"])
        if tag == "style":
            raise ReleaseError("Inline styles are prohibited")
        if tag == "script":
            if not attrs.get("src"):
                raise ReleaseError("Inline scripts are prohibited")
            self.script = True
        for key in ("src", "href", "poster", "action"):
            if key in attrs:
                resource = key != "href" or tag != "a"
                ref = local_reference(self.page, attrs[key], resource=resource)
                if ref:
                    self.references.append((ref, resource))
        if "srcset" in attrs:
            raise ReleaseError("Use explicit self-hosted image sources")
        if tag == "meta" and attrs.get("http-equiv", "").lower() == "refresh":
            raise ReleaseError("Automatic document redirects are prohibited")

    def handle_endtag(self, tag):
        if tag == "script":
            self.script = False

    def handle_data(self, data):
        if self.script and data.strip():
            raise ReleaseError("Inline script bodies are prohibited")


def inspect_svg(data):
    if b"<!" in data:
        raise ReleaseError("SVG declarations/entities are prohibited")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ReleaseError("Invalid SVG") from exc
    tags = {"svg", "g", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "title", "desc", "defs", "linearGradient", "radialGradient", "stop", "clipPath", "mask", "use", "symbol"}
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] not in tags:
            raise ReleaseError("Unsafe SVG element")
        for key, value in el.attrib.items():
            key = key.rsplit("}", 1)[-1]
            if key.lower().startswith("on") or key in ("style", "src"):
                raise ReleaseError("Unsafe SVG attribute")
            if key == "href" and not re.fullmatch(r"#[A-Za-z0-9_-]+", value):
                raise ReleaseError("External SVG references are prohibited")
            if re.search(r"(?:javascript:|https?:|data:|//)", value, re.I):
                raise ReleaseError("Unsafe SVG reference")
            if "url(" in value and not re.fullmatch(r"url\(#[A-Za-z0-9_-]+\)", value):
                raise ReleaseError("Unsafe SVG paint reference")


def verify(site, *, expected_files=None, forbidden_values=()):
    """Verify a raw builder output using exact names, inert content and local links."""
    root = checked_path(site)
    if not root.is_dir():
        raise ReleaseError("Missing static output directory")
    found = {}
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in [*dirs, *files]:
            checked_path(Path(directory)/name)
        for name in files:
            path = Path(directory)/name
            relative = path.relative_to(root).as_posix()
            if relative == "_headers":
                if path.read_text(encoding="utf-8") != header_template():
                    raise ReleaseError("Unexpected headers configuration")
                continue
            if not PUBLIC_NAME.fullmatch(relative):
                raise ReleaseError("File is outside the public allowlist")
            if path.stat().st_nlink != 1:
                raise ReleaseError("Hard-linked public files are prohibited")
            found[relative] = path.read_bytes()
    if "index.html" not in found:
        raise ReleaseError("Missing static index")
    if expected_files is not None and set(found) != set(expected_files):
        raise ReleaseError("Static output differs from explicit file inventory")
    parsed, references = {}, []
    for name, data in found.items():
        if len(data) > 5_000_000:
            raise ReleaseError("Public file exceeds the bounded size limit")
        if any(value and (value.encode() if isinstance(value, str) else value) in data for value in forbidden_values):
            raise ReleaseError("A private canary reached public output")
        suffix = Path(name).suffix
        if suffix in (".html", ".css", ".js", ".svg", ".txt"):
            try:
                text = data.decode("utf-8")
            except UnicodeError as exc:
                raise ReleaseError("Public text must be UTF-8") from exc
            if PRIVATE_TEXT.search(text):
                raise ReleaseError("Private material reached public output")
        if suffix == ".html":
            parser = PageParser(name)
            parser.feed(text)
            parser.close()
            parsed[name] = parser
            references.extend((name, ref, resource) for ref, resource in parser.references)
        elif suffix == ".css":
            if re.search(r"@import|expression\s*\(|-moz-binding", text, re.I):
                raise ReleaseError("Unsafe CSS resource or execution")
            for value in re.findall(r"url\(\s*['\"]?([^)'\"\s]+)", text, re.I):
                ref = local_reference(name, value, resource=True)
                if ref:
                    references.append((name, ref, True))
        elif suffix == ".js" and SCRIPT_SINK.search(text):
            raise ReleaseError("Unexpected browser execution or network sink")
        elif suffix == ".svg":
            inspect_svg(data)
        elif suffix == ".png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ReleaseError("Invalid PNG asset")
        elif suffix == ".webp" and not (data.startswith(b"RIFF") and data[8:12] == b"WEBP"):
            raise ReleaseError("Invalid WebP asset")
        elif suffix == ".ttf" and not data.startswith((b"\x00\x01\x00\x00", b"OTTO")):
            raise ReleaseError("Invalid font asset")
        elif suffix == ".txt" and "SIL OPEN FONT LICENSE" not in text:
            raise ReleaseError("Unexpected font license document")
    if "barlow-condensed-semibold.ttf" in found and "barlow-condensed-OFL.txt" not in found:
        raise ReleaseError("The optional font must retain its license")
    for page, (target, fragment), resource in references:
        if target not in found:
            raise ReleaseError("Broken local static reference")
        if fragment and target in parsed and fragment not in parsed[target].ids:
            raise ReleaseError("Broken document fragment")
        if resource and Path(target).suffix == ".html":
            raise ReleaseError("Resource must reference an asset")
    inventory = [{"path": name, "sha256": sha256(data), "bytes": len(data),
                  "gzip_bytes": len(gzip.compress(data, mtime=0)),
                  "content_type": mimetypes.guess_type(name)[0] or "application/octet-stream"}
                 for name, data in sorted(found.items())]
    # This is deliberately conservative: count every shared asset, not only the first viewport.
    initial = sum(i["gzip_bytes"] for i in inventory if (i["path"] == "index.html" or not i["path"].endswith(".html")) and not i["path"].endswith(".ttf"))
    if initial > 200_000:
        raise ReleaseError("Initial compressed page/assets exceed 200 KB")
    return {"files": inventory, "initial_gzip_bytes": initial, "local_references": len(references)}


def header_template():
    lines = ["/*", *("  " + k + ": " + v for k, v in HEADERS.items()),
             "  Cache-Control: public, max-age=0, must-revalidate", ""]
    lines.extend(["/premonition-*", "  Cache-Control: public, max-age=31536000, immutable", "",
                  "/logos/*", "  Cache-Control: public, max-age=31536000, immutable", ""])
    return "\n".join(lines)


def cache_control(name):
    if re.fullmatch(r"premonition-[0-9a-f]{12}\.(?:css|js)", name) or name.startswith("logos/"):
        return "public, max-age=31536000, immutable"
    return "public, max-age=0, must-revalidate"


def package(site, output, source_sha, *, expected_files=None, forbidden_values=()):
    if not re.fullmatch(r"[0-9a-f]{40}", source_sha):
        raise ReleaseError("Use the exact source Git SHA")
    if not isinstance(expected_files, (list, tuple)) or not expected_files or any(not isinstance(n, str) for n in expected_files) or len(set(expected_files)) != len(expected_files):
        raise ReleaseError("Supply the explicit public file inventory returned by the builder")
    root = checked_path(site)
    output = checked_path(output, fresh=True, outside_git=True)
    if output.is_relative_to(root) or root.is_relative_to(output):
        raise ReleaseError("Package and static source must be separate")
    review = verify(root, expected_files=expected_files, forbidden_values=forbidden_values)
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".premonition-stage-", dir=output.parent))
    try:
        public = stage/"public"
        public.mkdir()
        for item in review["files"]:
            target = public/item["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            # Compare copied bytes to the validated source, including concurrent source changes.
            data = (root/item["path"]).read_bytes()
            if sha256(data) != item["sha256"]:
                raise ReleaseError("Static source changed during packaging")
            target.write_bytes(data)
        (public/"_headers").write_text(header_template(), encoding="utf-8", newline="\n")
        manifest = {"schema_version": VERSION, "source_sha": source_sha, **review}
        (stage/"release-manifest.json").write_bytes(canonical(manifest))
        (stage/"README.txt").write_text(RELEASE_README, encoding="utf-8", newline="\n")
        verify_package(stage, forbidden_values=forbidden_values)
        if output.exists():
            raise ReleaseError("Output appeared during packaging")
        os.rename(stage, output)
    except BaseException:
        if stage.exists():
            shutil.rmtree(stage)
        raise
    return manifest


def verify_package(path, *, forbidden_values=()):
    root = checked_path(path)
    if {p.name for p in root.iterdir()} != {"public", "release-manifest.json", "README.txt"}:
        raise ReleaseError("Unexpected release package member")
    for member in root.iterdir():
        checked_path(member)
        if member.is_file() and member.stat().st_nlink != 1:
            raise ReleaseError("Hard-linked release metadata is prohibited")
    if (root/"README.txt").read_text(encoding="utf-8") != RELEASE_README:
        raise ReleaseError("Unexpected release instruction content")
    manifest = load_json(root/"release-manifest.json")
    if set(manifest) != {"schema_version", "source_sha", "files", "initial_gzip_bytes", "local_references"} or manifest["schema_version"] != VERSION:
        raise ReleaseError("Unsupported release manifest")
    if not re.fullmatch(r"[0-9a-f]{40}", str(manifest["source_sha"])):
        raise ReleaseError("Invalid source identity")
    review = verify(root/"public", expected_files=[i["path"] for i in manifest["files"]], forbidden_values=forbidden_values)
    if review != {k: manifest[k] for k in review}:
        raise ReleaseError("Package bytes do not match the release manifest")
    if not (root/"public/_headers").is_file():
        raise ReleaseError("Missing release headers")
    return manifest


@contextmanager
def exclusive_lock(path):
    """The OS releases this lock after process failure; no stale lock deletion needed."""
    path = checked_path(path)
    if path.exists() and path.stat().st_nlink != 1:
        raise ReleaseError("Hard-linked promotion locks are prohibited")
    with open(path, "a+b") as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ReleaseError("Another local promotion is active") from exc
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def promote(package_path, releases, name):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", name):
        raise ReleaseError("Use a safe local version name")
    source = checked_path(package_path)
    manifest = verify_package(source)
    root = checked_path(releases, outside_git=True)
    if root == source or root.is_relative_to(source):
        raise ReleaseError("Selected releases must be outside the source package")
    root.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(root/"promotion.lock"):
        target = checked_path(root/name, fresh=True, outside_git=True)
        # A failed copy/validation cannot affect the current pointer.
        stage = Path(tempfile.mkdtemp(prefix=".premonition-copy-", dir=root))
        try:
            shutil.copytree(source, stage/"package", symlinks=False)
            verify_package(stage/"package")
            os.rename(stage/"package", target)
        finally:
            shutil.rmtree(stage)
        current = root/"current.json"
        checked_path(current)
        previous = load_json(current) if current.exists() else None
        selected = {"version": name, "manifest_sha256": sha256((target/"release-manifest.json").read_bytes()),
                    "source_sha": manifest["source_sha"], "previous_version": previous["version"] if previous else None}
        fd, tmp = tempfile.mkstemp(prefix=".selection-", dir=root)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(canonical(selected))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, current)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return selected
