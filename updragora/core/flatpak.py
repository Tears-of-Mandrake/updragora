"""Flatpak / Flathub backend for UPDragora.

Toolkit-agnostic, mirroring the design of ``backend``: long operations
run in worker threads, results are reported through plain callbacks.

Data sources:
- the Flathub appstream catalog shipped by flatpak itself
  (/var/lib/flatpak/appstream/flathub/<arch>/active/appstream.xml.gz)
  provides names, summaries, descriptions, icons and screenshot URLs;
- the ``flatpak`` CLI provides the list of installed apps and performs
  installs/uninstalls (flatpak talks to polkit on its own, no pkexec
  helper is needed).
"""

import gzip
import hashlib
import os
import shutil
import subprocess
import threading
import urllib.request
import xml.etree.ElementTree as ET

CLEAN_ENV = dict(os.environ, LC_ALL="C.UTF-8", LANG="C.UTF-8")

CACHE_DIR = os.path.join(
    os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")),
    "updragora")
MEDIA_CACHE = os.path.join(CACHE_DIR, "flatpak-media")

FLATHUB_REMOTE = "flathub"


def flatpak_available():
    return shutil.which("flatpak") is not None


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

class FlatpakApp:
    __slots__ = ("app_id", "name", "summary", "version", "branch",
                 "installed", "installed_version", "description",
                 "icon_path", "icon_url", "screenshots", "developer",
                 "license", "homepage", "categories")

    def __init__(self, app_id, name="", summary=""):
        self.app_id = app_id
        self.name = name or app_id
        self.summary = summary
        self.version = ""
        self.branch = ""
        self.installed = False
        self.installed_version = ""
        self.description = ""
        self.icon_path = ""       # local cached icon (appstream cache)
        self.icon_url = ""        # remote icon URL fallback
        self.screenshots = []     # list of image URLs
        self.developer = ""
        self.license = ""
        self.homepage = ""
        self.categories = []


# ---------------------------------------------------------------------------
# Installed applications (flatpak CLI)
# ---------------------------------------------------------------------------

