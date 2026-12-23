# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""GUI of emingest (Jupyter, Voila, Solara, NOMAD dashboard).

Tabs
----
1. **Files**      add any number of files (from your computer: chunked transfer with progress; in Jupyter also from
                  local folders; files already in the chosen NOMAD project from its file tree, where folders are
                  chosen and created and files dropped into them); format and kind (image, diffraction, spectrum,
                  focal / tilt series, 4D-STEM, spectrum image ...) are detected and can be changed
2. **Metadata**   the fields of NXem / pynxtools (required ``*``, recommended ``°``), users with ORCID (linked to
                  their NOMAD accounts: the authors of the entries), rich-text
                  description of the experiment and of the sample's history
3. **elabFTW**    import an experiment or a resource (item) of elabFTW (server, or an ``.eln`` export: a path, a
                  file of tab 1 or one in the NOMAD project): metadata, main text, linked sample, attachments
4. **NOMAD**      upload the files with ELN entry and ``eln_data.yaml`` into a new or an existing upload (folder);
                  NXem conversion by the NOMAD action (on a worker) or here before uploading; NXem files in the
                  folder, the original data (optional) in its subfolder ``original_data``; users with a NOMAD
                  account optionally co-authors of the upload
"""
from __future__ import annotations

import html
import os
import posixpath
import re
import shutil
import tempfile
import threading
import time
import json
import traceback

import base64

import ipywidgets as W
import yaml

from . import __version__, formats, richtext
from . import convert as cv
from . import elabftw as elab
from . import eln as elnm
from . import assistant
from . import meta_templates as mtpl
from . import metadata as md
from .nomad import NomadError
from .datasource import CUSTOM, NEW, OTHER, THIS, DataSource, api_url_candidates  # noqa: F401  (api_url_candidates: moved)
from .nomad_project import upload_button
from .progress import StepProgress

ACTION_ID = "emingest_nomad.actions:emingest_nxem_conversion"
ACTION_LIMIT_MIN = int(os.environ.get("EMINGEST_ACTION_LIMIT_MIN", "30"))   # then: stop it, convert here
ORIGINALS = "original_data"
NOMAD_ELN = "nomad:"                          # value prefix of .eln files of the NOMAD project in tab 3
MARK = {md.REQUIRED: "<span style='color:#c62828' title='required by NXem'>*</span>",
        md.RECOMMENDED: "<span style='color:#ef6c00' title='recommended by NXem'>°</span>",
        md.OPTIONAL: "<span style='color:#bbb'>&nbsp;</span>"}
SECTIONS = [("entry", "Experiment"), ("project", "Project"), ("sample", "Sample"), ("instrument", "Instrument")]
OPEN_CHOICES = {"physical_form", "emitter_type", "operation_mode"}


def _L(**kw):
    return W.Layout(**kw)


def _ok(msg, ok=True):
    c = "green" if ok else "crimson"
    return f"<span style='color:{c}'>{html.escape(str(msg))}</span>"


def _mb(n):
    n = float(n or 0)
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.1f} MB" if n >= 1e5 else f"{n / 1e3:.0f} kB"


def safe_name(s, default="tem"):
    s = re.sub(r"[^\w.-]+", "_", str(s or "")).strip("._")
    return s[:60] or default


MANUAL_URL = "https://github.com/christophys/EMingest/blob/main/docs/EMingest_manual.pdf"


class App:
    # The modules of the kind of data: a subclass (e.g. the Data Assistant of NOMAD_DataAssistant) can replace
    # them -- also per instance, e.g. when the technique changes -- by objects with the same functions.
    md = md
    cv = cv
    SECTIONS = SECTIONS
    ACTION_ID = ACTION_ID
    ASSISTANT = assistant.Assistant    # the chatbot (a subclass can extend it)
    ALLOW_NO_FILES = False             # True: a data set without files (an ELN entry only) can be uploaded
    NEXUS_DEFINITIONS = ("NXem",)    # NeXus files of these definitions in tab 1 are a transfer
    formats = formats
    elnm = elnm

    @property
    def ingest(self):
        from . import ingest
        return ingest

    def _chat_context(self):
        """What the chatbot may read and do in the app (:class:`emingest.assistant.Context`)."""
        return _AppContext(self)

    @property
    def naming(self):
        from . import naming
        return naming

    def __init__(self, work_dir=None, server_mode=False, nomad_url="production", token="", elab_url="",
                 in_nomad=False, cookies=None):
        from .browserstore import BrowserStore
        self.store = BrowserStore(cookies)     # settings remembered in the browser (never tokens)
        self.server_mode = server_mode
        self.in_nomad = in_nomad
        self.work_dir = os.path.abspath(work_dir or tempfile.mkdtemp(prefix="emingest_"))
        self.files_dir = os.path.join(self.work_dir, "files")
        self.out_root = os.path.join(self.work_dir, "out")
        os.makedirs(self.files_dir, exist_ok=True)
        self.files = {}                       # name -> info (self.formats.inspect_file + kind_user, source, ready)
        self.lock = threading.RLock()
        self._render_lock = threading.RLock()          # see _render_table
        self._busy = False
        self.elab_result = None
        self.elab_client = None
        self.last_instance = None
        self._me = {}                         # NOMAD user (users/me) once connected
        self._elab_url = elab_url or os.environ.get("EMINGEST_ELABFTW_URL", "")
        self._nomad_url, self._token = nomad_url, token
        self._build(nomad_url, token)

    @property
    def out(self):
        """The NOMAD client of the results block (tab 4: the NOMAD of tab 1, or another one), or None."""
        return self.target.client if getattr(self, "target", None) is not None else None

    @property
    def client(self):
        """The connected NOMAD client of the data source panel (tab 1), or None."""
        return self.source.client if getattr(self, "source", None) is not None else None

    # ================================================================== UI
    def _build(self, nomad_url, token):
        hdr = W.HTML(f"<h3 style='margin:4px 0'>TEM data &rarr; NOMAD <small style='color:#777'>EMingest "
                     f"{__version__}</small> <small style='font-weight:normal;font-size:13px'><a href='{MANUAL_URL}' "
                     f"target='_blank' rel='noopener'>&#128214; User manual (PDF)</a></small></h3><small>Add files (tab 1), describe them (tab 2, or import from "
                     f"elabFTW in tab 3) and upload them to NOMAD (tab 4) &mdash; or let the chatbot (tab 5) "
                     f"guide you.</small>")
        self.w_log = W.Output(layout=_L(max_height="160px", overflow="auto", border="1px solid #eee"))
        tab1 = self._files_tab()
        self._target_block()                         # authors are needed by tab 2 already
        self.tabs = W.Tab(children=[tab1, self._meta_tab(), self._elab_tab(),
                                    self._nomad_tab(nomad_url, token), self._chat_tab()])
        for i, t in enumerate(["1 · Files", "2 · Metadata", "3 · elabFTW import", "4 · To NOMAD", "5 · Chatbot"]):
            self.tabs.set_title(i, t)
        self.tabs.observe(lambda ch: ch["new"] == 4 and self.chat_open(), names="selected_index")
        self.ui = W.VBox([hdr, self.w_banner, self.tabs, W.HTML("<small>log</small>"), self.w_log])
        self._refresh_check()

    def log(self, msg):
        with self.w_log:
            print(time.strftime("%H:%M:%S"), msg)

    def _target_block(self):
        """Where the data set goes (tab 4): the results block shared by the dashboards (emingest.target)."""
        from .target import ResultTarget
        self.target = ResultTarget(
            self.source, store=self.store, app="emingest", what="data set and its conversion",
            work_dir=self.work_dir, naming_default=os.environ.get("EMINGEST_NAMING", "on") != "off",
            show_codes=("proj", "nameabr", "exp", "sample", "version"),
            folder_hint="folder in the project (default: EM/<PROJ>_<NAMEABR>_<EXP>_<SAMPLE>_<date>)",
            base_hint="base name of the ELN files (default: from the title)", on_change=self._refresh_check,
            preview=False)                           # the names of the data set: "Preview names" (tab 4)

    # ------------------------------------------------------------------ tab 1: files
    def _files_tab(self):
        self.w_up_progress = W.HTML()
        extra = None
        if not self.server_mode:
            self.w_path = W.Text(placeholder="file or folder on this computer", layout=_L(width="400px"))
            b = W.Button(description="add", icon="plus", layout=_L(width="80px"))
            b.on_click(lambda _: self.add_local(self.w_path.value))
            self.w_recursive = W.Checkbox(value=False, description="with subfolders", indent=False,
                                          layout=_L(width="140px"))
            extra = [W.HBox([W.HTML("<small>or a file / folder of this computer:</small>", layout=_L(width="190px")),
                             self.w_path, self.w_recursive, b])]
        # the data source panel shared by the dashboards: NOMAD (instance, token, project, file tree) and the
        # files of the user's computer (drop zone, folder in the project)
        self.source = DataSource(
            what="files", server_mode=self.server_mode, work_dir=self.work_dir, default_project="new",
            open_label="process the selected files", store_default=False, local_extra=extra,
            open_tooltip="add the selected files (and all files of selected folders) to the files of this data "
                         "set; they are not uploaded again",
            on_nomad=lambda sel: self.add_nomad_files(sel.paths), on_local=self._ds_local,
            target=lambda f: self._upload_target(f)[0], default_url=self._nomad_url, token=self._token,
            keep_note="kept here until the data set is uploaded (tab 4)",
            help_html="<p style='margin:2px 0'><b>EMingest</b>: the folder is the folder of the data set (NXem "
                      "files, ELN entry; tab 4); files from your computer go into its subfolder for the original "
                      "data. Files of the project are processed where they are.</p>")
        self.tree = self.source.tree
        self.tree.mark = "   ◀ data set"
        self.tree.new_text = "new project: no files yet — drop files below, or upload them with the data set (tab 4)"
        self.tree.on_load = lambda: hasattr(self, "w_eln_tab1") and self._refresh_eln_choices()
        self.source.on_folder.append(self._tree_folder)
        self.source.on_connect.append(lambda _ds: self._connected())
        rows = [self.source.box]
        exts = ", ".join(self.formats.supported_extensions())
        rows.append(W.HTML(f"<small>Any number of files, of any size (transferred in chunks). Other files (notes, "
                           f"PDFs …) are uploaded as they are.</small><details style='font-size:12px;color:#666'>"
                           f"<summary>formats read by rosettasciio / pynxtools-em; Nion Swift exports: .npy + .json of the same "
                           f"name, or both in one .zip</summary>{html.escape(exts)}"
                           f"</details>"))
        rows.append(self.w_up_progress)
        self.w_table = W.HTML()
        self.w_sel = W.SelectMultiple(options=[], rows=6, layout=_L(width="420px"))
        self.w_kind = W.Dropdown(options=self.formats.KINDS, layout=_L(width="170px"))
        b_kind = W.Button(description="set kind", layout=_L(width="90px"))
        b_kind.on_click(lambda _: self._set_kind())
        b_rm = W.Button(description="remove", icon="trash", layout=_L(width="100px"))
        b_rm.on_click(lambda _: self._remove())
        b_hint = W.Button(description="metadata from the files", icon="magic", layout=_L(width="200px"),
                          tooltip="high tension, microscope and acquisition time found in the files -> tab 2")
        b_hint.on_click(lambda _: self._apply_file_hints())
        rows += [self.w_table,
                 W.HBox([self.w_sel, W.VBox([W.HTML("<small>selected files:</small>"),
                                             W.HBox([self.w_kind, b_kind]), b_rm, b_hint])])]
        self._render_table()
        return W.VBox(rows)

    def _ds_local(self, paths, stored):
        """Files transferred from the user's computer (and perhaps stored in NOMAD): files of the data set."""
        for p in paths:
            st = stored.get(os.path.abspath(p))
            extra = {"nomad_path": st["path"], "nomad_upload": st["upload_id"]} if st else None
            self._add_file(p, "NOMAD" if st else "your computer", name=self._unique(os.path.basename(p)),
                           extra=extra)

    # ------------------------------------------------------------------ files already in NOMAD
    def _tree_folder(self, folder):
        orig = (self.w_orig_name.value.strip().strip("/") or ORIGINALS) if hasattr(self, "w_orig_name") else ORIGINALS
        if folder and posixpath.basename(folder) == orig:       # the originals of a data set: its folder is above
            self.source.set_folder(posixpath.dirname(folder))
            return
        if hasattr(self, "w_folder") and self.w_folder.value.strip().strip("/") != folder:
            self.w_folder.value = folder

    def _project_ids(self):
        return {p["upload_id"] for p in self.source.projects} | {self.source.upload_id}

    def _nomad_local(self, upload_id, path, progress=None):
        """Local path of a raw file of the upload: the file itself if this dashboard runs inside NOMAD (read only),
        else a download into the session folder."""
        if upload_id not in self._project_ids():
            raise ValueError(f"{upload_id} is not one of your projects")
        return self.source.local_copy(upload_id, path, os.path.join(self.files_dir, "_nomad"), progress=progress)

    def add_nomad_files(self, paths):
        """Files of the chosen NOMAD project as files of the data set (not uploaded again)."""
        uid = self.source.upload_id
        if not uid:
            self.tree.w_info.value = _ok("choose a project with files", False)
            return 0
        have = {f.get("nomad_path") for f in self.files.values() if f.get("nomad_upload") == uid}
        n = 0
        for k, p in enumerate(paths):
            if p in have:
                continue
            try:
                def prog(d, t, p=p, k=k):
                    self.w_up_progress.value = (f"<span style='color:#1565c0'>⬇ {html.escape(p)} ({k + 1} of "
                                                f"{len(paths)}): {100 * d / max(t, 1):.0f} %</span>")
                local = self._nomad_local(uid, p, progress=prog)
            except (NomadError, ValueError, OSError) as e:
                self.w_up_progress.value = _ok(f"{p}: {e}", False)
                continue
            self._add_file(local, "NOMAD", name=self._unique(posixpath.basename(p)),
                           extra={"nomad_path": p, "nomad_upload": uid})
            n += 1
        self.w_up_progress.value = _ok(f"✔ {n} file(s) of the project added (they stay where they are in NOMAD)")
        if not self.source.folder and paths and not self.w_folder.value.strip():
            d = posixpath.dirname(paths[0])
            if posixpath.basename(d) == (self.w_orig_name.value.strip() or "original_data"):
                d = posixpath.dirname(d)
            if d:
                self.source.set_folder(d)
        return n

    def _upload_target(self, folder=None):
        folder = (self.source.folder if folder is None else folder) or self._names(self.get_meta())[1]
        sub = self.w_orig_name.value.strip().strip("/") if self.w_orig.value else ""
        return "/".join(x for x in (folder, sub) if x), folder

    def _unique(self, name):
        base, ext = os.path.splitext(name)
        if name.lower().endswith(".mrc.mdoc"):
            base, ext = name[:-9], name[-9:]
        n, k = name, 2
        with self.lock:
            while n in self.files or os.path.exists(os.path.join(self.files_dir, n)):
                n, k = f"{base}_{k}{ext}", k + 1
        return n

    def add_local(self, path):
        """Add a local file or the files of a folder (Jupyter; not in server mode)."""
        if self.server_mode:
            self.log("adding files of the server is not possible here")
            return 0
        path = os.path.expanduser(str(path or "").strip())
        paths = []
        if os.path.isfile(path):
            paths = [path]
        elif os.path.isdir(path):
            if getattr(self, "w_recursive", None) is not None and self.w_recursive.value:
                for r, _d, fs in os.walk(path):
                    paths += [os.path.join(r, f) for f in sorted(fs) if not f.startswith(".")]
            else:
                paths = [os.path.join(path, f) for f in sorted(os.listdir(path))
                         if os.path.isfile(os.path.join(path, f)) and not f.startswith(".")]
        else:
            self.log(f"not found: {path}")
            return 0
        for p in paths:
            self._add_file(p, "local", copy=False)
        self.log(f"added {len(paths)} file(s)")
        return len(paths)

    def _add_file(self, path, source, copy=False, inspect_now=False, name=None, extra=None):
        name = name or os.path.basename(path)
        with self.lock:
            if name in self.files and self.files[name]["path"] != path:
                name = self._unique(name)
            self.files[name] = {"name": name, "path": path, "size": os.path.getsize(path), "source": source,
                                "kind": "", "format": "…", "readers": [], "shape": [], "note": "inspecting …",
                                "ready": False, "kind_user": "", **(extra or {})}
        self._render_table()
        if inspect_now:
            self._inspect(name)
        else:
            threading.Thread(target=self._inspect, args=(name,), daemon=True).start()
        return name

    def _inspect(self, name):
        with self.lock:
            f = self.files.get(name)
        if not f:
            return
        try:
            info = self.formats.inspect_file(f["path"])
        except Exception as e:  # noqa: BLE001
            info = {"note": f"inspection failed: {e}", "kind": "other", "format": "?"}
        info.pop("name", None)
        info.pop("path", None)
        with self.lock:
            if name in self.files:
                self.files[name].update(info, ready=True)
        self._render_table()
        self._refresh_meta_files()
        if name.lower().endswith(".eln"):
            self._refresh_eln_choices()
        self._after_inspect()

    def wait_inspected(self, timeout=600):
        t0 = time.time()
        while time.time() - t0 < timeout:
            with self.lock:
                if all(f["ready"] for f in self.files.values()):
                    return True
            time.sleep(0.2)
        return False

    def kind(self, f):
        return f.get("kind_user") or f.get("kind") or "other"

    def _render_table(self):
        # one rendering at a time, each from the files as they are then: a rendering that read them earlier cannot
        # overwrite a newer one (the inspection threads render when they finish)
        with self._render_lock:
            self._render_table_now()

    def _render_table_now(self):
        with self.lock:
            fl = list(self.files.values())
        if not fl:
            self.w_table.value = "<i style='color:#777'>no files yet</i>"
            self.w_sel.options = []
            return
        th = "".join(f"<th style='text-align:left;padding:2px 8px;border-bottom:1px solid #ccc'>{h}</th>"
                     for h in ("#", "file", "size", "format", "read by", "kind", "shape", "note"))
        rows = []
        for i, f in enumerate(fl):
            kind = self.kind(f)
            if f.get("kind_user"):
                kind = f"<b>{html.escape(kind)}</b> <small>(set)</small>"
            else:
                kind = html.escape(kind) if f["ready"] else "…"
            rd = ", ".join(f.get("readers") or []) or ("<span style='color:#999'>as is</span>" if f["ready"] else "")
            nm = html.escape(f["name"]) + (f"<br><small style='color:#2e7d32'>in NOMAD: "
                                           f"{html.escape(f['nomad_path'])}</small>" if f.get("nomad_path") else "")
            rows.append("<tr>" + "".join(f"<td style='padding:1px 8px'>{c}</td>" for c in (
                i + 1, nm, _mb(f["size"]), html.escape(str(f.get("format") or "")), rd, kind,
                "×".join(str(x) for x in f.get("shape") or []), f"<small>{html.escape(str(f.get('note') or ''))}"
                                                                 f"</small>")) + "</tr>")
        tot = sum(f["size"] for f in fl)
        conv = sum(1 for f in fl if f["ready"] and self.cv.convertible(f.get("path") or f["name"])
                   and not self.formats.is_sidecar(f["name"]))
        self.w_table.value = (f"<div style='max-height:340px;overflow:auto'><table style='border-collapse:collapse;"
                              f"font-size:13px'><tr>{th}</tr>{''.join(rows)}</table></div><small>{len(fl)} file(s), "
                              f"{_mb(tot)}; {conv} can be converted to NXem</small>")
        sel = [s for s in self.w_sel.value if s in self.files]
        self.w_sel.options = [f["name"] for f in fl]
        self.w_sel.value = tuple(sel)

    def _set_kind(self):
        with self.lock:
            for n in self.w_sel.value:
                if n in self.files:
                    self.files[n]["kind_user"] = self.w_kind.value
        self._render_table()

    def _remove(self):
        with self.lock:
            for n in self.w_sel.value:
                f = self.files.pop(n, None)
                if f and f["path"].startswith(self.files_dir):
                    try:
                        os.remove(f["path"])
                    except OSError:
                        pass
        self.w_sel.value = ()
        self._render_table()
        self._refresh_meta_files()

    # ------------------------------------------------------------------ NXem files in tab 1: a transfer
    SIDE_FILES = ("eln_data.yaml", ".archive.yaml", ".archive.json", "readme.md", ".eln")

    def nxem_files(self):
        """(NXem files, other data files) of tab 1, without the side files of a data set (eln_data.yaml, ELN
        archive, README.md)."""
        with self.lock:
            fl = list(self.files.values())
        data = [f for f in fl if not f["name"].lower().endswith(self.SIDE_FILES)]
        nx = [f for f in data if f.get("format") == "NeXus" and
              any(d in str(f.get("note")).split() for d in self.NEXUS_DEFINITIONS)]
        return nx, [f for f in data if f not in nx]

    @property
    def is_transfer(self):
        """Only NXem files (and the side files of their data set) in tab 1: they are moved as they are."""
        nx, other = self.nxem_files()
        return bool(nx) and not other

    def _after_inspect(self):
        """When all files of tab 1 are inspected and they are NXem files: their metadata into tab 2 and the authors
        into tab 4 (empty fields only), and tab 4 set up for a transfer (another Oasis, no conversion)."""
        with self.lock:
            if not all(f["ready"] for f in self.files.values()):
                return
            names = tuple(sorted(self.files))
        if names == getattr(self, "_transfer_seen", None):
            return
        self._transfer_seen = names
        nx, other = self.nxem_files()
        if nx and not other:
            n = self._meta_from_nxem(nx)
            self._set_transfer(True)
            self.log(f"{len(nx)} NXem file(s): {n} value(s) of their metadata put into empty fields of tabs 2 and "
                     "4; tab 4 is set up to transfer them to another Oasis without conversion")
        else:
            self._set_transfer(False)

    def _meta_from_nxem(self, nx):
        """Metadata of the NXem files (and of the eln_data.yaml / ELN archives next to them) into the empty fields of
        tabs 2 and 4.  A field on which they disagree is a conflict: it is not filled (and not required for the
        transfer), so that every file keeps its own value."""
        records = []
        with self.lock:
            side = [f for f in self.files.values() if f["name"].lower().endswith(("eln_data.yaml", ".archive.yaml"))]
        for f in side:                       # the eln_data.yaml / ELN archive of a data set: the fullest record
            try:
                with open(f["path"], encoding="utf-8") as fh:
                    d = yaml.safe_load(fh) or {}
                records.append(self.elnm.meta_from_archive(d, resolve=self._archive_resolver(f)) if "data" in d
                               else self.md.from_eln_data(d))
            except Exception as e:  # noqa: BLE001
                self.log(f"{f['name']}: {e}")
        for f in nx:
            try:
                records.append(self.md.from_nxem(f["path"]))
            except Exception as e:  # noqa: BLE001
                self.log(f"{f['name']}: {e}")
        merged, conflicts = self.md.combine(records)
        self._conflicts = conflicts
        cur = self.get_meta()
        for (sec, key), v in (getattr(self, "_auto_filled", None) or {}).items():
            if (cur.get(sec) or {}).get(key) == v:          # filled from earlier files, not edited since: again
                cur[sec][key] = ""
        before = json.dumps(cur, sort_keys=True, default=str)
        cur = self.md.merge(cur, merged)
        self._auto_filled = {(sec, k): v for sec in ("entry", "project", "sample", "instrument")
                             for k, v in (cur.get(sec) or {}).items()
                             if v not in (None, "") and v != (json.loads(before).get(sec) or {}).get(k)}
        self.set_meta(cur)
        after = json.loads(json.dumps(cur, sort_keys=True, default=str))
        old = json.loads(before)
        return sum(1 for sec in ("entry", "sample", "instrument", "project") for k, v in (after.get(sec) or {}).items()
                   if v and v != (old.get(sec) or {}).get(k)) + max(0, len([u for u in after.get("users") or []
                                                                             if any(u.values())]) -
                                                                    len([u for u in old.get("users") or []
                                                                         if any(u.values())]))

    def conflict_labels(self):
        lab = {(f[0], f[1]): f[2] for f in self.md.FIELDS}
        return [lab.get(c, f"{c[0]} {c[1]}") for c in getattr(self, "_conflicts", None) or []]

    def _set_transfer(self, on):
        """Tab 4 for a transfer of NXem files (another Oasis, no conversion), or back to what it was before."""
        w_conv = getattr(self, "w_conv", None)
        if w_conv is None:
            return
        t = self.target
        if on:
            if not getattr(self, "_transfer_prev", None):
                self._transfer_prev = (t.w_where.value, w_conv.value)
                t.w_where.value, w_conv.value = "other", "none"
                self._orig_state()
            self.w_transfer_note.value = (
                "<div style='padding:3px 8px;background:#e8f5e9;border:1px solid #c8e6c9;font-size:13px'>"
                "<b>Transfer:</b> tab 1 holds NXem files, so they are copied as they are (no conversion) to another "
                "Oasis, with an updated ELN entry and README. Connect to that Oasis below, or choose 'the same NOMAD' "
                "to only update the metadata." + (
                    "<br><b>Conflicting metadata</b> in the files, therefore not filled in and not used (each file "
                    "keeps its own): " + html.escape(", ".join(self.conflict_labels())) if self.conflict_labels()
                    else "") + "</div>")
        elif not on and getattr(self, "_transfer_prev", None):
            if (t.w_where.value, w_conv.value) == ("other", "none"):     # not changed by the user since
                t.w_where.value, w_conv.value = self._transfer_prev
            self._transfer_prev = None
            self.w_transfer_note.value = ""
            self._orig_state()

    def _apply_file_hints(self):
        with self.lock:
            infos = [f for f in self.files.values() if f["ready"]]
        hints = self.md.from_file_hints(infos)
        n = sum(len(v) for v in hints.values())
        cur = self.get_meta()
        for f in infos:                         # NXem files (e.g. written by tem-provenance): their metadata
            if f.get("format") == "NeXus" and "NXem" in str(f.get("note")):
                try:
                    nx = self.md.from_nxem(f["path"])
                except Exception as e:  # noqa: BLE001
                    self.log(f"{f['name']}: {e}")
                    continue
                cur = self.md.merge(cur, nx)
                n += sum(1 for sec in ("entry", "sample", "instrument") for v in nx[sec].values() if v)
        self.set_meta(self.md.merge(cur, hints))
        self.log(f"{n} value(s) from the files put into empty fields of tab 2" if n else
                 "no acquisition metadata found in the files")

    # ------------------------------------------------------------------ tab 2: metadata
    def _field_widget(self, sec, key, typ):
        lay = _L(width="330px")
        if typ == "bool":
            return W.Checkbox(value=False, indent=False, layout=_L(width="330px"))
        if typ.startswith("choice:"):
            opts = typ[7:].split("|")
            if key in OPEN_CHOICES:
                return W.Combobox(options=[o for o in opts if o], ensure_option=False, layout=lay,
                                  placeholder="choose or type")
            return W.Dropdown(options=opts, value=opts[0], layout=lay)
        ph = {"datetime": "YYYY-MM-DD HH:MM (local time)", "float": "number"}.get(typ, "")
        return W.Text(placeholder=ph, layout=lay)

    def _meta_tab(self):
        self.mw = {}
        blocks = []
        for sec, title in self.SECTIONS:
            rows = [W.HTML(f"<b style='font-size:14px'>{title}</b>")]
            for s, key, label, level, typ, helptext in self.md.FIELDS:
                if s != sec:
                    continue
                w = self._field_widget(s, key, typ)
                self.mw[(s, key)] = w
                w.observe(lambda _ch: self._refresh_check(), names="value")
                rows.append(W.HBox([W.HTML(f"{MARK[level]} {html.escape(label)}", layout=_L(width="170px")), w,
                                    W.HTML(f"<small style='color:#777'>{html.escape(helptext)}</small>",
                                           layout=_L(width="330px"))]))
            blocks.append(W.VBox(rows, layout=_L(margin="0 0 8px 0")))
        self.w_tags = W.Text(placeholder="comma-separated", layout=_L(width="330px"))
        blocks.insert(2, W.HBox([W.HTML(f"{MARK[self.md.OPTIONAL]} Tags", layout=_L(width="170px")), self.w_tags]))
        # users: the authors of the results block (tab 4), shared by the dashboards
        self.w_users = self.target.authors.w_rows
        users = W.HTML("<b style='font-size:14px'>Users</b> <small>(NXem /ENTRY/userID: name, affiliation, ORCID, "
                       "e-mail): entered in tab 4 under <i>Authors</i></small>")
        # rich text
        self.rte = {}
        rich = []
        for sec, key, label in self.md.HTML_FIELDS:
            ph = ("What was measured and why; conditions, procedure, observations, problems ..." if key ==
                  "experiment_description" else "Origin, synthesis / growth, preparation (FIB, ion milling, "
                                                "crushing ...), storage, earlier measurements ...")
            w = richtext.RichTextEditor(placeholder=ph, height="150px", width="1000px")
            w.observe(lambda _ch: self._refresh_check(), names="value")
            self.rte[(sec, key)] = w
            rich += [W.HTML(f"<b style='font-size:14px'>{html.escape(label)}</b>{MARK[self.md.RECOMMENDED]}"
                            if key == "experiment_description" else f"<b style='font-size:14px'>"
                                                                       f"{html.escape(label)}</b>"), w]
        # reuse metadata of an earlier data set
        self.w_meta_src = W.Dropdown(options=[("(a *eln_data.yaml / *.archive.yaml in tab 1)", "")],
                                     layout=_L(width="420px"))
        b_load = W.Button(description="fill from file", icon="upload", layout=_L(width="130px"))
        b_load.on_click(lambda _: self._load_meta_file())
        self.w_meta_overwrite = W.Checkbox(value=False, description="overwrite filled fields", indent=False,
                                     layout=_L(width="auto"))
        self.w_check = W.HTML()
        legend = W.HTML(f"<small>{MARK[self.md.REQUIRED]} required and {MARK[self.md.RECOMMENDED]} recommended by the NXem "
                        f"application definition (pynxtools); the description and the sample history (rich text) "
                        f"go to the NOMAD ELN entry, as plain text also into NXem.</small>")
        exp, proj, tags, sample, instr = blocks
        self._components = []
        self.w_components = W.HTML()
        sample.children = tuple(sample.children) + (self.w_components,)
        return W.VBox([legend, self.w_check, W.HBox([W.HTML("Reuse metadata:", layout=_L(width="120px")),
                                                     self.w_meta_src, self.w_meta_overwrite, b_load]),
                       self._templates_box()]
                      + rich[:2] + [exp, proj, tags, users, sample] + rich[2:] + [instr])

    # ------------------------------------------------------------------ tab 2: metadata templates
    def _templates_box(self):
        """Save the metadata of the form as a template (on the server, per user or for all users), load and
        delete templates; download the metadata as a file and load such a file (or an eln_data.yaml / ELN
        archive) from disk."""
        lab = lambda t: W.HTML(t, layout=_L(width="120px"))  # noqa: E731
        self.w_tpl_sel = W.Dropdown(options=[("(no saved templates)", "")], layout=_L(width="420px"))
        b_tload = W.Button(description="load", icon="folder-open", layout=_L(width="80px"),
                           tooltip="fill the form from the template (see 'overwrite filled fields')")
        b_tdel = W.Button(description="delete", icon="trash", layout=_L(width="90px"))
        self.w_tpl_name = W.Text(placeholder="name of the template, e.g. 'JEM-ARM200F, STO samples'",
                                 layout=_L(width="420px"))
        self.w_tpl_shared = W.Checkbox(value=False, description="for all users", indent=False,
                                       layout=_L(width="auto"),
                                       tooltip="visible to all users of this NOMAD (e.g. instrument settings)")
        b_tsave = W.Button(description="save", icon="save", layout=_L(width="80px"),
                           tooltip="save the metadata of this form (without the eLabFTW link of the data set)")
        b_tdl = W.Button(description="download", icon="download", layout=_L(width="110px"),
                         tooltip="the metadata of this form as a file (.yaml), to load again later")
        self.w_tpl_link = W.HTML()
        self.w_tpl_status = W.HTML()
        b_tload.on_click(lambda _: self._template_load())
        b_tdel.on_click(lambda _: self._template_delete())
        b_tsave.on_click(lambda _: self._template_save())
        b_tdl.on_click(lambda _: self._template_download())
        if self.server_mode:
            self.w_tpl_up = upload_button(accept=".yaml,.yml,.json", multiple=False, label="Load from disk",
                                          width="220px")
            if self.w_tpl_up is not None:
                self.w_tpl_up.observe(lambda ch: ch["new"] and threading.Thread(
                    target=self._template_upload_vuetify, daemon=True).start(), names="file_info")
        else:
            self.w_tpl_up = None
        if self.w_tpl_up is None:
            self.w_tpl_up = W.FileUpload(accept=".yaml,.yml,.json", multiple=False, description="Load from disk",
                                         layout=_L(width="160px"))
            self.w_tpl_up.observe(lambda ch: self._template_upload_ipy(ch["new"]), names="value")
        self._refresh_templates()
        return W.VBox([
            W.HBox([lab("Templates:"), self.w_tpl_sel, b_tload, b_tdel]),
            W.HBox([lab(""), self.w_tpl_name, self.w_tpl_shared, b_tsave]),
            W.HBox([lab("File:"), b_tdl, self.w_tpl_link, W.Box([self.w_tpl_up], layout=_L(margin="0 0 0 8px"))]),
            W.HBox([lab(""), self.w_tpl_status])])

    def _tpl_user(self):
        """(user id, user name) for the templates; None if signed-in user is required but missing."""
        if self._me.get("user_id"):
            return str(self._me["user_id"]), str(self._me.get("name") or self._me.get("username") or "")
        if self.in_nomad:
            return None
        return "local", ""

    def _tpl_msg(self, msg, ok=True):
        self.w_tpl_status.value = _ok(msg, ok)
        self.log(msg)

    def _refresh_templates(self, select=None):
        u = self._tpl_user()
        items = mtpl.listing(u[0]) if u else []
        self._templates = {t["path"]: t for t in items}
        opts = [((("👥 " if t["shared"] else "") + t["name"] + (f"  ({t['saved'][:10]}" + (
            f", {t['saved_by']})" if t["shared"] and t["saved_by"] else ")") if t["saved"] else "")), t["path"])
                for t in items]
        self.w_tpl_sel.options = opts or [("(no saved templates)" if u else "(sign in to NOMAD for templates)",
                                           "")]
        if select and select in self._templates:
            self.w_tpl_sel.value = select

    def _apply_template_meta(self, new, what):
        self.set_meta(self.md.merge(self.get_meta(), new, overwrite=self.w_meta_overwrite.value))
        self._tpl_msg(f"metadata taken from {what}" + ("" if self.w_meta_overwrite.value else
                                                       " (filled fields kept)"))

    def _template_load(self):
        path = self.w_tpl_sel.value
        if not path:
            self._tpl_msg("choose a template", False)
            return
        try:
            new, head = mtpl.load(path)
        except Exception as e:  # noqa: BLE001
            self._tpl_msg(f"cannot read the template: {e}", False)
            return
        self._apply_template_meta(new, f"template '{head.get('name') or os.path.basename(path)}'")

    def _template_save(self):
        u = self._tpl_user()
        if not u:
            self._tpl_msg("sign in to NOMAD to save templates", False)
            return
        name = self.w_tpl_name.value.strip()
        if not name:
            self._tpl_msg("give the template a name", False)
            return
        try:
            path = mtpl.save(self.get_meta(), name, u[0], u[1], shared=self.w_tpl_shared.value)
        except Exception as e:  # noqa: BLE001
            self._tpl_msg(f"cannot save the template: {e}", False)
            return
        self._refresh_templates(select=path)
        self._tpl_msg(f"template '{name}' saved" + (" for all users" if self.w_tpl_shared.value else ""))

    def _template_delete(self):
        path = self.w_tpl_sel.value
        u = self._tpl_user()
        if not path or not u:
            self._tpl_msg("choose a template", False)
            return
        name = (self._templates.get(path) or {}).get("name", "")
        try:
            mtpl.delete(path, u[0])
        except Exception as e:  # noqa: BLE001
            self._tpl_msg(f"cannot delete the template: {e}", False)
            return
        self._refresh_templates()
        self._tpl_msg(f"template '{name}' deleted")

    def _template_download(self):
        u = self._tpl_user() or ("", "")
        name = self.w_tpl_name.value.strip() or (self.w_tpl_sel.label or "").split("  (")[0].lstrip("👥 ").strip()
        if not name or name.startswith("("):
            name = "metadata " + time.strftime("%Y-%m-%d")
        text = mtpl.dump(self.get_meta(), name, u[1], u[0] if u[0] != "local" else "")
        fn = mtpl.slug(name) + ".emingest-metadata.yaml"
        b64 = base64.b64encode(text.encode("utf-8")).decode()
        self.w_tpl_link.value = (f"<a download='{html.escape(fn)}' href='data:application/x-yaml;base64,{b64}' "
                                 f"style='margin-left:8px'>💾 save {html.escape(fn)}</a>")
        self._tpl_msg("click the link to save the file")

    def _template_from_bytes(self, data, fname):
        try:
            new, head = mtpl.parse(data)
        except Exception as e:  # noqa: BLE001
            self._tpl_msg(f"cannot read {fname}: {e}", False)
            return
        self._apply_template_meta(new, f"{fname}" + (f" ('{head['name']}')" if head.get("name") and
                                                     head["name"] not in ("eln_data.yaml", "ELN archive") else ""))
        if head.get("name") and not self.w_tpl_name.value.strip() and head["name"] not in ("eln_data.yaml",
                                                                                          "ELN archive"):
            self.w_tpl_name.value = head["name"]

    def _template_upload_vuetify(self):
        try:
            files = self.w_tpl_up.get_files(timeout=60)
            for f in files[:1]:
                self._template_from_bytes(f["file_obj"].read(), os.path.basename(f["name"]))
        except Exception as e:  # noqa: BLE001
            self._tpl_msg(f"cannot load the file: {e}", False)
        finally:
            try:
                self.w_tpl_up.clear()
            except Exception:  # noqa: BLE001
                pass

    def _template_upload_ipy(self, value):
        items = list(value.values()) if isinstance(value, dict) else list(value or [])
        for it in items[:1]:
            content = it.get("content") if isinstance(it, dict) else getattr(it, "content", b"")
            name = (it.get("name") or (it.get("metadata") or {}).get("name") if isinstance(it, dict)
                    else getattr(it, "name", "file"))
            self._template_from_bytes(bytes(content), name or "file")

    # ------------------------------------------------------------------ users = authors of the results (tab 4)
    @property
    def _user_rows(self):
        return self.target.authors.rows

    def _add_user_row(self, u):
        return self.target.authors.add(u)

    def _show_link(self, entry, note=""):
        self.target.authors.show_link(entry, note)

    def _find_user(self, entry):
        self.target.authors.find(entry)

    def link_users(self):
        """Link the authors not linked yet to the user of the NOMAD of the results with exactly that name (if
        there is exactly one).  Returns the number of new links."""
        return self.target.authors.link_all()

    def get_meta(self):
        m = self.md.empty()
        for (sec, key), w in self.mw.items():
            v = w.value
            if isinstance(v, str):
                v = v.strip()
            m.setdefault(sec, {})[key] = v
        for (sec, key), w in self.rte.items():
            v = w.value or ""
            m[sec][key] = richtext.sanitize(v if "<" in v else richtext.from_text(v))
        m["users"] = self.target.authors.users() or [{}]
        m["tags"] = [t.strip() for t in self.w_tags.value.split(",") if t.strip()]
        m["source"] = dict(getattr(self, "_source", {}) or {})
        if getattr(self, "_components", None):
            m["sample"]["components"] = [dict(c) for c in self._components]
        return m

    def set_meta(self, m):
        for (sec, key), w in self.mw.items():
            v = (m.get(sec) or {}).get(key)
            if v is None:
                continue
            if isinstance(w, W.Checkbox):
                w.value = bool(v)
            elif isinstance(w, W.Dropdown):
                if str(v) in w.options:
                    w.value = str(v)
            else:
                w.value = "" if v is None else str(v)
        for (sec, key), w in self.rte.items():
            v = (m.get(sec) or {}).get(key)
            if v is not None:
                w.value = v if not isinstance(w, W.Textarea) else richtext.to_text(v)
        self.target.authors.set_users(m.get("users") or [{}])
        self.w_tags.value = ", ".join(m.get("tags") or [])
        self._source = dict(m.get("source") or {})
        if "components" in (m.get("sample") or {}):
            self._components = [dict(c) for c in m["sample"]["components"] or [] if isinstance(c, dict)]
            self.w_components.value = ("<small style='margin-left:174px'>components (from eLabFTW / the files): " +
                                       html.escape("; ".join(f"{c.get('name')}: {c.get('chemical_formula', '')}"
                                                             + (f" ({c['space_group']})" if c.get("space_group")
                                                                else "") for c in self._components)) + "</small>"
                                       if self._components else "")
        self._refresh_check()

    def _refresh_check(self):
        if not hasattr(self, "w_check") or not hasattr(self, "_user_rows"):
            return
        try:
            req, rec = self.md.check(self.get_meta())
        except Exception as e:  # noqa: BLE001
            self.w_check.value = _ok(f"check failed: {e}", False)
            return
        parts = []
        if req:
            parts.append(f"<span style='color:#c62828'>missing (required): {html.escape(', '.join(req))}</span>")
        if rec:
            parts.append(f"<span style='color:#ef6c00'>recommended: {html.escape(', '.join(rec))}</span>")
        self.w_check.value = ("<div style='padding:3px 6px;background:#fafafa;border:1px solid #eee'>" +
                              ("<br>".join(parts) if parts else "<span style='color:green'>✔ all required and "
                                                                "recommended fields are filled</span>") + "</div>")

    def _refresh_meta_files(self):
        with self.lock:
            opts = [(n, n) for n in self.files if n.lower().endswith(("eln_data.yaml", ".archive.yaml"))]
        self.w_meta_src.options = [("(a *eln_data.yaml / *.archive.yaml in tab 1)", "")] + opts

    def _load_meta_file(self):
        n = self.w_meta_src.value
        if not n:
            self.log("add an eln_data.yaml or an ELN archive (.archive.yaml) of an earlier data set in tab 1")
            return
        try:
            with open(self.files[n]["path"], encoding="utf-8") as f:
                d = yaml.safe_load(f) or {}
            new = self.elnm.meta_from_archive(d, resolve=self._archive_resolver(self.files[n])) if "data" in d \
                else self.md.from_eln_data(d)
        except Exception as e:  # noqa: BLE001
            self.log(f"cannot read {n}: {e}")
            return
        self.set_meta(self.md.merge(self.get_meta(), new, overwrite=self.w_meta_overwrite.value))
        self.log(f"metadata taken from {n}")

    def _archive_resolver(self, fi):
        """resolve(reference) -> archive dict of a sample / instrument entry referenced by an ELN archive: a file of
        tab 1 with that name, else the file in the NOMAD project (same upload) or the entry of another upload."""
        def resolve(ref):
            path = self.elnm._ref_path(ref)
            bn = os.path.basename(path) if path else ""
            with self.lock:
                loc = self.files.get(bn)
            try:
                if loc:
                    with open(loc["path"], encoding="utf-8") as f:
                        return yaml.safe_load(f) or {}
                if not self.client:
                    return None
                if path and fi.get("nomad_upload"):
                    raw = self.client._req("GET", f"/uploads/{fi['nomad_upload']}/raw/{self.client._qp(path)}",
                                           raw=True)
                    return yaml.safe_load(raw.decode("utf-8")) or {}
                m = re.match(r"^\.\./uploads/([^/]+)/archive/([^#]+)", str(ref or ""))
                if m:
                    r = self.client._req("GET", f"/entries/{m.group(2)}/archive")
                    return {"data": ((r.get("data") or {}).get("archive") or {}).get("data") or {}}
            except Exception as e:  # noqa: BLE001
                self.log(f"cannot read {bn or ref}: {e}")
            return None
        return resolve

    # ------------------------------------------------------------------ tab 3: elabFTW
    def _elab_tab(self):
        lab = lambda t: W.HTML(t, layout=_L(width="130px"))  # noqa: E731
        self.w_el_src = W.ToggleButtons(options=[("elabFTW server (API)", "api"), (".eln export file", "eln")],
                                        value="api", style={"button_width": "170px"})
        # --- server
        self.w_el_url = W.Text(value=self._elab_url, placeholder="https://eln.example.org  or the address of the "
                                                                     "entry (…/experiments.php?mode=view&id=42)",
                               layout=_L(width="560px"))
        self.w_el_type = W.ToggleButtons(options=[("experiment", "experiments"), ("resource / item", "items")],
                                         value="experiments", style={"button_width": "130px"})
        self.w_el_id = W.Text(placeholder="ID", layout=_L(width="120px"))
        self.w_el_key = W.Password(placeholder="API key (elabFTW: user panel → API keys; read access is enough)",
                                   layout=_L(width="560px"))
        self.w_el_verify = W.Checkbox(value=True, description="verify the TLS certificate", indent=False,
                                      layout=_L(width="auto"))
        box_api = W.VBox([W.HBox([lab("elabFTW address"), self.w_el_url]),
                          W.HBox([lab("entry"), self.w_el_type, W.HTML("&nbsp;ID&nbsp;"), self.w_el_id]),
                          W.HBox([lab("API key"), self.w_el_key]), W.HBox([lab(""), self.w_el_verify])])
        # --- .eln file
        self.w_eln_loc = W.Text(placeholder="/path/export.eln  ·  user@host:/var/elabftw/exports/  (folder: the "
                                            "newest .eln)  ·  or choose a file of tab 1 / NOMAD →",
                                layout=_L(width="500px"))
        self.w_eln_tab1 = W.Dropdown(options=[("(.eln files of tab 1 / in NOMAD)", "")], layout=_L(width="320px"))
        b_open = W.Button(description="open", icon="folder-open", layout=_L(width="90px"))
        b_open.on_click(lambda _: threading.Thread(target=self._eln_open, daemon=True).start())
        self.w_eln_filter = W.ToggleButtons(options=[("TEM sessions", "sessions"), ("experiments", "experiments"),
                                                     ("resources", "items"), ("all", "all")], value="sessions",
                                            style={"button_width": "110px"})
        self.w_eln_filter.observe(lambda _ch: self._eln_list(), names="value")
        self.w_eln_entries = W.Select(options=[], rows=7, layout=_L(width="760px"))
        self.w_eln_info = W.HTML()
        box_eln = W.VBox([W.HBox([lab(".eln file"), self.w_eln_loc, self.w_eln_tab1, b_open]), self.w_eln_info,
                          W.HBox([lab("show"), self.w_eln_filter]), W.HBox([lab("entry"), self.w_eln_entries])])
        # --- SSH (for an .eln file or acquisition folders on another computer)
        self.w_ssh_pw = W.Password(placeholder="SSH password (or a key below)", layout=_L(width="270px"))
        self.w_ssh_key = W.Textarea(placeholder="private key (-----BEGIN OPENSSH PRIVATE KEY----- …), optional",
                                    layout=_L(width="420px", height="58px"))
        self.w_ssh_pass = W.Password(placeholder="key passphrase", layout=_L(width="160px"))
        self.w_ssh_trust = W.Text(placeholder="accepted host key (SHA256:…)", layout=_L(width="420px"))
        self.w_ssh_info = W.HTML("<small>For locations <code>user@host:/path</code>. Host keys are checked against "
                                 "known_hosts; an unknown host shows its fingerprint to compare and accept. "
                                 "Credentials stay in this session's memory.</small>")
        self.box_ssh = W.VBox([W.HBox([lab("SSH"), self.w_ssh_pw, self.w_ssh_pass]),
                               W.HBox([lab(""), self.w_ssh_key]), W.HBox([lab("host key"), self.w_ssh_trust]),
                               W.HBox([lab(""), self.w_ssh_info])])
        acc_ssh = W.Accordion(children=[self.box_ssh])
        acc_ssh.set_title(0, "SSH access (remote .eln file or acquisition folders)")
        acc_ssh.selected_index = None
        self.w_el_src.observe(lambda _ch: self._el_src_vis(), names="value")
        self.box_api, self.box_eln = box_api, box_eln
        # --- common
        self.w_el_links = W.Checkbox(value=True, description="also read linked resources (e.g. the sample)",
                                     indent=False, layout=_L(width="auto"))
        self.w_el_tz = W.Text(value="Europe/Rome", description="facility time zone",
                              style={"description_width": "initial"}, layout=_L(width="300px"))
        b_fetch = W.Button(description="read entry", icon="search", button_style="primary",
                           layout=_L(width="140px"))
        b_fetch.on_click(lambda _: self._elab_fetch())
        self.w_el_status = W.HTML()
        self.w_el_preview = W.HTML()
        self.w_el_files = W.SelectMultiple(options=[], rows=5, layout=_L(width="560px"))
        self.w_el_overwrite = W.Checkbox(value=False, description="overwrite fields that are already filled",
                                         indent=False, layout=_L(width="auto"))
        b_meta = W.Button(description="use metadata", icon="check", layout=_L(width="150px"))
        b_meta.on_click(lambda _: self._elab_apply())
        b_dl = W.Button(description="add selected attachments", icon="download", layout=_L(width="220px"))
        b_dl.on_click(lambda _: threading.Thread(target=self._elab_download, daemon=True).start())
        self.w_el_dl = W.HTML()
        # --- acquisition folder of a TEM session
        self.w_map = W.Text(value=os.environ.get("EMINGEST_PATH_MAP", ""),
                            placeholder="path mapping: /mnt/storage=/data/lab ; /mnt/tem=user@storage:/tem",
                            layout=_L(width="560px"))
        self.w_acq = W.HTML()
        b_acq = W.Button(description="add the files of the acquisition folder", icon="download",
                         layout=_L(width="300px"))
        b_acq.on_click(lambda _: threading.Thread(target=self._session_files, daemon=True).start())
        self.box_acq = W.VBox([W.HTML("<b>Acquisition folder of the session</b> <small>(the <code>Path</code> "
                                      "of the session; with a mapping when it is mounted elsewhere here or lies "
                                      "on another computer)</small>"),
                               W.HBox([lab("path mapping"), self.w_map]), W.HBox([lab(""), b_acq]), self.w_acq],
                              layout=_L(display="none"))
        # --- batch
        self.w_b_ids = W.Text(placeholder="session IDs: 12, 15-18", layout=_L(width="300px"))
        self.w_b_all = W.Checkbox(value=False, description="all TEM sessions of the .eln file", indent=False,
                                  layout=_L(width="auto"))
        self.w_b_folder = W.Text(value="", placeholder="EM/{convention}  (or e.g. tem/session_{id}_{title})",
                                 description="folder",
                                 style={"description_width": "50px"}, layout=_L(width="360px"))
        b_check = W.Button(description="check", icon="list-check", layout=_L(width="100px"))
        b_check.on_click(lambda _: threading.Thread(target=self._batch, kwargs=dict(dry_run=True),
                                                    daemon=True).start())
        self.w_b_run = W.Button(description="ingest into NOMAD", icon="cloud-upload", button_style="success",
                                layout=_L(width="190px"))
        self.w_b_run.on_click(lambda _: threading.Thread(target=self._batch, daemon=True).start())
        self.w_b_status = W.HTML()
        self.w_b_table = W.HTML()
        box_batch = W.VBox([
            W.HTML("<small>Each TEM session becomes its own folder in the NOMAD project of tab 4 (ELN entry with "
                   "the metadata of session, sample and microscope; all files of its acquisition folder; NXem "
                   "conversion as chosen in tab 4). Uses the source, SSH access, time zone and path mapping "
                   "above.</small>"),
            W.HBox([lab("sessions"), self.w_b_ids, self.w_b_all]), W.HBox([lab(""), self.w_b_folder]),
            W.HBox([lab(""), b_check, self.w_b_run]), self.w_b_status, self.w_b_table])
        acc_batch = W.Accordion(children=[box_batch])
        acc_batch.set_title(0, "Batch: several TEM sessions → NOMAD")
        acc_batch.selected_index = None
        self._el_src_vis()
        return W.VBox([
            W.HTML("<small>Reads experiments and resources of <b>elabFTW</b> — from a running server (API v2) or "
                   "from an <b>.eln export</b> (<code>bin/console export:eln</code>, here or on another computer) "
                   "without a running elabFTW. <b>TEM sessions</b> made with the tem-provenance templates are "
                   "followed to their sample and microscope, and the files of their acquisition folder can be "
                   "added. API key and SSH credentials stay in this session's memory.</small>"),
            W.HBox([lab("source"), self.w_el_src]), box_api, box_eln, acc_ssh,
            W.HBox([lab(""), self.w_el_links, self.w_el_tz]),
            W.HBox([lab(""), b_fetch]), self.w_el_status, self.w_el_preview,
            W.HBox([lab("metadata"), b_meta, self.w_el_overwrite]),
            W.HBox([lab("attachments"), self.w_el_files]), W.HBox([lab(""), b_dl]), self.w_el_dl,
            self.box_acq, acc_batch])

    def _el_src_vis(self):
        api = self.w_el_src.value == "api"
        self.box_api.layout.display = "flex" if api else "none"
        self.box_eln.layout.display = "none" if api else "flex"
        if not api:
            self._refresh_eln_choices()

    def _refresh_eln_choices(self):
        """.eln files of tab 1 and of the chosen NOMAD project (in any of its folders, e.g. "original ELN")."""
        with self.lock:
            opts = [(n, n) for n in self.files if n.lower().endswith(".eln")]
        have = {f.get("nomad_path") for f in self.files.values() if f["name"].lower().endswith(".eln")}
        tree = getattr(self, "tree", None)
        if tree is not None and tree.upload_id:
            opts += [(f"in NOMAD: {p}", NOMAD_ELN + p) for p, (is_file, _s) in sorted(tree.entries.items())
                     if is_file and p.lower().endswith(".eln") and p not in have]
        cur = self.w_eln_tab1.value
        self.w_eln_tab1.options = [("(.eln files of tab 1 / in NOMAD)", "")] + opts
        if cur in [v for _l, v in opts]:
            self.w_eln_tab1.value = cur

    def _ssh_kw(self):
        kw = {}
        if self.w_ssh_pw.value:
            kw["password"] = self.w_ssh_pw.value
        if self.w_ssh_key.value.strip():
            kw["key_text"] = self.w_ssh_key.value.strip() + "\n"
            kw["key_passphrase"] = self.w_ssh_pass.value or None
        if self.w_ssh_trust.value.strip():
            kw["trust_fingerprint"] = self.w_ssh_trust.value.strip()
        return kw

    def _local_roots(self):
        """Folders of the server the dashboard may read (server mode: EMINGEST_LOCAL_ROOTS); None = any."""
        if not self.server_mode:
            return None
        return [p for p in os.environ.get("EMINGEST_LOCAL_ROOTS", "").split(os.pathsep) if p]

    def _remote_error(self, e, w):
        from .remote import UnknownHostKey
        if isinstance(e, UnknownHostKey):
            self.w_ssh_trust.value = e.fingerprint
            w.value = (f"<span style='color:#b26a00'>The host key of <b>{html.escape(e.host)}</b> is not known: "
                       f"{html.escape(e.key_type)} <code>{html.escape(e.fingerprint)}</code>. Compare it with the "
                       f"key of the server (<code>ssh-keygen -lf /etc/ssh/ssh_host_*_key.pub</code> there); if it "
                       f"matches, it is now entered under <i>SSH access → host key</i>: try again.</span>")
        else:
            w.value = _ok(str(e), False)

    def _eln_open(self):
        from .eln_archive import ElnArchive, ElnArchiveClient
        from .remote import RemoteError, open_eln
        self.w_eln_info.value = "<i>opening …</i>"
        try:
            if getattr(self, "_eln_loc", None):
                self._eln_loc.close()
                self._eln_loc = None
            v = self.w_eln_tab1.value
            if v and v.startswith(NOMAD_ELN):
                path = v[len(NOMAD_ELN):]
                local = self._nomad_local(self.tree.upload_id, path)
                arch = ElnArchive(local, name=posixpath.basename(path))
            elif v:
                arch = ElnArchive(self.files[v]["path"], name=v)
            else:
                arch, self._eln_loc = open_eln(self.w_eln_loc.value, dest_dir=self.work_dir,
                                               allowed_local_roots=self._local_roots(), **self._ssh_kw())
        except (RemoteError, elab.ElabError) as e:
            self._remote_error(e, self.w_eln_info)
            return
        except Exception as e:  # noqa: BLE001
            self.w_eln_info.value = _ok(f"cannot open: {e!r}", False)
            self.log(traceback.format_exc())
            return
        self.eln_archive = arch
        self.elab_client = ElnArchiveClient(arch)
        n = {t: sum(1 for e in arch.entries.values() if e["type"] == t) for t in ("experiments", "items")}
        from . import tem_session as ts
        ns = len(ts.list_sessions(arch))
        self.w_eln_info.value = _ok(f"✔ {arch.name}: {n['experiments']} experiment(s) ({ns} TEM session(s)), "
                                    f"{n['items']} resource(s)" + (f"; {arch.software}" if arch.software else ""))
        self._eln_list()

    def _eln_list(self):
        arch = getattr(self, "eln_archive", None)
        if arch is None:
            return
        from . import tem_session as ts
        f = self.w_eln_filter.value
        if f == "sessions":
            rows = [(f"session #{s['id']} · {str(s['date'])[:16]} · {s['title']} · {s['path']}", ("experiments",
                                                                                               s["id"]))
                    for s in ts.list_sessions(arch)]
        else:
            rows = [(f"{'experiment' if e['type'] == 'experiments' else 'resource'} #{e['id']} · "
                     f"{str(e['date'])[:10]} · {e['title']}" + (f" · {e['category']}" if e["category"] else "")
                     + (f" · {e['files']} file(s)" if e["files"] else ""), (e["type"], e["id"]))
                    for e in arch.list(types=None if f == "all" else (f,))]
        self.w_eln_entries.options = rows
        if rows:
            self.w_eln_entries.value = rows[0][1]

    def _elab_source(self):
        """(client, type, id) of the entry chosen in the API or .eln part."""
        if self.w_el_src.value == "eln":
            if getattr(self, "eln_archive", None) is None:
                raise elab.ElabError("open an .eln file first")
            if not self.w_eln_entries.value:
                raise elab.ElabError("choose an entry of the .eln file")
            etype, eid = self.w_eln_entries.value
            return self.elab_client, etype, eid
        base, etype, eid = elab.parse_ref(self.w_el_url.value, self.w_el_id.value.strip() or None,
                                          self.w_el_type.value if not re.search(
                                              r"(experiments|database|resources)\.php|/api/v2/",
                                              self.w_el_url.value) else None)
        self.w_el_type.value = etype
        self.w_el_id.value = str(eid)
        self.elab_client = elab.ElabClient(base, self.w_el_key.value, verify=self.w_el_verify.value)
        return self.elab_client, etype, eid

    def _elab_fetch(self):
        self.w_el_status.value = "<i>reading …</i>"
        try:
            client, etype, eid = self._elab_source()
            r = elab.import_entry(client, etype, eid, follow_links=self.w_el_links.value,
                                  zone=self.w_el_tz.value.strip() or None)
        except (elab.ElabError, ValueError) as e:
            self.w_el_status.value = _ok(str(e), False)
            return None
        except Exception as e:  # noqa: BLE001
            self.w_el_status.value = _ok(f"failed: {e!r}", False)
            self.log(traceback.format_exc())
            return None
        self.elab_result = r
        self.w_el_status.value = _ok("✔ " + r["summary"])
        m = r["meta"]
        items = [("title", m["entry"].get("experiment_alias")), ("start", m["entry"].get("start_time")),
                 ("end", m["entry"].get("end_time")), ("sample", m["sample"].get("name")),
                 ("sample ID (eLabFTW)", m["sample"].get("identifier_sample")),
                 ("owner's sample ID", m["sample"].get("identifier_owner")),
                 ("formula", m["sample"].get("chemical_formula")), ("elements", m["sample"].get("atom_types")),
                 ("components", "; ".join(f"{c.get('name')}: {c.get('chemical_formula')}"
                                          for c in m["sample"].get("components") or [])),
                 ("microscope", m["instrument"].get("name") or m["instrument"].get("model")),
                 ("high tension (kV)", m["instrument"].get("voltage_kV")),
                 ("acquisition folder", (m.get("source") or {}).get("session_path")),
                 ("users", ", ".join(u.get("name", "") for u in m["users"])), ("tags", ", ".join(m["tags"]))]
        rows = "".join(f"<tr><td style='padding:0 10px;color:#555'>{k}</td><td>{html.escape(str(v))}</td></tr>"
                       for k, v in items if v not in (None, ""))
        body = m["entry"].get("experiment_description") or ""
        self.w_el_preview.value = (f"<table style='font-size:13px'>{rows}</table><div style='max-height:180px;"
                                   f"overflow:auto;border:1px solid #eee;padding:4px;margin-top:4px;font-size:13px'>"
                                   f"{body}</div>")
        self.w_el_files.options = [(f"{u.get('real_name')}  ({_mb(u.get('filesize'))})", i)
                                   for i, u in enumerate(r["uploads"])]
        self.w_el_files.value = tuple(range(len(r["uploads"])))
        self.box_acq.layout.display = "flex" if r.get("session") else "none"
        self.w_acq.value = ""
        return r

    def _session_files(self):
        """Files of the acquisition folder of the session read last -> tab 1 (time-window check)."""
        ingest = self.ingest
        from . import tem_session as ts
        s = (self.elab_result or {}).get("session")
        if not s:
            self.w_acq.value = _ok("read a TEM session first", False)
            return
        dest = tempfile.mkdtemp(prefix="acq_", dir=self.work_dir)
        try:
            pairs, label = ingest.collect_session_files(
                s["path"], dest, location_kw=self._ssh_kw(), rules=ts.parse_rules(self.w_map.value),
                allowed_local_roots=self._local_roots(),
                progress=lambda rel, d, t: setattr(self.w_acq, "value", f"<span style='color:#1565c0'>⬇ "
                                                   f"{html.escape(rel)}: {100 * d / max(t, 1):.0f} %</span>"))
        except Exception as e:  # noqa: BLE001
            self._remote_error(e, self.w_acq)
            return
        names = []
        for p, rel in pairs:
            names.append(self._add_file(p, "acquisition folder", name=rel.replace("/", "_") if "/" in rel else None))
        self.w_acq.value = f"<i>{len(names)} file(s) from {html.escape(label)}: inspecting …</i>"
        self.wait_inspected()
        with self.lock:
            infos = [self.files[n] for n in names if n in self.files]
        n_out = ingest.flag_window(infos, s["window"], s["zone"])
        self._render_table()
        self.w_acq.value = _ok(f"✔ {len(names)} file(s) of {label} added to tab 1" +
                               (f"; {n_out} acquired outside the session time (marked)" if n_out else ""))

    def _batch(self, dry_run=False):
        ingest = self.ingest
        from . import tem_session as ts
        if self._busy:
            return
        self._busy = True
        self.w_b_run.disabled = True
        rows = []
        try:
            if self.w_el_src.value == "eln":
                if getattr(self, "eln_archive", None) is None:
                    raise ValueError("open an .eln file first")
                source = self.elab_client
            else:
                base = elab.parse_ref(self.w_el_url.value, 1, "experiments")[0]
                source = elab.ElabClient(base, self.w_el_key.value, verify=self.w_el_verify.value)
            if self.w_b_all.value:
                if self.w_el_src.value != "eln":
                    raise ValueError("'all TEM sessions' needs an .eln file; give the IDs for a server")
                ids = [s["id"] for s in ts.list_sessions(source)]
            else:
                ids = ts.parse_ids(self.w_b_ids.value)
            if not ids:
                raise ValueError("give session IDs (e.g. 12, 15-18)")
            client, uid = None, None
            if not dry_run:
                if not self.target.other and not self.client and not self.connect():
                    raise ValueError("not connected to NOMAD (tab 1)")
                if not self.target.signed_in:
                    raise ValueError("not signed in to the NOMAD of the results (tab 4)")
                client = self.out                    # the NOMAD of the results (tab 4)
                try:
                    uid = self.target.ensure_project(f"TEM sessions {time.strftime('%Y-%m-%d')}")
                except NomadError as e:
                    raise ValueError(str(e)) from None
            for k, sid in enumerate(ids):
                def cb(stage, msg, k=k):
                    self.w_b_status.value = f"<i>{k + 1}/{len(ids)} · {html.escape(msg)}</i>"
                r = ingest.ingest_session(
                    source, sid, client=client, upload_id=uid, zone=self.w_el_tz.value.strip() or ts.DEFAULT_TZ,
                    rules=ts.parse_rules(self.w_map.value), location_kw=self._ssh_kw(),
                    folder_template=self.w_b_folder.value.strip() or ("EM/{convention}" if self.w_naming.value
                                                                      else "tem/session_{id}_{title}"),
                    schema="plugin" if self.w_schema.value else "core", conversion=self.w_conv.value,
                    max_gb=self.w_max_gb.value, work_dir=self.work_dir, callback=cb, dry_run=dry_run,
                    allowed_local_roots=self._local_roots(),
                    naming={"codes": {k: w.value for k, w in self.w_nc.items() if w.value.strip()},
                            "kb": self._kb_naming(), "readme": self.w_readme.value,
                            "generator": f"EMingest {__version__}"} if self.w_naming.value else None)
                rows.append(r)
                self.w_b_table.value = self._batch_html(rows)
            ok = sum(1 for r in rows if r["status"] in ("ok", "checked"))
            self.w_b_status.value = _ok(f"✔ {ok} of {len(rows)} session(s) " + ("checked" if dry_run else
                                                                               "ingested"), ok == len(rows))
            if not dry_run:
                self._list_uploads()
        except Exception as e:  # noqa: BLE001
            self._remote_error(e, self.w_b_status)
            self.log(traceback.format_exc())
        finally:
            self._busy = False
            self.w_b_run.disabled = False

    def _batch_html(self, rows):
        def st(r):
            return {"ok": "✔", "checked": "✔", "failed": "✖"}.get(r["status"], "–") + " " + r["status"]
        tr = "".join(
            f"<tr><td style='padding:0 8px'>#{html.escape(str(r['session']))}</td>"
            f"<td style='padding:0 8px'>{html.escape(str(r.get('title') or ''))}</td>"
            f"<td style='padding:0 8px'>{st(r)}</td><td style='padding:0 8px'>{html.escape(r.get('folder') or '')}"
            f"</td><td style='padding:0 8px'><small>{html.escape(r.get('message') or '')}"
            + (f" · missing: {html.escape(', '.join(r['missing']))}" if r.get("missing") else "")
            + "</small></td></tr>" for r in rows)
        return ("<table style='font-size:13px'><tr><th>session</th><th>title</th><th>status</th><th>folder</th>"
                f"<th></th></tr>{tr}</table>")

    def _elab_apply(self):
        if not self.elab_result:
            self.w_el_status.value = _ok("read an entry first", False)
            return
        new = self.elab_result["meta"]
        cur = self.get_meta()
        if not self.w_el_overwrite.value:      # append the elabFTW text to a description that is already there
            for sec, key, _l in self.md.HTML_FIELDS:
                a, b = cur[sec].get(key) or "", new.get(sec, {}).get(key) or ""
                if a and b and b not in a:
                    new = dict(new)
                    new[sec] = dict(new[sec])
                    new[sec][key] = a + b
                    cur[sec][key] = ""
        self.set_meta(self.md.merge(cur, new, overwrite=self.w_el_overwrite.value))
        self.log("metadata of elabFTW put into tab 2 (" + ("overwriting" if self.w_el_overwrite.value
                                                            else "only empty fields") + ")")
        self.tabs.selected_index = 1

    def _elab_download(self):
        if not self.elab_result:
            return
        r, ups = self.elab_result, self.elab_result["uploads"]
        sel = [ups[i] for i in self.w_el_files.value]
        etype, eid = r["meta"]["source"]["elabftw_type"], r["meta"]["source"]["elabftw_id"]
        tot = sum(int(u.get("filesize") or 0) for u in sel) or 1
        done = [0]
        for u in sel:
            d0 = done[0]

            def prog(name, got, total, d0=d0):
                done[0] = d0 + got
                self.w_el_dl.value = (f"<span style='color:#1565c0'>⬇ {html.escape(name)}: {_mb(got)} of "
                                      f"{_mb(total)}</span><progress value='{done[0]}' max='{tot}' "
                                      f"style='width:300px;margin-left:8px'></progress>")
            try:
                tmp = tempfile.mkdtemp(dir=self.work_dir)
                p = self.elab_client.download(etype, eid, u, tmp, progress=prog)
                dst = os.path.join(self.files_dir, self._unique(os.path.basename(p)))
                shutil.move(p, dst)
                shutil.rmtree(tmp, ignore_errors=True)
                self._add_file(dst, "elabFTW")
            except Exception as e:  # noqa: BLE001
                self.w_el_dl.value = _ok(f"download of {u.get('real_name')} failed: {e}", False)
                return
        self.w_el_dl.value = _ok(f"✔ {len(sel)} attachment(s) added to tab 1")

    # ------------------------------------------------------------------ tab 4: NOMAD
    # ------------------------------------------------------------------ tab 5: chatbot
    def _chat_tab(self):
        lab = lambda t: W.HTML(t, layout=_L(width="120px"))  # noqa: E731
        self.w_chat_log = W.HTML(layout=_L(width="100%"))
        self.w_chat_scroll = W.Box([self.w_chat_log], layout=_L(border="1px solid #e3e3e3", padding="6px"))
        self.w_chat_all = W.Checkbox(value=False, indent=False, description="show the whole conversation",
                                     layout=_L(width="auto"))
        self.w_chat_all.observe(lambda _ch: self._chat_render(), names="value")
        self.w_chat_choices = W.HBox(layout=_L(flex_flow="row wrap"))
        self.w_chat_in = W.Text(placeholder="type an answer or a question, then Enter", continuous_update=False,
                                layout=_L(width="560px"))
        self.w_chat_in.observe(self._chat_typed, names="value")
        b_send = W.Button(description="Send", icon="paper-plane", layout=_L(width="90px"))
        b_send.on_click(lambda _: self._chat_typed({"new": self.w_chat_in.value}))
        b_restart = W.Button(description="Start over", icon="refresh", layout=_L(width="120px"))
        b_restart.on_click(lambda _: self._chat_run(lambda: self.chat.start(), clear=True))
        # settings: language model and knowledge base
        llm = assistant.LLM()
        self.w_llm_url = W.Text(value=llm.url, layout=_L(width="520px"))
        self.w_llm_key = W.Password(value=llm.key, layout=_L(width="300px"))
        self.w_llm_model = W.Text(value=llm.model, layout=_L(width="200px"))
        self.w_llm_tokens = W.IntText(value=llm.max_tokens, layout=_L(width="90px"))
        self.w_llm_on = W.Checkbox(value=os.environ.get("EMINGEST_LLM", "on") != "off", indent=False,
                                   description="use the language model (otherwise answers are taken as typed)")
        b_test = W.Button(description="Test", icon="plug", layout=_L(width="90px"))
        self.w_llm_status = W.HTML()
        b_test.on_click(lambda _: threading.Thread(target=self._llm_test, daemon=True).start())
        self.w_kb_upload = W.Text(value=os.environ.get("EMINGEST_ASSISTANT_KB_UPLOAD", ""),
                                  placeholder="upload ID of the NOMAD project with the knowledge base",
                                  layout=_L(width="360px"))
        b_kb = W.Button(description="Reload knowledge", icon="book", layout=_L(width="170px"))
        b_kb.on_click(lambda _: threading.Thread(target=self._kb_reload, daemon=True).start())
        self.w_kb_status = W.HTML()
        settings = W.VBox([
            W.HBox([lab("LLM endpoint"), self.w_llm_url]),
            W.HBox([lab("API key"), self.w_llm_key, W.HTML("&nbsp;model&nbsp;"), self.w_llm_model]),
            W.HBox([lab("max. tokens"), self.w_llm_tokens, self.w_llm_on, b_test, self.w_llm_status]),
            W.HBox([lab("knowledge base"), self.w_kb_upload, b_kb]),
            W.HTML(f"<small>The knowledge base (microscopes, typical specimens, wording of questions, notes in "
                   f"Markdown) is read from the built-in defaults, the server folder "
                   f"<code>{html.escape(assistant.server_kb_dir())}</code> and the folder "
                   f"<code>{assistant.KB_FOLDER}/</code> of the NOMAD project given here (*.yaml, *.md). Extend it "
                   f"there; <i>Reload knowledge</i> takes the changes without a restart.</small>"),
            self.w_kb_status])
        acc = W.Accordion(children=[settings])
        acc.set_title(0, "Settings: language model and knowledge base")
        acc.selected_index = None
        self.chat = self.ASSISTANT(self._chat_context(), llm=None, kb=assistant.KnowledgeBase.load(log=self.log),
                                        log=self.log)
        self._chat_msgs = []
        self._chat_started = False
        intro = W.HTML("<small>The assistant asks for what NOMAD needs to know about your data and fills in "
                       "tabs 1–4 for you; you can check and change everything there.</small>")
        return W.VBox([intro, self.w_chat_scroll, self.w_chat_choices,
                       W.HBox([self.w_chat_in, b_send, b_restart, self.w_chat_all]), self.w_steps, acc])

    def _llm(self):
        if not self.w_llm_on.value:
            return None
        return assistant.LLM(url=self.w_llm_url.value.strip(), key=self.w_llm_key.value,
                             model=self.w_llm_model.value.strip(), max_tokens=self.w_llm_tokens.value or 400)

    def _llm_test(self):
        llm = assistant.LLM(url=self.w_llm_url.value.strip(), key=self.w_llm_key.value,
                            model=self.w_llm_model.value.strip(), max_tokens=20, timeout=20)
        self.w_llm_status.value = "<i>…</i>"
        try:
            a = llm.chat("Answer with the single word OK.", "Are you there?")
            self.w_llm_status.value = _ok(f"✔ answers ({a[:30]})")
        except assistant.LLMError as e:
            self.w_llm_status.value = _ok(str(e), False)

    def _kb_reload(self):
        kb = assistant.KnowledgeBase.load(client=self.client, upload_id=self.w_kb_upload.value.strip() or None,
                                          log=self.log)
        self.chat.kb = kb
        self.w_kb_status.value = (f"<small>{len(kb.data['instruments'])} microscope(s), "
                                  f"{len(kb.data['sample_types'])} specimen type(s), {len(kb.chunks)} note(s) from "
                                  f"{len(kb.sources)} file(s)</small>")

    def chat_open(self):
        """Start the dialog (when the tab is opened for the first time)."""
        if not self._chat_started:
            self._chat_started = True
            if self.client and self.w_kb_upload.value.strip():
                self._kb_reload()
            self._chat_run(lambda: self.chat.start(), clear=True)

    def _chat_typed(self, ch):
        text = str(ch.get("new") or "").strip()
        if not text or getattr(self, "_chat_clearing", False):
            return
        self._chat_clearing = True
        self.w_chat_in.value = ""
        self._chat_clearing = False
        self._chat_run(lambda: self.chat.say(text))

    def _chat_run(self, fn, clear=False):
        def run():
            self.chat.llm = self._llm()
            if clear:
                self._chat_msgs = []
            self._chat_render(thinking=True)
            try:
                self._chat_msgs = list(self.chat.history) if clear else self._chat_msgs
                fn()
            except Exception as e:  # noqa: BLE001
                self.chat._bot(f"Something went wrong: {html.escape(str(e))}")
                self.log(traceback.format_exc())
            self._chat_msgs = list(self.chat.history)
            self._chat_render()
        threading.Thread(target=run, daemon=True).start()

    def _chat_render(self, thinking=False):
        parts = []
        msgs = self._chat_msgs
        n_last = 8
        if len(msgs) > n_last and not self.w_chat_all.value:          # the latest messages (no scrolling needed)
            parts.append(f"<div style='color:#999;font-size:12px'>… {len(msgs) - n_last} earlier message(s)</div>")
            msgs = msgs[-n_last:]
        for m in msgs:
            if m["role"] == "user":
                parts.append(f"<div style='text-align:right;margin:4px 0'><span style='display:inline-block;"
                             f"background:#e3f0fb;border-radius:12px;padding:5px 10px;max-width:75%'>{m['html']}"
                             f"</span></div>")
            else:
                parts.append(f"<div style='margin:4px 0'><span style='display:inline-block;background:#f4f4f4;"
                             f"border-radius:12px;padding:5px 10px;max-width:85%'>🤖 {m['html']}</span></div>")
        if thinking:
            parts.append("<div style='color:#999;margin:4px 0'>🤖 …</div>")
        self.w_chat_log.value = "".join(parts)
        last = self._chat_msgs[-1] if self._chat_msgs and not thinking else None
        btns = []
        for label, value in (last or {}).get("choices") or []:
            b = W.Button(description=str(label)[:40], tooltip=str(label), layout=_L(width="auto", margin="2px"))
            b.on_click(lambda _b, v=value, lb=label: self._chat_run(lambda: self.chat.choose(v, lb)))
            btns.append(b)
        self.w_chat_choices.children = btns

    def _known_instruments(self):
        """Microscopes of earlier data sets: the user's and shared metadata templates, and the instrument entries
        in NOMAD (base section Instrument)."""
        out = []
        u = self._tpl_user()
        try:
            for t in mtpl.listing(u[0]) if u else []:
                ins = (mtpl.load(t["path"])[0] or {}).get("instrument") or {}
                if ins.get("model") or ins.get("name"):
                    out.append(dict(ins))
        except Exception as e:  # noqa: BLE001
            self.log(f"templates: {e}")
        if self.client:
            try:
                body = {"owner": "visible", "query": {"results.eln.sections:any": ["TEMInstrument", "ELNInstrument"]},
                        "pagination": {"page_size": 20}, "required": {"data": "*"}}
                r = self.client._req("POST", "/entries/archive/query", data=json.dumps(body).encode(),
                                     ctype="application/json")
                for d in r.get("data") or []:
                    a = ((d.get("archive") or {}).get("data") or {})
                    ins = {k: a.get(k) for k in ("name", "vendor", "model", "type", "emitter_type", "capabilities",
                                                 "detectors", "serial_number", "location") if a.get(k)}
                    if a.get("lab_id"):
                        ins["identifier"] = a["lab_id"]
                    if a.get("acceleration_voltage"):
                        ins["voltage_kV"] = float(a["acceleration_voltage"]) / 1e3
                    if ins:
                        out.append(ins)
            except Exception as e:  # noqa: BLE001
                self.log(f"instrument entries in NOMAD: {e}")
        return out

    def _nomad_tab(self, nomad_url, token):
        self.w_banner = W.HTML()
        self.w_conn_status = self.source.w_conn
        t = self.target
        self.w_folder, self.w_name = t.w_folder, t.w_base
        self.w_folder.observe(lambda ch: self._folder_tab4(ch["new"]), names="value")
        self.w_orig = W.Checkbox(value=True, indent=False, description="also upload the original data, into the "
                                                                       "subfolder", layout=_L(width="auto"),
                                 style={"description_width": "initial"})
        self.w_orig_name = W.Text(value=ORIGINALS, placeholder=ORIGINALS, layout=_L(width="180px"))
        self.w_orig_note = W.HTML()
        # file naming convention (emingest.naming) and README files: the widgets of the results block
        self.w_naming, self.w_readme = t.w_naming, t.w_readme
        self.w_nc = {k: w for k, w in t.w_nc.items() if k != "meas"}       # MEAS: from each file
        b_names = W.Button(description="Preview names", icon="eye", layout=_L(width="150px"))
        b_names.on_click(lambda _: threading.Thread(target=self.preview_names, daemon=True).start())
        self.w_names = t.w_names                     # the preview of all names of the data set
        self.w_coauthors = W.Checkbox(value=True, indent=False, style={"description_width": "initial"},
                                      layout=_L(width="auto"),
                                      description="also make the authors with a NOMAD account co-authors of "
                                                  "the project, so that they can add and edit metadata")
        self.w_schema = W.Checkbox(value=self.in_nomad, indent=False, style={"description_width": "initial"},
                                   description="ELN with the emingest schema (needs the plugin on that NOMAD; "
                                               "otherwise NOMAD's basic ELNMeasurement)", layout=_L(width="auto"))
        opts = [("with the NOMAD action, on a worker (large data)", "action"),
                ("here, before uploading", "local"), ("no conversion", "none")]
        self.w_conv = W.RadioButtons(options=opts, value="action" if self.in_nomad else "local",
                                     layout=_L(width="420px"))
        self.w_conv.observe(lambda _ch: self._orig_state(), names="value")
        self.w_max_gb = W.FloatText(value=20.0, layout=_L(width="90px"))
        self.w_force = W.Checkbox(value=False, indent=False, description="upload although required metadata are "
                                                                         "missing", layout=_L(width="auto"))
        self.w_push = W.Button(description="Upload to NOMAD", icon="cloud-upload", button_style="success",
                               layout=_L(width="200px"))
        self.w_push.on_click(lambda _: threading.Thread(target=self.push, daemon=True).start())
        self._stop_req = threading.Event()
        self._retry = None                               # what a retry of the conversion needs (see _push)
        self.w_stop = W.Button(description="Stop conversion", icon="stop", button_style="danger", disabled=True,
                               layout=_L(width="170px"),
                               tooltip="stop the NXem conversion (here or on the NOMAD worker); retry it afterwards")
        self.w_stop.on_click(lambda _: self.stop_conversion())
        self.w_action_limit = W.IntText(value=ACTION_LIMIT_MIN, layout=_L(width="70px"))
        self.w_retry_local = W.Button(description="Convert here instead", icon="refresh", layout=_L(width="200px"),
                                      tooltip="convert the files of this data set here (in the dashboard) and add "
                                              "the NXem files to the NOMAD project")
        self.w_retry_local.on_click(lambda _: threading.Thread(target=self.retry, args=("local",),
                                                               daemon=True).start())
        self.w_retry_action = W.Button(description="Retry on a NOMAD worker", icon="repeat", layout=_L(width="210px"))
        self.w_retry_action.on_click(lambda _: threading.Thread(target=self.retry, args=("action",),
                                                                daemon=True).start())
        self.w_retry_box = W.HBox([W.HTML("<b>conversion not finished:</b>", layout=_L(width="190px")),
                                   self.w_retry_local, self.w_retry_action], layout=_L(display="none"))
        self.w_push_status = W.HTML()
        self.w_transfer_note = W.HTML()
        self.w_proj_transfer = W.Button(description="Transfer the project", icon="exchange", layout=_L(width="200px"),
                                        tooltip="copy the whole project of tab 1 into the NOMAD and project chosen "
                                                "above (another NOMAD Oasis)")
        self.w_proj_transfer.on_click(lambda _: threading.Thread(target=self.transfer_project, daemon=True).start())
        self.w_steps = W.HTML()
        self.steps = StepProgress(self.w_steps)
        self.w_result = W.HTML()
        lab = lambda t: W.HTML(t, layout=_L(width="150px"))  # noqa: E731
        t.w_extra.children = [W.HBox([lab(""), b_names]),
                              W.HBox([lab("<b>original data</b>"), self.w_orig, self.w_orig_name, self.w_orig_note]),
                              W.HBox([lab("<b>ELN</b>"), self.w_schema]),
                              W.HBox([lab("<b>co-authors</b>"), self.w_coauthors])]
        ui = W.VBox([self.w_transfer_note, t.box,
                     W.HBox([lab("<b>NXem conversion</b>"), self.w_conv,
                             W.VBox([W.HTML("<small>files up to (GB)</small>"), self.w_max_gb])]),
                     W.HBox([lab(""), W.HTML("<small>if the NOMAD worker needs longer than</small>"),
                             self.w_action_limit,
                             W.HTML("<small>min: stop it and convert here (0: wait)</small>")]),
                     W.HBox([lab(""), self.w_force]), W.HBox([lab(""), self.w_push, self.w_stop]),
                     W.HBox([lab("<b>whole project</b>"), self.w_proj_transfer,
                             W.HTML("<small style='color:#777'>all files and folders of the project of tab 1, as they "
                                    "are (no conversion, metadata unchanged), into the NOMAD and project above"
                                    "</small>")]),
                     self.w_steps,
                     self.w_push_status, self.w_result, self.w_retry_box])
        self._orig_state()
        if not self.server_mode:
            b_local = W.Button(description="write here only", icon="folder", layout=_L(width="160px"),
                               tooltip="ELN, eln_data.yaml and (if chosen) NXem files into the session folder")
            b_local.on_click(lambda _: threading.Thread(target=self.prepare, kwargs=dict(report=True),
                                                        daemon=True).start())
            ui.children = ui.children[:-3] + (W.HBox([lab(""), self.w_push, b_local]),) + ui.children[-2:]
        return ui

    def transfer_project(self):
        """The whole project of tab 1 into the NOMAD and project of tab 4 (another Oasis): every file with its
        folder, as it is.  Returns a status text."""
        from . import transfer
        if self._busy:
            return "A transfer or upload is already running."
        self._busy = True
        self.w_push.disabled = self.w_proj_transfer.disabled = True
        sp = self.steps
        try:
            src, suid, t = self.source.client, self.source.upload_id, self.target
            if not src or not suid:
                raise ValueError("choose the project to transfer in tab 1")
            if not t.other or not t.dest.signed_in:
                raise ValueError("choose 'another NOMAD or another project' in tab 4 and connect to the other Oasis "
                                 "with an API token of that Oasis")
            if t.dest.client.url == src.url and t.upload_id == suid:
                raise ValueError("source and destination are the same project")
            name = (t.dest.w_proj_name.value.strip() if t.new_project else "") or self.source.project_name or suid
            sp.start([("list", "List the files of the project", 0.2), ("copy", "Copy the files", 5)])
            sp.begin("list")
            n, size = transfer.project_summary(src, suid)
            sp.done("list", f"{n} file(s), {_mb(size)}")
            sp.begin("copy")

            def prog(done, total, text):
                sp.update("copy", done / max(total, 1), f"{text} ({_mb(done)} of {_mb(total)})")
            r = transfer.transfer_project(src, suid, t.dest.client, None if t.new_project else t.upload_id, name,
                                          work_dir=self.work_dir, progress=prog, stop=self._stop_req.is_set,
                                          log=self.log)
            sp.done("copy", f"{r['files']} file(s)")
            url = t.dest.client.gui_url(r["upload_id"])
            msg = (f"✔ project transferred: {r['files']} file(s), {_mb(r['bytes'])} → "
                   f"<a href='{html.escape(url)}' target='_blank'>{html.escape(name)}</a>")
            self.w_push_status.value = _ok(msg)
            return msg
        except (ValueError, NomadError) as e:
            if sp.steps:
                sp.fail(detail=str(e)[:200])
            self.w_push_status.value = _ok(str(e), False)
            return str(e)
        finally:
            self._busy = False
            self.w_push.disabled = self.w_proj_transfer.disabled = False

    def _orig_state(self):
        """The originals must be uploaded for the conversion on NOMAD and without conversion."""
        transfer = self.w_conv.value == "none" and self.is_transfer
        self.w_push.description = "Transfer to NOMAD" if transfer else "Upload to NOMAD"
        if transfer:
            self.w_orig.value, self.w_orig.disabled = True, True
            self.w_orig_note.value = ("<small style='color:#777'>transfer: the NXem files go into the data-set "
                                      "folder itself</small>")
            return
        local = self.w_conv.value == "local"
        if not local:
            self.w_orig.value = True
        self.w_orig.disabled = not local
        self.w_orig_note.value = "" if local else ("<small style='color:#777'>needed by the NOMAD action</small>"
                                                   if self.w_conv.value == "action" else
                                                   "<small style='color:#777'>no conversion: they are the data"
                                                   "</small>")

    def _folder_tab4(self, value):
        """The folder of the data set typed in tab 4 is the folder of the panel in tab 1 (and the other way)."""
        f = value.strip().strip("/")
        if f != self.source.folder:
            try:
                self.source.set_folder(f)
            except ValueError as e:
                self.log(str(e))

    def connect(self, url=None, token=None, public_url=None):
        """Connect the data source panel (tab 1) to NOMAD: the chosen one, or ``url`` (``public_url``: API URL for
        links shown to users, if ``url`` is an address inside the server).  True if connected."""
        ok = self.source.connect(url=url, token=token, public_url=public_url)
        if not ok:
            self.w_banner.value = self.source.w_conn.value
        return ok

    def _connected(self):
        """Called by the panel once connected: the user of tab 2, templates."""
        me = self.source.me or {}
        self._me = dict(me)
        self.w_banner.value = ""                     # no line above the title once signed in
        if hasattr(self, "w_tpl_sel"):
            self._refresh_templates()

    def _list_uploads(self):
        self.source.refresh()

    # ------------------------------------------------------------------ preparing and pushing
    def naming_codes(self):
        """Codes of the file naming convention: the fields of tab 4, else suggestions from the metadata."""
        naming = self.naming
        meta = self.get_meta()
        c = naming.default_codes(meta, self._kb_naming())
        c.update({k: naming.clean(w.value) for k, w in self.w_nc.items() if naming.clean(w.value)})
        return c

    def _kb_naming(self):
        chat = getattr(self, "chat", None)
        return (chat.kb.data.get("naming") if chat else None) or {}

    def naming_plan(self, meta=None):
        """[(rows of emingest.naming.plan), folder name] for the files of tab 1 (empty if the convention is off)."""
        ingest, naming = self.ingest, self.naming
        meta = meta or self.get_meta()
        if not self.w_naming.value:
            return [], ""
        self.wait_inspected()
        with self.lock:
            infos = [dict(f, kind=self.kind(f)) for f in self.files.values()
                     if not f.get("nomad_path") and not f["name"].lower().endswith(".eln")
                     and not f["name"].lower().endswith(ingest.META_SUFFIXES)]
        codes = self.naming_codes()
        rows = naming.plan(infos, meta, codes, self._kb_naming())
        return rows, naming.folder_name(meta, codes, self._kb_naming(), rows)

    def preview_names(self):
        naming = self.naming
        try:
            rows, fold = self.naming_plan()
        except Exception as e:  # noqa: BLE001
            self.w_names.value = _ok(f"no preview: {e}", False)
            return
        if not self.w_naming.value:
            self.w_names.value = "<small>files keep their names</small>"
            return
        for k, v in self.naming_codes().items():            # show the suggestions as placeholders
            if k in self.w_nc:
                self.w_nc[k].placeholder = v or k.upper()
        meta = self.get_meta()
        name, folder = self._names(meta)
        probs = naming.problems(rows)
        tr = "".join(f"<tr><td>{html.escape(r['original'])}</td><td>→</td><td><code>{html.escape(r['name'])}</code>"
                     f"{' <span style=color:#ef6c00>(' + str(len(r['name'])) + ' chars)</span>' if len(r['name']) > naming.MAX_LEN else ''}"
                     f"</td></tr>" for r in rows[:40])
        more = f"<tr><td colspan=3>… {len(rows) - 40} more</td></tr>" if len(rows) > 40 else ""
        self.w_names.value = (f"<small>folder <code>{html.escape(folder)}</code> · pattern "
                              f"<code>{naming.PATTERN}</code></small><table style='font-size:12px'>{tr}{more}</table>"
                              + (f"<small style='color:#ef6c00'>{html.escape('; '.join(probs[:5]))}</small>"
                                 if probs else ""))

    def _names(self, meta):
        alias = meta["entry"].get("experiment_alias") or meta["sample"].get("name") or time.strftime("%Y%m%d_%H%M")
        conv = ""
        if self.w_naming.value:
            naming = self.naming
            conv = self.naming_plan(meta)[1]
        name = safe_name(self.w_name.value or conv or alias)
        folder = self.formats.safe_folder(self.w_folder.value.strip().strip("/")) or (
            f"{naming.TOP_FOLDER}/{conv}" if conv else f"tem/{safe_name(alias)}")
        if ".." in folder.split("/"):
            raise ValueError("invalid folder")
        return name, folder

    def prepare(self, report=False, conversion=None, steps=None, in_nomad=None):
        """ELN + eln_data.yaml (+ NXem files and conversion record if converted here) into a new output folder.
        Returns dict(name, folder, items=[(local, path in folder)], results, meta, out)."""
        meta = self.get_meta()
        name, folder = self._names(meta)
        meta.setdefault("source", {}).update(self._entity_refs(meta))
        self.wait_inspected()
        with self.lock:
            fl = list(self.files.values())
        if not fl and not self.ALLOW_NO_FILES:
            raise ValueError("no files: add files in tab 1")
        out = tempfile.mkdtemp(prefix="out_", dir=self.work_dir) if self.server_mode or not report else \
            os.path.join(self.out_root, f"{name}_{time.strftime('%Y%m%d_%H%M%S')}")
        ingest = self.ingest

        def cb(i, n, nm):
            if steps is not None and steps.has("convert"):
                if steps.has("prepare") and steps._get("prepare")["state"] == "running":
                    steps.done("prepare", "ELN entry and eln_data.yaml written")
                steps.update("convert", (i if nm else n) / max(n, 1),
                             f"file {i + 1} of {n}: {nm}" if nm else f"{n} of {n}")
                return
            self.w_push_status.value = (f"<span style='color:#1565c0'>NXem conversion {i + 1 if nm else n} of "
                                        f"{n}: {html.escape(nm)}</span>" if nm else
                                        "<span style='color:#1565c0'>NXem conversion done</span>")
        files = [dict(f, kind=self.kind(f)) for f in fl if not f["name"].lower().endswith(".eln")]
        if getattr(self, "_copy_nomad", False) and not in_nomad:     # results go elsewhere: upload those files too
            files = [{k: v for k, v in f.items() if k not in ("nomad_path", "nomad_upload")} for f in files]
        orig = self.w_orig_name.value.strip().strip("/") or ORIGINALS if self.w_orig.value else ""
        if (conversion or self.w_conv.value) == "none" and self.is_transfer:
            orig = ""                    # a transfer of NXem files: no folder of original data
        if in_nomad:                                     # retry: the data files are already in the project
            files = [dict(f, nomad_path=in_nomad[f["name"]]) if f["name"] in in_nomad else f for f in files]
        rename, readmes = {}, {}
        if self.w_naming.value and not in_nomad:
            naming = self.naming
            rows, _fold = self.naming_plan(meta)
            rename = {r["path"]: r["name"] for r in rows}
            if self.w_readme.value:
                readmes = self._readmes(meta, rows, folder, orig)
        ds = ingest.build_dataset(files, meta, name, folder, out, schema="plugin" if self.w_schema.value else "core",
                                  conversion=conversion or self.w_conv.value, max_gb=self.w_max_gb.value,
                                  callback=cb, originals=orig, stop=self._stop_req.is_set, rename=rename,
                                  readmes=readmes)
        if ds["workflow"]:
            self.w_result.value = self._results_html(ds["results"]) + self.elnm.preview_svg(ds["workflow"])
        if report:
            self.w_push_status.value = _ok(f"✔ written into {out}")
        return ds

    def _readmes(self, meta, rows, folder, orig):
        """README.md of the data-set folder and of its folder of original data -- only where NOMAD has none yet
        (an existing README is never overwritten)."""
        naming = self.naming
        uid = self.target.upload_id if self.out else None
        out = {}
        gen = f"EMingest {__version__}"
        cand = {"README.md": naming.readme(meta, rows, folder, self.naming_codes(), self._kb_naming(),
                                           originals=orig, generator=gen,
                                           nxs=(self.w_conv.value != "none" or self.is_transfer))}
        if orig:
            cand[f"{orig}/README.md"] = naming.readme(meta, rows, f"{folder}/{orig}", self.naming_codes(),
                                                      self._kb_naming(), generator=gen, kind="originals")
        for rel, text in cand.items():
            if uid and self.out.raw_exists(uid, f"{folder}/{rel}"):
                self.log(f"{folder}/{rel} exists already: kept as it is")
                continue
            out[rel] = text
        return out

    def _entity_refs(self, meta):
        """Existing sample / instrument entries in NOMAD with the same ID (base-section ``lab_id``): the data set
        refers to them instead of writing new ones (one entry per specimen and per microscope)."""
        out = {}
        if not self.out:
            return out
        sid = str((meta.get("sample") or {}).get("identifier_sample") or "").strip()
        iid = self.elnm.instrument_lab_id(meta.get("instrument") or {})
        try:
            if sid:
                r = self.out.find_entity(sid, ["TEMSample", "ELNSample", "CompositeSystem"])
                if r:
                    out["sample_ref"] = r
            if iid:
                r = self.out.find_entity(iid, ["TEMInstrument", "ELNInstrument", "Instrument"])
                if r:
                    out["instrument_ref"] = r
        except Exception as e:  # noqa: BLE001
            self.log(f"looking up existing sample / instrument entries: {e}")
        for k, lbl in (("sample_ref", "sample"), ("instrument_ref", "microscope")):
            if k in out:
                self.log(f"the {lbl} is already in NOMAD: the data set refers to that entry")
        return out

    def _results_html(self, rec):
        rows = "".join(f"<tr><td style='padding:0 8px'>{html.escape(os.path.basename(r['inputs'][0]))}</td>"
                       f"<td style='padding:0 8px'>{'✔' if r['status'] == 'ok' else '✖' if r['status'] == 'failed' else '–'}"
                       f" {html.escape(r['status'])}</td><td style='padding:0 8px'><small>"
                       f"{html.escape(str(r.get('message') or ''))}</small></td></tr>" for r in rec)
        return f"<table style='font-size:13px'>{rows}</table>" if rows else ""

    def push(self):
        if self._busy:
            return
        self._busy = True
        self.w_push.disabled = True
        self.w_result.value = ""
        self.w_retry_box.layout.display = "none"
        self._stop_req.clear()
        self.steps.clear()
        try:
            self._push()
        except (ValueError, NomadError) as e:
            self.steps.fail(detail=str(e)[:200])
            self.w_push_status.value = _ok(str(e), False)
        except Exception as e:  # noqa: BLE001
            self.steps.fail(detail=repr(e)[:200])
            self.w_push_status.value = _ok(f"failed: {e!r}", False)
            self.log(traceback.format_exc())
        finally:
            self._busy = False
            self.w_push.disabled = False
            self.w_stop.disabled = True

    def _push(self):
        t = self.target
        if not t.other and not self.client and not self.connect():
            raise ValueError("not connected to NOMAD")
        if not t.signed_in:
            raise ValueError("not signed in to the NOMAD of the results: " + ("connect to it in tab 4" if t.other else
                                                                               "NOMAD login or API token in tab 1"))
        req, _rec = self.md.check(self.get_meta())
        if self.w_conv.value == "none" and self.is_transfer:      # conflicting fields of a transfer stay empty
            req = [r for r in req if r not in self.conflict_labels()]
        if req and not self.w_force.value:
            raise ValueError("required metadata missing (tab 2): " + ", ".join(req) +
                             " — fill them in or tick 'upload although required metadata are missing'")
        pan = t.panel
        uid = NEW if t.new_project else t.upload_id
        if not uid:
            raise ValueError("choose the NOMAD project of the results (tab 4)" if t.other else
                             "choose the NOMAD project (tab 1)")
        if uid == NEW and pan.limit is not None and pan.n_open >= pan.limit:
            raise ValueError("the maximum number of open NOMAD projects is reached: choose an existing project")
        conv = self.w_conv.value
        with self.lock:
            if self.ALLOW_NO_FILES and not self.files:     # only an ELN entry: nothing to convert
                conv = "none"
        if conv == "action" and t.other and pan.w_inst.value != "__this__":
            raise ValueError("the conversion on a NOMAD worker runs only in the NOMAD of this dashboard: choose "
                             "'here, before uploading' for another NOMAD")
        with self.lock:
            other = [f["name"] for f in self.files.values() if f.get("nomad_upload") and f["nomad_upload"] != uid]
        if other and not t.differs:
            raise ValueError(f"{len(other)} file(s) are in another NOMAD project ({', '.join(other[:3])}): choose "
                             f"that project or remove them in tab 1")
        self._copy_nomad = t.differs or bool(other)   # files of tab 1's project are uploaded again (copied)
        sp = self.steps
        with self.lock:
            n_files = len(self.files)
        plan = [("check", "Check metadata, link users", 0.3), ("prepare", "Write the ELN entry", 0.3)]
        if conv == "local":
            plan.append(("convert", "Convert to NXem here", 4))
        if uid == NEW:
            plan.append(("project", "Create the NOMAD project", 0.2))
        plan += [("pack", "Pack the files", 1), ("wait", "Wait until NOMAD is ready", 0.2),
                 ("transfer", "Transfer to NOMAD", 5), ("process", "NOMAD processes the files", 2)]
        if self.w_coauthors.value:
            plan.append(("coauthors", "Add the co-authors", 0.2))
        if conv == "action":
            plan.append(("action", "Convert to NXem on a NOMAD worker", 4))
        sp.start(plan)
        sp.begin("check", f"{n_files} file(s)")
        n_link = self.link_users()
        if n_link:
            self.log(f"{n_link} user(s) linked to their NOMAD account")
        sp.done("check", f"{n_files} file(s)" + (f", {n_link} user(s) linked to NOMAD accounts" if n_link else ""))
        self.w_push_status.value = ""
        sp.begin("prepare")
        if sp.has("convert"):
            sp.update("prepare", None, "ELN entry and eln_data.yaml")
        self.w_stop.disabled = conv != "local"
        try:
            p = self.prepare(conversion=conv, steps=sp)
        except ingest_stopped() as e:
            sp.fail("convert" if sp.has("convert") else None, str(e))
            raise
        self.w_stop.disabled = True
        if sp._get("prepare")["state"] == "running":
            sp.done("prepare", "ELN entry and eln_data.yaml written")
        if sp.has("convert"):
            res = p.get("results") or []
            ok = sum(1 for r in res if r.get("status") == "ok")
            bad = sum(1 for r in res if r.get("status") == "failed")
            (sp.warn if bad else sp.done)("convert", f"{ok} NXem file(s)" + (f", {bad} failed" if bad else ""))
        if uid == NEW:
            sp.begin("project")
            try:
                uid = t.ensure_project(p["meta"]["entry"].get("experiment_alias") or p["name"])
            except NomadError as e:
                raise ValueError(str(e)) from None
            sp.done("project", uid)
        t0 = [None]

        def pack(done, total, k, n, name):
            if sp._get("pack")["state"] == "pending":
                sp.begin("pack")
            sp.update("pack", done / max(total, 1), f"file {k} of {n}: {name} ({_mb(done)} of {_mb(total)})")

        def status(text):
            if sp._get("pack")["state"] == "running":
                sp.done("pack", None)
            sp.update("wait", None, text)

        def prog(sent, size):
            if t0[0] is None:
                t0[0] = time.time()
                for k in ("pack", "wait"):
                    st = sp._get(k)["state"]
                    if st == "running":
                        sp.done(k, None if k == "pack" else "NOMAD is ready")
                    elif st == "pending":
                        sp.skip(k, "NOMAD was ready" if k == "wait" else None)
                sp.begin("transfer")
            dt_ = max(time.time() - t0[0], 1e-3)
            rate = sent / dt_
            eta = (size - sent) / rate if rate > 0 and sent < size else 0
            sp.update("transfer", sent / max(size, 1),
                      f"{_mb(sent)} of {_mb(size)}, {rate / 1e6:.1f} MB/s" +
                      (f", about {eta:.0f} s left" if eta >= 1 else ""))
        sp.begin("pack")
        r = self.out.upload(p["items"], upload_id=uid, folder=p["folder"], progress=prog, tmp_dir=self.work_dir,
                               status=status, pack=pack)
        uid = r["upload_id"]
        shutil.rmtree(p["out"], ignore_errors=True)
        tr = sp._get("transfer")
        sp.done("transfer", f"{r['files']} file(s), " + (tr["detail"].split(",")[0].split(" of ")[-1]
                                                         if tr["detail"] else ""))
        sp.begin("process", "waiting for NOMAD")

        def proc(s):
            n, k = s.get("entries"), s.get("processed_entries")
            msg = s.get("last_status_message") or s.get("current_process") or "processing"
            frac = (k / n) if isinstance(n, int) and n and isinstance(k, int) else None
            sp.update("process", frac, f"{msg}" + (f" — {k} of {n} entries" if frac is not None else ""))
        st = self.out.wait_processed(uid, timeout=1800, callback=proc)
        n = st.get("entries")
        if st.get("process_running"):
            sp.warn("process", "still processing after 30 min — see the project in NOMAD")
        elif st.get("errors") or str(st.get("process_status")).upper() == "FAILURE":
            sp.warn("process", f"{st.get('process_status')}: " + "; ".join(map(str, st.get("errors") or []))[:150])
        else:
            sp.done("process", f"{st.get('process_status') or 'done'}" +
                    (f", {n} entries in the project" if isinstance(n, int) else ""))
        link = (f"<a href='{html.escape(r['gui_url'])}' target='_blank'>open the upload in NOMAD</a>"
                if r.get("gui_url") else "")
        msg = (f"✔ {r['files']} file(s) in folder <b>{html.escape(p['folder'])}</b> of upload "
               f"<code>{html.escape(uid)}</code> ({html.escape(str(st.get('process_status')))}) {link}")
        if st.get("errors"):
            msg += f"<br><span style='color:#b26a00'>NOMAD: {html.escape('; '.join(map(str, st['errors'][:3])))}</span>"
        if self.w_coauthors.value:
            sp.begin("coauthors")
            note = self._add_coauthors(uid, p["meta"])
            msg += note
            if "could not" in note:
                sp.warn("coauthors", "not possible (see below)")
            elif note:
                sp.done("coauthors", note.split(": ", 1)[-1].replace("</small>", ""))
            else:
                sp.skip("coauthors", "no new users with a NOMAD account")
        self.w_push_status.value = msg
        t.remember(folder=p["folder"], base=p["name"])   # folder, base name, codes, authors: next time
        self._list_uploads()
        if conv == "action":
            ingest = self.ingest
            data = ingest.action_input(p, uid, self.w_max_gb.value)
            self._retry = {"upload_id": uid, "data": data, "folder": p["folder"],
                           "in_nomad": dict(p.get("data_map") or {})}
            self._run_action(data)

    def _run_action(self, data):
        """Start the conversion action, follow it; on failure, stop or time limit offer (or start) a retry."""
        sp = self.steps
        sp.begin("action", "starting")
        try:
            iid = self.out.start_action(self.ACTION_ID, data)
        except NomadError as e:
            sp.fail("action", f"not started: {e}"[:200])
            self.w_result.value = _ok(f"the conversion action could not be started ({e}); the files are in "
                                      f"NOMAD — convert them here with the button below", False)
            self.w_retry_box.layout.display = ""
            return
        self.last_instance = iid
        self.w_result.value = f"<i>NXem conversion action started ({html.escape(str(iid))}) …</i>"
        self.w_stop.disabled = False
        limit = max(int(self.w_action_limit.value or 0), 0) * 60
        s = self._poll_action(iid, limit=limit or None)
        self.w_stop.disabled = True
        if s == "COMPLETED":
            sp.done("action", self._action_msg or "completed")
            return
        if s == "LIMIT":
            sp.warn("action", f"stopped after {limit // 60} min on the NOMAD worker — converting here instead")
            self._convert_here()
            return
        if s == "STOPPED":
            sp.warn("action", "stopped by you")
            self.w_result.value = _ok("conversion stopped: the files are in NOMAD — retry below", False)
        elif s:
            sp.fail("action", f"{s.lower()}: {self._action_msg}"[:200])
        else:
            sp.warn("action", "still running — the result appears in the project")
        self.w_retry_box.layout.display = ""

    def stop_conversion(self):
        """'Stop conversion': ends the running conversion here (its child process is killed) or on the NOMAD
        worker (_poll_action then stops the action)."""
        self._stop_req.set()
        self.w_stop.disabled = True

    def retry(self, where):
        """Retry the conversion of the last data set: 'action' (again on a NOMAD worker) or 'local' (here, the
        NXem files are then added to the project)."""
        if self._busy or not self._retry:
            return
        self._busy = True
        self.w_push.disabled = True
        self.w_retry_box.layout.display = "none"
        self._stop_req.clear()
        try:
            if where == "action":
                self.steps.start([("action", "Convert to NXem on a NOMAD worker", 4)])
                self._run_action(self._retry["data"])
            else:
                self.steps.start([])
                self._convert_here()
        except (ValueError, NomadError) as e:
            self.steps.fail(detail=str(e)[:200])
            self.w_push_status.value = _ok(str(e), False)
            self.w_retry_box.layout.display = ""
        except Exception as e:  # noqa: BLE001
            self.steps.fail(detail=repr(e)[:200])
            self.w_push_status.value = _ok(f"failed: {e!r}", False)
            self.log(traceback.format_exc())
            self.w_retry_box.layout.display = ""
        finally:
            self._busy = False
            self.w_push.disabled = False
            self.w_stop.disabled = True

    def _convert_here(self):
        """Convert the data set here and put the NXem files, the updated ELN and the conversion record into the
        project (the data files are already there)."""
        r = self._retry
        sp = self.steps
        for k, t, w in (("convert", "Convert to NXem here", 4), ("transfer", "Add the NXem files to NOMAD", 2),
                        ("process", "NOMAD processes the files", 2)):
            if not sp.has(k):
                sp.add(k, t, w)
        sp.begin("convert")
        self._stop_req.clear()
        self.w_stop.disabled = False
        try:
            p = self.prepare(conversion="local", steps=sp, in_nomad=r["in_nomad"])
        except ingest_stopped() as e:
            sp.fail("convert", str(e))
            self.w_retry_box.layout.display = ""
            return
        finally:
            self.w_stop.disabled = True
        res = p.get("results") or []
        ok = sum(1 for x in res if x.get("status") == "ok")
        bad = sum(1 for x in res if x.get("status") == "failed")
        (sp.warn if bad else sp.done)("convert", f"{ok} NXem file(s)" + (f", {bad} failed" if bad else ""))
        sp.begin("transfer")
        up = self.out.upload(p["items"], upload_id=r["upload_id"], folder=p["folder"], tmp_dir=self.work_dir,
                                progress=lambda a, b: sp.update("transfer", a / max(b, 1), f"{_mb(a)} of {_mb(b)}"))
        shutil.rmtree(p["out"], ignore_errors=True)
        sp.done("transfer", f"{up['files']} file(s)")
        sp.begin("process", "waiting for NOMAD")
        st = self.out.wait_processed(r["upload_id"], timeout=1800)
        (sp.warn if st.get("errors") else sp.done)("process", str(st.get("process_status") or "done"))
        self.w_result.value = _ok(f"✔ converted here: {ok} NXem file(s) added to folder {p['folder']}", not bad)
        if bad:
            self.w_retry_box.layout.display = ""

    def _add_coauthors(self, uid, meta):
        """Users of the data set with a NOMAD account -> coauthors of the upload.  Returns a note for the status."""
        ids = [u.get("nomad_user_id") for u in meta.get("users") or [] if u.get("nomad_user_id")]
        if not ids:
            return ""
        try:
            new = self.out.add_coauthors(uid, ids)
            if new:
                self.out.wait_processed(uid, timeout=600)
        except NomadError as e:
            return (f"<br><span style='color:#b26a00'>the users could not be made co-authors of the project "
                    f"({html.escape(str(e))[:200]})</span>")
        if not new:
            return ""
        names = [u.get("name") or u["nomad_user_id"] for u in meta["users"] if u.get("nomad_user_id") in new]
        return f"<br><small>co-authors of the project now: {html.escape(', '.join(names))}</small>"

    def _poll_action(self, iid, every=5, timeout=24 * 3600, limit=None):
        """Follow the action until it ends.  Returns its final status, 'STOPPED' (the user stopped it), 'LIMIT'
        (stopped after ``limit`` seconds) or None (still running after ``timeout``)."""
        self._action_msg = ""
        t0 = time.time()
        while time.time() - t0 < timeout:
            over = limit and time.time() - t0 > limit
            if self._stop_req.is_set() or over:
                try:
                    self.out.stop_action(iid)
                except NomadError as e:
                    self.log(f"stopping action {iid}: {e}")
                return "LIMIT" if over and not self._stop_req.is_set() else "STOPPED"
            try:
                s = self.out.action_status(iid)
            except NomadError as e:
                self.w_result.value = _ok(f"status of the action: {e}", False)
                return
            if s in ("COMPLETED", "FAILED", "TERMINATED", "CANCELED", "CANCELLED", "TIMED_OUT", "STOPPED"):
                txt = ""
                try:
                    res = self.out.action_result(iid) or {}
                    res = res.get("data", res) if isinstance(res, dict) else res
                    txt = (res or {}).get("message", "") if isinstance(res, dict) else str(res)
                except NomadError as e:
                    txt = str(e)
                if s != "COMPLETED":
                    why = self.out.action_error(iid)
                    if why:
                        txt = f"{txt} — log of the action: {why}" if txt else why
                self._action_msg = str(txt or "")
                self.w_result.value = (_ok(f"NXem conversion {s.lower()}: {txt}", s == "COMPLETED"))
                return s
            self.w_result.value = (f"<i>NXem conversion on a NOMAD worker: {html.escape(s)} "
                                   f"({time.time() - t0:.0f} s)</i>")
            if self.steps.has("action"):
                self.steps.update("action", None, f"{s.lower()} on a NOMAD worker")
            for _ in range(int(every * 10)):
                if self._stop_req.is_set():
                    break
                time.sleep(0.1)


