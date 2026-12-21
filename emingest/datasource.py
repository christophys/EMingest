# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""The data source panel shared by the NOMAD dashboards (top of tab 1 of EMingest, inlineHolo, fit4DSTEM and
fitLARBED): the same widgets and the same behaviour in all four apps.

Layout, top to bottom::

    From NOMAD          NOMAD [this NOMAD ▾] (address)   API token [•••]  [connect]   ✔ signed in as …
                        project [▾ your projects / ➕ new project / another project (upload ID)]  [↻]
                        [file tree of the project ……………………]  [open the selected files]
    From your computer  [drop files here or click …………………]
                        [✓] store them in the NOMAD project, folder [tem/2026-12-20_STO]   (click a folder above)
    ▸ How does this work?   (collapsible explanations)

* **NOMAD instance**: by default the NOMAD the dashboard runs in (its login is used, no token needed); any other
  NOMAD (central, test, an Oasis, or an address) can be chosen.  The **API token** entered here is used for the
  chosen NOMAD -- for reading its projects and for uploading files and analysis results (it replaces the login
  of the NOMAD GUI, which expires after a while).  It is kept in memory for this session only.
* **Project** (= NOMAD upload): the user's projects, a new one, or any other project by its upload ID (public
  projects can be read without a token).  Its files are shown as a tree; "open" hands the selected files (and all
  files of selected folders) to the app (``on_nomad(selection)``); the app reads them lazily or downloads them
  (:meth:`DataSource.local_copy`).
* **Your computer**: files dropped on the drop zone (or chosen with it) are transferred in chunks (any size),
  stored in the chosen folder of the project if wanted, and handed to the app (``on_local(paths, stored)``).
  The folder is written in the text field or chosen by clicking a folder in the tree; a new folder is created
  with the first files.

The app keeps the :class:`DataSource` and uses ``client`` (a connected :class:`emingest.nomad.NomadClient`),
``url``/``token``, ``upload_id``, ``folder`` and :meth:`store` / :meth:`upload_results` for its results.
Inside NOMAD the dashboard page calls :meth:`use_this_nomad` with the token of the GUI login
(:func:`nomad_token`) and the API addresses of this NOMAD (:func:`api_candidates`).