def list_installed():
    """Return {app_id: version} of installed flatpak applications."""
    try:
        proc = subprocess.run(
            ["flatpak", "list", "--app",
             "--columns=application,version"],
            capture_output=True, text=True, env=CLEAN_ENV, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    result = {}
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if parts and parts[0].strip():
            result[parts[0].strip()] = (parts[1].strip()
                                        if len(parts) > 1 else "")
    return result


# ---------------------------------------------------------------------------
# Flathub catalog (appstream)
# ---------------------------------------------------------------------------

def _appstream_locations():
    machine = os.uname().machine
    bases = ["/var/lib/flatpak",
             os.path.join(os.environ.get(
                 "XDG_DATA_HOME", os.path.expanduser("~/.local/share")),
                 "flatpak")]
    for base in bases:
        active = os.path.join(base, "appstream", FLATHUB_REMOTE,
                              machine, "active")
        xml_gz = os.path.join(active, "appstream.xml.gz")
        if os.path.exists(xml_gz):
            yield xml_gz, os.path.join(active, "icons")


def _localname(tag):
    return tag.rsplit("}", 1)[-1]


def _is_default_lang(elem):
    for attr in elem.attrib:
        if attr.endswith("}lang") or attr == "xml:lang":
            return False
    return True


def _description_to_text(elem):
    """Flatten an appstream <description> into plain text."""
    parts = []
    for child in elem:
        if not _is_default_lang(child):
            continue
        tag = _localname(child.tag)
        if tag == "p":
            text = "".join(child.itertext()).strip()
            if text:
                parts.append(text)
        elif tag in ("ul", "ol"):
            for li in child:
                if _localname(li.tag) == "li" and _is_default_lang(li):
                    text = "".join(li.itertext()).strip()
                    if text:
                        parts.append(f"• {text}")
    return "\n\n".join(parts)


def _best_cached_icon(icons_dir, name):
    for size in ("128x128", "64x64", "256x256", "32x32"):
        path = os.path.join(icons_dir, size, name)
        if os.path.exists(path):
            return path
    return ""


def _parse_component(comp, icons_dir):
    ctype = comp.get("type", "")
    if ctype not in ("desktop", "desktop-application"):
        return None
    app = None
    for child in comp:
        tag = _localname(child.tag)
        if tag == "id":
            app_id = (child.text or "").strip()
            if app_id.endswith(".desktop"):
                app_id = app_id[:-len(".desktop")]
            app = FlatpakApp(app_id)
            break
    if app is None or not app.app_id:
        return None

    for child in comp:
        tag = _localname(child.tag)
        if tag == "name" and _is_default_lang(child):
            app.name = (child.text or "").strip() or app.name
        elif tag == "summary" and _is_default_lang(child):
            app.summary = (child.text or "").strip()
        elif tag == "description" and _is_default_lang(child):
            app.description = _description_to_text(child)
        elif tag == "icon":
            itype = child.get("type")
            if itype == "cached" and not app.icon_path and icons_dir:
                app.icon_path = _best_cached_icon(
                    icons_dir, (child.text or "").strip())
            elif itype == "remote" and not app.icon_url:
                app.icon_url = (child.text or "").strip()
        elif tag == "screenshots":
            for shot in child:
                if _localname(shot.tag) != "screenshot":
                    continue
                best = ""
                for img in shot:
                    if _localname(img.tag) != "image":
                        continue
                    url = (img.text or "").strip()
                    if not url:
                        continue
                    if img.get("type") == "source":
                        best = url
                        break
                    if not best:
                        best = url
                if best:
                    app.screenshots.append(best)
        elif tag == "developer_name" and _is_default_lang(child):
            app.developer = (child.text or "").strip()
        elif tag == "developer":
            for sub in child:
                if _localname(sub.tag) == "name" and _is_default_lang(sub):
                    app.developer = (sub.text or "").strip()
        elif tag == "project_license":
            app.license = (child.text or "").strip()
        elif tag == "url" and child.get("type") == "homepage":
            app.homepage = (child.text or "").strip()
        elif tag == "categories":
            app.categories = [
                (c.text or "").strip() for c in child
                if _localname(c.tag) == "category" and (c.text or "").strip()
            ]
        elif tag == "releases":
            for rel in child:
                if _localname(rel.tag) == "release":
                    app.version = rel.get("version", "") or app.version
                    break
        elif tag == "bundle":
            ref = (child.text or "").strip()   # app/<id>/<arch>/<branch>
            parts = ref.split("/")
            if len(parts) == 4:
                app.branch = parts[3]
    return app


def load_catalog():
    """Parse the Flathub appstream catalog.

    Returns (apps, error): a list of FlatpakApp sorted by name, or an
    empty list plus an error message when no catalog is available.
    """
    apps = {}
    found = False
    for xml_gz, icons_dir in _appstream_locations():
        found = True
        try:
            with gzip.open(xml_gz, "rb") as fh:
                for _event, elem in ET.iterparse(fh, events=("end",)):
                    if _localname(elem.tag) != "component":
                        continue
                    app = _parse_component(elem, icons_dir)
                    if app is not None and app.app_id not in apps:
                        apps[app.app_id] = app
                    elem.clear()
        except (OSError, ET.ParseError) as exc:
            return [], str(exc)
    if not found:
        apps_list, error = _catalog_from_remote_ls()
        if error:
            return [], error
        return apps_list, None
    result = sorted(apps.values(), key=lambda a: a.name.lower())
    return result, None


def _catalog_from_remote_ls():
    """Fallback catalog via ``flatpak remote-ls`` (no rich metadata)."""
    try:
        proc = subprocess.run(
            ["flatpak", "remote-ls", FLATHUB_REMOTE, "--app",
             "--columns=application,name,description,version,branch"],
            capture_output=True, text=True, env=CLEAN_ENV, timeout=300,
        )
    except subprocess.TimeoutExpired:
        return [], "Timed out while listing Flathub applications."
    except FileNotFoundError:
        return [], "flatpak was not found on this system."
    if proc.returncode != 0:
        return [], (proc.stderr or "flatpak remote-ls failed").strip()
    apps = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if not parts or not parts[0].strip():
            continue
        app = FlatpakApp(parts[0].strip())
        if len(parts) > 1:
            app.name = parts[1].strip() or app.app_id
        if len(parts) > 2:
            app.summary = parts[2].strip()
        if len(parts) > 3:
            app.version = parts[3].strip()
        if len(parts) > 4:
            app.branch = parts[4].strip()
        apps.append(app)
    apps.sort(key=lambda a: a.name.lower())
    return apps, None


def mark_installed(apps):
    """Set installed/installed_version flags on a catalog list."""
    installed = list_installed()
    for app in apps:
        app.installed = app.app_id in installed
        app.installed_version = installed.get(app.app_id, "")
    return apps


# ---------------------------------------------------------------------------
# Media download (icons / screenshots)
# ---------------------------------------------------------------------------

def fetch_media(url, timeout=30):
    """Download url into the media cache. Returns local path or None."""
    if not url:
        return None
    os.makedirs(MEDIA_CACHE, exist_ok=True)
    ext = os.path.splitext(url.split("?")[0])[1][:8] or ".img"
    name = hashlib.sha256(url.encode("utf-8")).hexdigest()[:32] + ext
    path = os.path.join(MEDIA_CACHE, name)
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "UPDragora"})
        with urllib.request.urlopen(req, timeout=timeout) as resp, \
                open(path + ".part", "wb") as out:
            shutil.copyfileobj(resp, out, 1 << 16)
        os.replace(path + ".part", path)
        return path
    except OSError:
        try:
            os.remove(path + ".part")
        except OSError:
            pass
        return None