class _AppContext(assistant.Context):
    """What the chatbot may use and do in the dashboard."""

    def __init__(self, app):
        self.app = app

    def get_meta(self):
        return self.app.get_meta()

    def set_meta(self, meta):
        self.app.set_meta(meta)
        self.app._refresh_check()

    def files(self):
        a = self.app
        a.wait_inspected(timeout=60)
        with a.lock:
            return [dict(f, kind=a.kind(f)) for f in a.files.values() if f.get("ready")]

    def projects(self):
        return [(v, str(lbl)) for lbl, v in self.app.source.w_proj.options if v not in (NEW, OTHER, None)]

    def me(self):
        m = self.app._me or {}
        return {"name": m.get("name") or m.get("username") or "", "user_id": m.get("user_id")} if m else {}

    def known_instruments(self):
        return self.app._known_instruments()

    def apply_file_hints(self):
        self.app._apply_file_hints()

    def naming_codes(self):
        return self.app.naming_codes() if self.app.w_naming.value else {}

    def set_naming(self, key=None, value=None, enabled=None):
        if enabled is not None:
            self.app.w_naming.value = bool(enabled)
        if key in self.app.w_nc:
            self.app.w_nc[key].value = str(value or "")

    def naming_preview(self):
        rows, folder = self.app.naming_plan()
        if not folder:
            return rows, self.app._names(self.app.get_meta())[1]
        return rows, self.app._names(self.app.get_meta())[1]

    def select_project(self, upload_id, new_name=""):
        self.app.source.select_project(None if upload_id == NEW else upload_id, new_name)

    # ---- transfer to another NOMAD
    def is_transfer(self):
        self.app.wait_inspected(timeout=60)
        return self.app.is_transfer

    def set_transfer(self, on=True):
        a, t = self.app, self.app.target
        if on:
            if not getattr(a, "_transfer_prev", None):
                a._transfer_prev = (t.w_where.value, a.w_conv.value)
            t.w_where.value, a.w_conv.value = "other", "none"
        else:
            a._set_transfer(False)

    def target_instances(self):
        d = self.app.target.dest
        return [(str(lbl), v) for lbl, v in d.w_inst.options if v != THIS]

    def set_target(self, value, url=""):
        d = self.app.target.dest
        if value == CUSTOM:
            d.w_custom.value = url
        d.w_inst.value = value

    def target_status(self):
        d = self.app.target.dest
        who = (d.me or {}).get("name") or (d.me or {}).get("username") or ""
        return d.signed_in, d._inst_label() + (f" ({who})" if who else "")

    def target_projects(self):
        d = self.app.target.dest
        return [(v, str(lbl)) for lbl, v in d.w_proj.options if v not in (NEW, OTHER, None)]

    def select_target_project(self, upload_id, new_name=""):
        self.app.target.dest.select_project(None if upload_id == NEW else upload_id, new_name)

    def conflicts(self):
        return self.app.conflict_labels() if self.app.is_transfer else []

    def project_summary(self, upload_id):
        from . import transfer
        try:
            return transfer.project_summary(self.app.source.client, upload_id)
        except Exception:  # noqa: BLE001
            return None

    def project_name(self, upload_id):
        return dict(self.projects()).get(upload_id) or upload_id

    def source_label(self):
        return self.app.source._inst_label()

    def transfer_project(self):
        a = self.app
        if a._busy:
            return "A transfer or upload is already running (see below)."
        threading.Thread(target=a.transfer_project, daemon=True).start()
        return "The transfer of the project has started; its steps are shown below and in tab 4."

    def upload(self):
        a = self.app
        if a._busy:
            return "An upload is already running (see below)."
        if not a.client and not a.connect():
            return "I am not connected to NOMAD: connect in tab 1 first (or open the dashboard from NOMAD)."
        threading.Thread(target=a.push, daemon=True).start()
        return ("The upload has started. Its steps are shown below (and in tab 4); this can take a while for large "
                "files.")


def ingest_stopped():
    from .ingest import StoppedError
    return StoppedError


def show(**kw):
    """Display the app in Jupyter."""
    from IPython.display import display
    a = App(**kw)
    display(a.ui)
    return a