Only ipywidgets (ipyvuetify for the chunked transfer) and the standard library are needed: the apps import this
module without importing the rest of emingest.
"""
from __future__ import annotations

import html
import os
import posixpath
import re
import threading
import time
import urllib.parse

import ipywidgets as W

from .nomad import NOMAD_URLS, NomadClient, NomadError
from .nomad_project import upload_button, upload_limit
from .nomad_tree import UploadTree

THIS, CUSTOM = "__this__", "__custom__"
NEW, OTHER = "__new__", "__other__"
HU_API = "https://nomad.physik.hu-berlin.de/backend/api/v1"
INSTANCES = [("NOMAD HU Berlin (Oasis)", HU_API), ("NOMAD central (nomad-lab.eu)", "production"),
             ("NOMAD test (deleted regularly)", "test"), ("other NOMAD: address →", CUSTOM)]
LABEL_W = "150px"

HELP = """
<b>Where the data come from.</b> Data can be taken from a project of a NOMAD installation (top), or uploaded from
your computer (bottom). Both end up in the same place: the app opens them, and the results can be stored in the
same NOMAD project.
<ul style='margin:4px 0 4px 18px;padding:0'>
<li><b>NOMAD</b>: by default the NOMAD in which this dashboard runs; you are signed in with your NOMAD login and
need no token. Choose another NOMAD (central NOMAD, the test server, another Oasis, or enter its address) to read
data from there.</li>
<li><b>API token</b>: needed for another NOMAD (except for reading public projects), and when the login of this
NOMAD has expired (after some hours: reload the dashboard, or enter a token). Create one in NOMAD: user menu
(top right) → <i>API tokens</i> / <i>app token</i>, with permission to read and write uploads. The token is used
for reading the projects and for uploading files and analysis results to that NOMAD. It is kept only for this
session, never stored.</li>
<li><b>Project</b>: a NOMAD upload. Choose one of your projects, <i>new project</i> (created when the first files
are stored), or <i>another project</i> by its upload ID (the last part of its NOMAD address, e.g.
<code>…/upload/id/<b>Xy12AbCd…</b></code>; the owner can make you co-author).</li>
<li><b>Files in NOMAD</b>: select files or folders in the tree (Ctrl/Shift + click for several) and press the
open button. Nothing is uploaded again; large files are read from NOMAD as needed.</li>
<li><b>From your computer</b>: drag files onto the drop zone or click it. Any size is possible (transferred in
pieces, with progress). With <i>store in the NOMAD project</i> they are also put into the folder shown there:
type a folder name (sub/folders with /; created with the first files) or click a folder in the tree above.
Without it they are kept only for this session.</li>
</ul>"""


# ---------------------------------------------------------------------------------------------- dashboard helpers
def nomad_token(cookies):
    """Access token of the NOMAD GUI from its ``Authorization`` cookie ('Bearer <token>', URL-encoded)."""
    raw = (cookies or {}).get("Authorization") or ""
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else ""
    tok = urllib.parse.unquote(str(raw)).strip()
    return tok[7:].strip() if tok.lower().startswith("bearer ") else tok


def _h(headers, key):
    v = (headers or {}).get(key) or (headers or {}).get(key.lower())
    return (v[0] if isinstance(v, (list, tuple)) and v else v) or ""


def public_api_url(headers, root_path):
    """The API URL of this NOMAD as the browser sees it (for links), from the request headers."""
    base = (root_path or "").split("/dashboards/")[0].rstrip("/")
    host = _h(headers, "x-forwarded-host") or _h(headers, "host")
    proto = _h(headers, "x-forwarded-proto") or "http"
    if not host:
        return None
    return f"{proto.split(',')[0].strip()}://{host.split(',')[0].strip()}{base}/api/v1"


def api_candidates(headers, root_path, env_prefix="EMINGEST"):
    """API URLs of this NOMAD to try, in this order: ``<PREFIX>_NOMAD_API``; the NOMAD app inside its container
    (``<PREFIX>_INTERNAL_API``, default ``http://localhost:8000<base>/api/v1``: transfers do not pass the proxies
    in front of the server, with their limits on the request size); the public URL; the configuration."""
    out = []
    for pre in dict.fromkeys([env_prefix, "EMINGEST"]):
        env = os.environ.get(f"{pre}_NOMAD_API")
        if env:
            out.append(env.rstrip("/"))
    base = (root_path or "").split("/dashboards/")[0].rstrip("/")
    internal = os.environ.get(f"{env_prefix}_INTERNAL_API") or os.environ.get("EMINGEST_INTERNAL_API") \
        or f"http://localhost:8000{base}/api/v1"
    out.append(internal.rstrip("/"))
    public = public_api_url(headers, root_path)
    if public:
        out.append(public)
    try:
        from nomad.config import config
        out.append(config.api_url(ssl=False, api_host="localhost").rstrip("/") + "/v1")
        out.append(config.api_url().rstrip("/") + "/v1")
    except Exception:  # noqa: BLE001
        pass
    return list(dict.fromkeys(out))


def api_url_candidates(url):
    """API addresses to try for what the user typed: the API address itself, or the address of the NOMAD (GUI)
    -- then its usual API paths (/backend/api/v1 of NOMAD 2 Oases, /nomad-oasis/api/v1, /fairdi/nomad/latest/...,
    /api/v1).  "https://" is added if no scheme is given."""
    url = str(url or "").strip()
    if url in NOMAD_URLS:
        return [url]
    if not re.match(r"^https?://", url):
        url = "https://" + url.lstrip("/")
    if "/api/v1" in url:
        return [url.split("/api/v1")[0] + "/api/v1"]
    base = re.sub(r"/(gui|ui)(/.*)?$", "", url.rstrip("/"))
    if base.endswith("/api"):
        return [base + "/v1"]
    out = [base + p for p in ("/backend/api/v1", "/nomad-oasis/api/v1", "/fairdi/nomad/latest/api/v1", "/api/v1")]
    root = re.match(r"^(https?://[^/]+)", base)
    if root and root.group(1) != base:              # e.g. https://host/nomad-oasis
        out += [root.group(1) + "/backend/api/v1"]
    return list(dict.fromkeys(out))


def _host(url):
    try:
        return urllib.parse.urlparse(url).netloc or url
    except Exception:  # noqa: BLE001
        return str(url)


def _mb(n):
    n = float(n or 0)
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.1f} MB" if n >= 1e5 else f"{n / 1e3:.0f} kB"


def _ok(msg, ok=True):
    c = "#1b5e20" if ok is True else ("#b26a00" if ok is None else "crimson")
    return f"<small style='color:{c}'>{msg}</small>"


def clean_folder(folder):
    """Folder in a project: / separated, no empty parts, no '..' (ValueError)."""
    f = "/".join(s.strip() for s in str(folder or "").replace("\\", "/").split("/") if s.strip())
    if ".." in f.split("/"):
        raise ValueError("'..' is not allowed in a folder name")
    return f


def list_uploads(client):
    """(projects, n_open): projects = [dict(upload_id, name, created, published, writable)] of the user, newest
    first; n_open = unpublished projects of which the user is the main author (they count for the limit)."""
    me = client.me()
    uid = me.get("user_id")
    r = client._req("GET", "/uploads", {"page_size": 500, "order_by": "upload_create_time", "order": "desc"})
    out, n_open = [], 0
    for u in r.get("data") or []:
        pub = bool(u.get("published"))
        if not pub and u.get("main_author", uid) == uid:
            n_open += 1
        writers = set(u.get("writers") or []) | {u.get("main_author")} | set(u.get("coauthors") or [])
        out.append({"upload_id": u.get("upload_id"), "name": u.get("upload_name") or "",
                    "created": (u.get("upload_create_time") or "")[:10], "published": pub,
                    "writable": not pub and ("writers" not in u or uid in writers)})
    return [p for p in out if p["upload_id"]], n_open


class Selection:
    """Files chosen in the tree: ``client`` (connected), ``upload_id``, ``paths`` (in the upload), ``folder``."""

    def __init__(self, client, upload_id, paths, folder=""):
        self.client, self.upload_id, self.paths, self.folder = client, upload_id, list(paths), folder

    def __repr__(self):
        return f"Selection({self.upload_id!r}, {self.paths!r})"


class DataSource:
    synchronous = False          # callbacks in the calling thread (tests), not in a new one

    """See module docstring.

    ``what``: what is loaded, for the labels ("a focal series", "4D-STEM data" ...); ``accept``: file extensions of
    the drop zone (all files if empty); ``server_mode``: chunked transfer from the browser (dashboard) -- in Jupyter
    the app can add its own widgets for paths on this computer (``local_extra``); ``default_folder``: proposed
    folder in the project for files from the computer; ``on_nomad(selection)``, ``on_local(paths, stored)`` with
    ``stored = {local path: dict(url, upload_id, path)}`` of the files also put into NOMAD;
    ``target(folder) -> folder`` maps the chosen folder to the one the files go to (EMingest: its subfolder for the
    original data); ``default_project``: "recent" (newest project) or "new"; ``help_html``: app-specific
    explanations, shown in the collapsible block."""

    def __init__(self, what="data", accept=(), server_mode=True, work_dir=None, default_folder="",
                 open_label="open the selected files", open_tooltip=None, on_nomad=None, on_local=None,
                 store_default=True, help_html="", local_extra=None, default_url=None, default_project="recent",
                 target=None, multiple=True, rows=10, opener=None, token="", keep_note="", nomad_only=False,
                 title="From NOMAD"):
        self.what = what
        self.server_mode = server_mode
        self.work_dir = os.path.abspath(work_dir or os.getcwd())
        os.makedirs(self.work_dir, exist_ok=True)
        self.on_nomad, self.on_local = on_nomad, on_local
        self.target = target
        self.default_project = default_project
        self.opener = opener                      # urlopen replacement (tests)
        self.keep_note = keep_note or "kept only in this session"
        self.client = None
        self.me = {}
        self.projects, self.n_open, self.limit = [], 0, None
        self._this = None                         # dict(url, public_url, token) of the NOMAD the dashboard runs in
        self._busy = threading.Lock()
        self.on_connect, self.on_project, self.on_folder = [], [], []      # callbacks of the app
        self._summaries = []
        default_url = default_url or os.environ.get("NOMAD_DASHBOARD_DEFAULT_API") or HU_API
        # ---- NOMAD: instance, token, connection
        opts = list(INSTANCES)
        if default_url not in [v for _l, v in opts]:
            opts.insert(0, (_host(NOMAD_URLS.get(default_url, default_url)), default_url))
        self._quiet = True                        # no connection while the widgets are made
        self.w_inst = W.Dropdown(options=opts, value=default_url, layout=W.Layout(width="300px"))
        self.w_custom = W.Text(placeholder="https://… (address of the NOMAD or its …/api/v1)",
                               layout=W.Layout(width="300px", display="none"))
        self.w_token = W.Password(placeholder="API token (optional, see below)",
                                  layout=W.Layout(width="250px"), continuous_update=False)
        self.b_conn = W.Button(description="connect", icon="plug", layout=W.Layout(width="100px"),
                               tooltip="connect to the chosen NOMAD (with the token, if one is entered)")
        self.w_conn = W.HTML()
        self.w_inst.observe(self._inst_changed, names="value")
        self.w_custom.observe(lambda _c: self._quiet or self._bg(self.connect), names="value")
        self.w_token.observe(lambda _c: self._quiet or self._bg(self.connect), names="value")
        self.b_conn.on_click(lambda _b: self._bg(self.connect))
        # ---- project
        self.w_proj = W.Dropdown(options=[("— connect first —", None)], layout=W.Layout(width="410px"))
        self.w_proj_name = W.Text(placeholder="name of the new project", layout=W.Layout(width="250px",
                                                                                          display="none"))
        self.w_proj_id = W.Text(placeholder="upload ID of the project", continuous_update=False,
                                layout=W.Layout(width="250px", display="none"))
        self.b_proj = W.Button(icon="refresh", tooltip="read your projects and the files again",
                               layout=W.Layout(width="40px"))
        self.w_proj_link = W.HTML()
        self.w_proj.observe(lambda _c: self._quiet or self._bg(self._project_changed), names="value")
        self.w_proj_id.observe(lambda _c: self._bg(self._project_changed), names="value")
        self.b_proj.on_click(lambda _b: self._bg(self.refresh))
        # ---- tree
        self.tree = UploadTree(on_add=lambda paths: self._bg(self._open_nomad, paths), on_folder=self._tree_folder,
                               compact=True, rows=rows, width="520px", add_label=open_label,
                               add_tooltip=open_tooltip or "open the selected files (and all files of selected "
                                                           "folders) in the app; they are not copied")
        self.tree.new_text = "new project: no files yet — drop files below to store them in it"
        self.tree.mark = "   ◀ folder for your files"
        self.w_nomad_msg = W.HTML()
        # ---- from your computer
        self.w_folder = W.Text(value=default_folder, placeholder="folder in the project (empty: top level)",
                               continuous_update=False, layout=W.Layout(width="330px"))
        self.w_folder.observe(self._folder_typed, names="value")
        self.w_store = W.Checkbox(value=store_default, indent=False, layout=W.Layout(width="auto"),
                                  description="also store them in the NOMAD project, in the folder",
                                  style={"description_width": "initial"})
        self.w_store.observe(lambda _c: self._store_note(), names="value")
        self.w_store_note = W.HTML()
        self.w_progress = W.HTML()
        self.w_drop = upload_button(accept=",".join(accept), multiple=multiple, width="520px", drop=True,
                                    label=f"Drop {what} here, or click to choose (any size)")
        if self.w_drop is not None:
            self.w_drop.observe(lambda ch: ch["new"] and self._bg(self._drop_job, list(ch["new"])),
                                names="file_info")
        else:                                       # no ipyvuetify: one-message upload of ipywidgets
            self.w_drop = W.FileUpload(accept=",".join(accept), multiple=multiple, description="choose file(s)",
                                       layout=W.Layout(width="200px"))
            self.w_drop.observe(lambda ch: ch["new"] and self._bg(self._fileupload_job, ch["new"]), names="value")
        # ---- layout
        lab = lambda t: W.HTML(f"<b>{t}</b>", layout=W.Layout(width=LABEL_W, min_width=LABEL_W))  # noqa: E731
        ind = lambda: W.HTML("", layout=W.Layout(width=LABEL_W, min_width=LABEL_W))  # noqa: E731
        style = W.HTML("<style>.ds-sec{border-top:1px solid #e3e3e3;padding-top:4px;margin-top:4px}</style>")
        self.nomad_box = W.VBox([
            W.HBox([lab(title), self.w_inst, self.w_custom, self.w_token, self.b_conn]),
            W.HBox([ind(), self.w_conn]),
            W.HBox([W.HTML("project", layout=W.Layout(width=LABEL_W, min_width=LABEL_W)), self.w_proj,
                    self.w_proj_name, self.w_proj_id, self.b_proj, self.w_proj_link]),
            W.HBox([ind(), self.tree.box]), W.HBox([ind(), self.w_nomad_msg])])
        local = [W.HBox([lab("From your computer"), self.w_drop]),
                 W.HBox([ind(), self.w_store, self.w_folder]), W.HBox([ind(), self.w_store_note]),
                 W.HBox([ind(), self.w_progress])]
        if local_extra:
            local += [W.HBox([ind(), W.VBox(list(local_extra))])]
        self.local_box = W.VBox(local)
        self.local_box.add_class("ds-sec")
        self.w_help = W.HTML(f"<details style='font-size:12px;color:#444;margin:2px 0 0 {LABEL_W}'>"
                             f"<summary style='cursor:pointer;color:#1565c0'>How does this work?</summary>"
                             f"{HELP}{help_html}</details>")
        if on_nomad is None:                       # only for choosing a project and a folder
            self.tree.b_add.layout.display = "none"
        self.box = W.VBox([style, self.nomad_box] if nomad_only else [style, self.nomad_box, self.local_box,
                                                                      self.w_help])
        self.w_token.value = str(token or "")
        self._quiet = False
        self._store_note()

    # ================================================================== helpers
    def _bg(self, fn, *a):
        """Run ``fn`` in a thread (widget callbacks must return quickly); errors are shown."""
        def run():
            try:
                fn(*a)
            except Exception as e:  # noqa: BLE001
                self.w_nomad_msg.value = _ok(html.escape(f"{type(e).__name__}: {e}"), False)
        if self.synchronous:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()

    @property
    def url(self):
        return self.client.url if self.client else None

    @property
    def public_url(self):
        return (self.client.public_url or self.client.url) if self.client else None

    @property
    def token(self):
        return self.client.token if self.client else ""

    @property
    def connected(self):
        return self.client is not None

    @property
    def signed_in(self):
        return bool(self.client is not None and self.client.token and self.me)

    @property
    def folder(self):
        try:
            return clean_folder(self.w_folder.value)
        except ValueError:
            return ""

    def set_folder(self, folder):
        self.w_folder.value = clean_folder(folder)

    @property
    def upload_id(self):
        """The chosen existing project (None for a new one or none)."""
        v = self.w_proj.value
        if v == OTHER:
            return self.w_proj_id.value.strip() or None
        return None if v in (None, NEW) else v

    @property
    def project_name(self):
        p = self._project(self.upload_id)
        return (p or {}).get("name") or ""

    def _project(self, uid):
        return next((p for p in self.projects if p["upload_id"] == uid), None)

    @property
    def writable(self):
        """Files can be stored in the chosen project (a new one, or one the user may write to)."""
        if not self.signed_in:
            return False
        v = self.w_proj.value
        if v == NEW:
            return True
        if v == OTHER:
            return bool(self.upload_id)
        p = self._project(v)
        return bool(p and p["writable"])

    def summary(self):
        """An HTML line for other tabs (export): where the results go; kept up to date."""
        w = W.HTML()
        self._summaries.append(w)
        self._update_summaries()
        return w

    def _update_summaries(self):
        if not self.client:
            t = "<small style='color:#b26a00'>NOMAD: not connected (tab 1)</small>"
        else:
            who = self.me.get("name") or self.me.get("username") or ("no token" if not self.token else "")
            v = self.w_proj.value
            proj = ("a new project" + (f" “{html.escape(self.w_proj_name.value.strip())}”"
                                       if self.w_proj_name.value.strip() else "")) if v == NEW else \
                (html.escape(self.project_name or self.upload_id or "") or "—")
            t = (f"<small>NOMAD: <b>{html.escape(self._inst_label())}</b>"
                 + (f" ({html.escape(str(who))})" if who else "") + f" · project <b>{proj}</b>"
                 + " — change in tab 1</small>")
        for w in self._summaries:
            w.value = t

    def _inst_label(self):
        v = self.w_inst.value
        if v == CUSTOM:
            return _host(self.url or self.w_custom.value)
        return dict((val, lbl) for lbl, val in self.w_inst.options).get(v, str(v))

    # ================================================================== connection
    def use_this_nomad(self, token, candidates, public_url=None):
        """Inside a NOMAD dashboard: offer "this NOMAD" (first, preselected) and connect with the login of the GUI
        (``token``), trying the API addresses ``candidates``.  True if connected."""
        err, url = "", None
        if token:
            for cand in candidates:
                try:
                    NomadClient(cand, token, timeout=10, opener=self.opener).me()
                    url = cand
                    break
                except NomadError as e:
                    err = str(e)
        else:
            url = public_url or (candidates[-1] if candidates else None)
        if not url:
            self.w_conn.value = _ok(f"this NOMAD is not reachable from the dashboard: {html.escape(err)} — "
                                    f"choose a NOMAD and enter an API token", False)
            return False
        self._this = {"url": url, "public_url": public_url, "token": token or ""}
        host = _host(public_url or url)
        opts = [(f"this NOMAD ({host})", THIS)] + [o for o in INSTANCES
                                                  if NOMAD_URLS.get(o[1], o[1]) != (public_url or url)]
        self._quiet = True
        try:
            self.w_inst.options = opts
            self.w_inst.value = THIS
        finally:
            self._quiet = False
        self.w_custom.layout.display = "none"
        if not token:
            self.w_conn.value = _ok("not signed in to NOMAD: open the dashboard from the NOMAD GUI (at the address "
                                    "you signed in with), or enter an API token", None)
        return self.connect()

    def copy_this(self, other):
        """Offer "this NOMAD" of another panel (the one of tab 1) too, without choosing it."""
        if other._this is None or self._this is not None:
            return
        self._this = dict(other._this)
        host = _host(self._this["public_url"] or self._this["url"])
        self._quiet = True
        try:
            self.w_inst.options = [(f"this NOMAD ({host})", THIS)] + [
                o for o in self.w_inst.options if o[1] != THIS and NOMAD_URLS.get(o[1], o[1]) !=
                (self._this["public_url"] or self._this["url"])]
        finally:
            self._quiet = False

    def _inst_changed(self, _ch=None):
        if self._quiet:
            return
        custom = self.w_inst.value == CUSTOM
        self.w_custom.layout.display = "flex" if custom else "none"
        if not custom or self.w_custom.value.strip():
            self._bg(self.connect)

    def connect(self, url=None, token=None, public_url=None):
        """Connect to the chosen NOMAD (or ``url``); the token field (or ``token``) wins over the GUI login.
        True if connected; then the projects are listed."""
        inst = self.w_inst.value
        tok = (self.w_token.value if token is None else token).strip()
        if url is not None:
            cands = api_url_candidates(url)
        elif inst == THIS and self._this:
            cands, public_url = [self._this["url"]], self._this["public_url"]
            tok = tok or self._this["token"]
        elif inst == CUSTOM:
            if not self.w_custom.value.strip():
                self.w_conn.value = _ok("enter the address of the NOMAD", None)
                return False
            cands = api_url_candidates(self.w_custom.value)
        else:
            cands = [NOMAD_URLS.get(inst, inst)]
        self.w_conn.value = _ok("connecting …", None)
        err, client, me = None, None, {}
        for cand in cands:
            c = NomadClient(cand, tok, timeout=60, opener=self.opener)
            c.public_url = public_url
            try:
                if tok:
                    me = c.me() or {}
                else:
                    c._req("GET", "/info")
                client = c
                break
            except Exception as e:  # noqa: BLE001  (also malformed addresses: ValueError, InvalidURL)
                if err is None or "(404)" in str(err) or "not reachable" in str(err):
                    err = e if isinstance(e, NomadError) else NomadError(f"not a usable address: {e}")
        if client is None:
            self.client, self.me = None, {}
            self.w_conn.value = _ok(f"not connected: {html.escape(str(err))}", False)
            self._update_summaries()
            return False
        self.client, self.me = client, dict(me)
        self.limit = upload_limit() if inst == THIS else None
        name = me.get("name") or me.get("username") or me.get("user_id") or ""
        where = html.escape(_host(public_url or client.url))
        self.w_conn.value = (_ok(f"✔ signed in to {where} as <b>{html.escape(str(name))}</b>"
                                 + (" (with the API token)" if self.w_token.value.strip() else ""))
                             if tok else _ok(f"connected to {where} without a token: only public projects can be "
                                             f"read (enter their upload ID); enter an API token for your own", None))
        for cb in self.on_connect:
            cb(self)
        self.refresh()
        return True

    # ================================================================== projects
    def refresh(self, select=None):
        """List the user's projects; keep (or choose ``select``) the project and show its files."""
        if not self.client:
            return False
        cur = select or self.w_proj.value
        self.projects, self.n_open = [], 0
        if self.client.token:
            try:
                self.projects, self.n_open = list_uploads(self.client)
            except NomadError as e:
                self.w_nomad_msg.value = _ok(f"projects not read: {html.escape(str(e))}", False)
        opts = []
        if self.client.token:
            can = self.limit is None or self.n_open < self.limit
            opts.append(("➕ new project" if can else f"(no new project: {self.n_open} of {self.limit} open)", NEW))
        for p in self.projects:
            tags = [p["name"] or "(no name)", p["created"],
                    "published (read only)" if p["published"] else ("" if p["writable"] else "read only")]
            opts.append((" · ".join(t for t in tags if t), p["upload_id"]))
        opts.append(("✎ another project: enter its upload ID", OTHER))
        vals = [v for _l, v in opts]
        if cur not in vals:
            if select and cur:                       # a project of somebody else
                self.w_proj_id.value = cur
                cur = OTHER
            elif self.default_project == "new" and NEW in vals:
                cur = NEW
            else:
                cur = next((p["upload_id"] for p in self.projects if p["writable"]), None) or \
                    (NEW if NEW in vals else OTHER)
        self._quiet = True
        try:
            self.w_proj.options = opts
            self.w_proj.value = cur
        finally:
            self._quiet = False
        self._project_changed()
        return True

    def _project_changed(self):
        v = self.w_proj.value
        self.w_proj_name.layout.display = "flex" if v == NEW else "none"
        self.w_proj_id.layout.display = "flex" if v == OTHER else "none"
        uid = self.upload_id
        gui = self.client.gui_url(uid) if (self.client and uid) else None
        self.w_proj_link.value = (f"<small><a href='{html.escape(gui)}' target='_blank' rel='noopener'>open in "
                                  f"NOMAD ↗</a></small>" if gui else "")
        self.w_nomad_msg.value = ""
        if self.client is not None:
            self.tree.load(self.client if uid else None, uid)
        self._store_note()
        self._update_summaries()
        for cb in self.on_project:
            cb(uid)

    def select_project(self, upload_id=None, new_name=""):
        """Choose a project by its upload ID (None: a new one, named ``new_name``)."""
        if upload_id is None:
            self.w_proj_name.value = new_name or self.w_proj_name.value
        vals = [v for _l, v in self.w_proj.options]
        target = NEW if upload_id is None else (upload_id if upload_id in vals else OTHER)
        if target == OTHER:
            self.w_proj_id.value = upload_id
        self._quiet = True
        try:
            self.w_proj.value = target if target in vals else self.w_proj.value
        finally:
            self._quiet = False
        self._project_changed()

    def ensure_project(self, default_name=""):
        """Upload ID of the chosen project; a new one is created now if "new project" is chosen."""
        if not self.client or not self.client.token:
            raise NomadError("not signed in to NOMAD: connect in tab 1 (NOMAD login or API token)")
        if self.w_proj.value != NEW:
            uid = self.upload_id
            if not uid:
                raise NomadError("choose a NOMAD project in tab 1")
            return uid
        if self.limit is not None and self.n_open >= self.limit:
            raise NomadError(f"you have {self.n_open} open projects, the maximum of this NOMAD: choose an existing "
                             f"one (or publish / delete one)")
        name = self.w_proj_name.value.strip() or default_name or time.strftime(f"{self.what} %Y-%m-%d %H:%M")
        r = self.client._req("POST", "/uploads", {"upload_name": name}, data=b"")
        uid = r.get("upload_id") or (r.get("data") or {}).get("upload_id")
        if not uid:
            raise NomadError("NOMAD did not return the ID of the new project")
        self.refresh(select=uid)
        return uid

    # ================================================================== folder
    def _tree_folder(self, folder):
        """A folder was clicked in the tree: it is where files from the computer go."""
        if self.folder != folder:
            self.w_folder.value = folder
        for cb in self.on_folder:
            cb(folder)

    def _folder_typed(self, ch):
        try:
            f = clean_folder(ch["new"])
        except ValueError as e:
            self.w_store_note.value = _ok(str(e), False)
            return
        if f != ch["new"]:
            self.w_folder.value = f
            return
        self.tree.set_folder(f, notify=False)
        self._store_note()
        for cb in self.on_folder:
            cb(f)

    def _store_note(self):
        if not self.w_store.value:
            t = _ok(html.escape(self.keep_note), None)
        elif not self.client:
            t = _ok("not connected to NOMAD: the files are kept only in this session", None)
        elif not self.signed_in:
            t = _ok("needs a NOMAD login or API token: the files are kept only in this session", None)
        elif not self.writable:
            t = _ok("you cannot write to this project (published or not yours): the files are kept only in this "
                    "session", None)
        else:
            where = self.target(self.folder) if self.target else self.folder
            proj = "a new project" if self.w_proj.value == NEW else (self.project_name or self.upload_id)
            t = _ok(f"→ {html.escape(str(proj))} / <b>{html.escape(where or '(top level)')}</b> — type a folder or "
                    f"click one in the tree above; new folders are created with the first files")
        self.w_store_note.value = t
        self._update_summaries()

    # ================================================================== files in NOMAD
    def _open_nomad(self, paths, fn=None):
        fn = fn or self.on_nomad
        uid = self.upload_id
        if not (self.client and uid):
            self.w_nomad_msg.value = _ok("choose a project with files first", False)
            return
        if fn is None:
            return
        self.w_nomad_msg.value = _ok(f"opening {len(paths)} file(s) …", None)
        r = fn(Selection(self.client, uid, paths, posixpath.dirname(paths[0]) if paths else ""))
        if self.w_nomad_msg.value.startswith(_ok("opening", None)[:30]) and r is not False:
            self.w_nomad_msg.value = _ok(f"✔ {len(paths)} file(s) of the project opened")

    def add_action(self, label, fn, icon="", tooltip="", style=""):
        """One more button next to the file tree: ``fn(selection)`` with the selected files (e.g. "open as
        reference")."""
        b = W.Button(description=label, icon=icon, tooltip=tooltip, button_style=style,
                     layout=W.Layout(width="230px"))

        def click(_b):
            files = self.tree.selected_files()
            if not files:
                self.w_nomad_msg.value = _ok("select files or folders in the tree first", False)
                return
            self._bg(self._open_nomad, files, fn)
        b.on_click(click)
        kids = list(self.tree.w_buttons.children)
        self.tree.w_buttons.children = tuple(kids[:-1] + [b] + kids[-1:])       # refresh button stays last
        return b

    def local_copy(self, upload_id, path, dest_root=None, progress=None):
        """A local path of a raw file of a project: the file itself if the dashboard runs inside that NOMAD (read
        only), else a download into ``dest_root`` (default: the session folder), kept for later calls.  The file is
        read directly only from the user's own projects (listed by NOMAD with the user's login): NOMAD has checked
        the access; any other project goes through the API."""
        if self.w_inst.value == THIS and self._project(upload_id) is not None:
            try:
                from nomad.files import UploadFiles
                uf = UploadFiles.get(upload_id)
                if uf is not None:
                    op = uf.raw_file_object(path).os_path
                    if isinstance(op, str) and os.path.isfile(op):
                        return op
            except Exception:  # noqa: BLE001
                pass
        rel = clean_folder(path)
        dest = os.path.join(dest_root or os.path.join(self.work_dir, "nomad_downloads"),
                            re.sub(r"[^A-Za-z0-9_.-]", "_", upload_id), *rel.split("/"))
        if not os.path.isfile(dest):
            self.client.download_to(upload_id, rel, dest, progress=progress)
        return dest

    def fetch(self, sel, dest_root=None):
        """Local paths of all files of a :class:`Selection` (downloads with progress shown in the panel)."""
        out = []
        for k, p in enumerate(sel.paths):
            def prog(d, t, p=p, k=k):
                self.w_nomad_msg.value = _ok(f"⬇ {html.escape(p)} ({k + 1} of {len(sel.paths)}): "
                                             f"{100 * d / max(t, 1):.0f} % ({_mb(d)})", None)
            out.append(self.local_copy(sel.upload_id, p, dest_root, progress=prog))
        return out

    # ================================================================== files from the computer
    def _session_dir(self):
        d = os.path.join(self.work_dir, "uploads", time.strftime("%Y%m%d_%H%M%S"))
        os.makedirs(d, exist_ok=True)
        return d

    def _drop_job(self, info, chunk=8 << 20):
        files = self.w_drop.get_files(timeout=300)
        total = sum(int(f["size"]) for f in info) or 1
        done, t0, paths, dest = 0, time.time(), [], self._session_dir()
        try:
            for k, f in enumerate(files):
                name = os.path.basename(f["name"]) or f"upload_{k}"
                size, got = int(f["size"]), 0
                path = os.path.join(dest, name)
                with open(path, "wb") as fo:
                    while got < size:
                        b = f["file_obj"].read(min(chunk, size - got))
                        if not b:
                            break
                        fo.write(b)
                        got += len(b)
                        done += len(b)
                        rate = done / max(time.time() - t0, 1e-3) / 1e6
                        self.w_progress.value = (
                            f"<small style='color:#1565c0'>⬆ <b>{html.escape(name)}</b>"
                            f"{f' ({k + 1} of {len(files)})' if len(files) > 1 else ''}: "
                            f"{100 * got / max(size, 1):.0f} % ({_mb(got)} of {_mb(size)}, {rate:.1f} MB/s)</small>"
                            f"<progress value='{done}' max='{total}' style='width:240px;margin-left:8px'>"
                            f"</progress>")
                if got != size:
                    raise IOError(f"transfer of {name} incomplete ({got} of {size} bytes)")
                paths.append(path)
        except Exception as e:  # noqa: BLE001
            self.w_progress.value = _ok(html.escape(f"transfer failed: {e!r}"), False)
            return
        finally:
            try:
                self.w_drop.clear()                  # ready for the next files
            except Exception:  # noqa: BLE001
                pass
        self.add_files(paths, t0=t0)

    def _fileupload_job(self, value):
        items = value if isinstance(value, (list, tuple)) else list(value.values())
        dest, paths = self._session_dir(), []
        for k, f in enumerate(items):
            name = os.path.basename(f.get("name") or (f.get("metadata") or {}).get("name") or f"upload_{k}")
            p = os.path.join(dest, name)
            with open(p, "wb") as fo:
                fo.write(bytes(f["content"]))
            paths.append(p)
        self.add_files(paths)

    def add_files(self, paths, t0=None):
        """Files that are now on this computer (transferred, or given by path): stored in NOMAD if chosen, then
        handed to the app.  Returns ``stored``."""
        t0 = t0 or time.time()
        size = sum(os.path.getsize(p) for p in paths if os.path.isfile(p))
        stored = {}
        if self.w_store.value and self.writable and paths:
            try:
                stored = self.store(paths)
            except (NomadError, OSError, ValueError) as e:
                self.w_progress.value = _ok(html.escape(f"transferred, but not stored in NOMAD: {e}"), False)
        if not stored:
            self.w_progress.value = (self.w_progress.value if "not stored" in self.w_progress.value else
                                     _ok(f"✔ {len(paths)} file(s), {_mb(size)} in {time.time() - t0:.0f} s"))
        if self.on_local:
            self.on_local(list(paths), stored)
        return stored

    def store(self, paths, folder=None, progress=None, default_name=""):
        """Put local files into the chosen folder (``folder``) of the chosen project (created if new).
        Returns {local path: dict(url, upload_id, path)}."""
        folder = clean_folder(self.folder if folder is None else folder)
        if self.target:
            folder = clean_folder(self.target(folder))
        uid = self.ensure_project(default_name or os.path.splitext(os.path.basename(paths[0]))[0])
        t0 = time.time()

        def prog(sent, size):
            self.w_progress.value = (f"<small style='color:#1565c0'>⬆ into NOMAD ({html.escape(folder or 'top level')}"
                                     f"): {100 * sent / max(size, 1):.0f} % ({_mb(sent)} of {_mb(size)}, "
                                     f"{sent / max(time.time() - t0, 1e-3) / 1e6:.1f} MB/s)</small>")

        def status(text):
            self.w_progress.value = _ok(f"⏳ {html.escape(text)}", None)
        names = self._names(paths)
        self.client.upload(list(zip(paths, names)), upload_id=uid, folder=folder, tmp_dir=self.work_dir,
                           progress=progress or prog, status=status)
        try:
            self.client.wait_processed(uid, timeout=1800)
        except Exception:  # noqa: BLE001
            pass
        self.tree.load(self.client, uid)
        self.tree.set_folder(clean_folder(self.folder), notify=False)
        out = {os.path.abspath(p): {"url": self.client.url, "upload_id": uid,
                                    "path": f"{folder}/{n}" if folder else n} for p, n in zip(paths, names)}
        self.w_progress.value = _ok(f"✔ {len(paths)} file(s) stored in NOMAD: {html.escape(folder or 'top level')} "
                                    f"of the project ({time.time() - t0:.0f} s)")
        return out

    @staticmethod
    def _names(paths):
        seen, out = set(), []
        for p in paths:
            n = os.path.basename(p)
            b, e = os.path.splitext(n)
            k = 2
            while n in seen:
                n, k = f"{b}_{k}{e}", k + 1
            seen.add(n)
            out.append(n)
        return out

    def upload_results(self, files, folder="", upload_name="", progress=None, status=None):
        """Results of the app into ``folder`` of the chosen project (a new project is created if "new project"
        is chosen; ``upload_name`` names it).  Returns dict(upload_id, folder, files, gui_url)."""
        uid = self.ensure_project(upload_name)
        r = self.client.upload(files, upload_id=uid, folder=clean_folder(folder), tmp_dir=self.work_dir,
                               progress=progress, status=status)
        self._bg(self.tree.load, self.client, uid)
        return r