# ---------------------------------------------------------------------------
# Transactions
# ---------------------------------------------------------------------------

def install_cmd(app_ids):
    return (["flatpak", "install", "--system", "-y", "--noninteractive",
             FLATHUB_REMOTE] + list(app_ids))


def remove_cmd(app_ids):
    return (["flatpak", "uninstall", "--system", "-y", "--noninteractive"]
            + list(app_ids))


class FlatpakRunner:
    """Run a flatpak command, streaming output lines to a callback.

    Callbacks (called from a worker thread):
      on_line(text)         - a line of output (progress or message)
      on_finished(success, log_text)
    """

    def __init__(self, argv, on_line, on_finished):
        self.argv = argv
        self.on_line = on_line
        self.on_finished = on_finished
        self._log = []
        self._proc = None

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def cancel(self):
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    def _run(self):
        try:
            self._proc = subprocess.Popen(
                self.argv, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, env=CLEAN_ENV)
        except OSError as exc:
            self.on_finished(False, str(exc))
            return
        buf = b""
        stream = self._proc.stdout
        while True:
            chunk = stream.read(256)
            if not chunk:
                break
            buf += chunk
            # flatpak redraws progress with \r - treat both as line ends
            while True:
                idx_n = buf.find(b"\n")
                idx_r = buf.find(b"\r")
                idx = min(i for i in (idx_n, idx_r) if i >= 0) \
                    if (idx_n >= 0 or idx_r >= 0) else -1
                if idx < 0:
                    break
                line, buf = buf[:idx], buf[idx + 1:]
                self._emit(line)
        if buf.strip():
            self._emit(buf)
        code = self._proc.wait()
        self.on_finished(code == 0, "\n".join(self._log))

    def _emit(self, raw):
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            return
        if not self._log or self._log[-1] != text:
            self._log.append(text)
        self.on_line(text)
