# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""Where the results go: the block shared by the NOMAD dashboards (EMingest tab 4, inlineHolo tab 6, fit4DSTEM tab 4,
fitLARBED tab 4).

::

    Results go to   (•) the same NOMAD and project as the data (tab 1): nomad.physik… · project "STO"
                    ( ) another NOMAD or another project
                        NOMAD [▾ …] API token [•••] [connect] · project [▾] · file tree (click a folder)
    folder          [inlineholo_results_2026-12-21 ▾]        (suggestions: folders used before)
    base name       [STO_focal_series ▾]
    file names      [✓] after the file naming convention   PROJ [A01] NAMEABR [CTK] EXP [TEM] SAMPLE [STO]
                        MEAS [Holo] version [FRWR]      →  A01_CTK_TEM_STO_Holo_20261221_001_FRWR.nxs
    README          [✓] write a README.md describing the reconstruction (only if the folder has none)
    Authors         name · affiliation · e-mail · ORCID · role   [+ add author]

The NOMAD of the results can differ from the one the data were taken from: choose *another NOMAD* and enter its
address and an API token (the same dialog as in tab 1).  Everything except tokens is remembered in the browser
(:mod:`emingest.browserstore`) and filled in, or offered, the next time: the choice same / other and the other
NOMAD, folders and base names used (per app), the codes of the naming convention, the README choice, and the
authors (shared by all dashboards).

The app uses ``client``, ``upload_id`` / :meth:`ensure_project`, ``folder``, :meth:`file_name`, :meth:`upload`,
:meth:`readme` and ``authors.users()``; :meth:`remember` after a successful upload.
"""
from __future__ import annotations

import datetime as dt
import html
import os
import re
import time

import ipywidgets as W

from . import naming
from .authors import AuthorList
from .browserstore import remember_list
from .datasource import NEW, DataSource, NomadError, clean_folder

LABEL_W = "150px"
CODES = [("proj", "PROJ", "110px", "project code, e.g. A01 (CRC 1772) or the code of your group"),
         ("nameabr", "NAMEABR", "130px", "initials of the data creator"),
         ("exp", "EXP", "110px", "type of experiment: TEM, STEM, SEM, 4DSTEM, LARBED …"),
         ("sample", "SAMPLE", "150px", "short sample code (letters, digits, dashes; at most 12)"),
         ("meas", "MEAS", "120px", "measurement / result: Img, Holo, Diff, Sp, Phase, Strain …"),
         ("version", "version", "130px", "version or processing stage, e.g. FRWR, Fit, v2 (empty: none)")]
SHARED_CODES = ("proj", "nameabr")        # the same in all dashboards


def _lab(t):
    return W.HTML(f"<b>{t}</b>" if t else "", layout=W.Layout(width=LABEL_W, min_width=LABEL_W))


class ResultTarget:
    """See module docstring.  ``source``: the :class:`~emingest.datasource.DataSource` of tab 1; ``app``: name of
    the app (key of the remembered folders and base names); ``what``: what is described in the README ("the
    reconstruction"); ``codes``: default codes of the naming convention (exp, meas, version, sample); ``extra``:
    rows of the app shown below the file names (e.g. EMingest's original data)."""

    def __init__(self, source, store=None, app="app", what="results", work_dir=None, default_folder="",
                 base_name="", base_hint="base name of the files", codes=None, naming_default=True,
                 readme_default=True, show_codes=("proj", "nameabr", "exp", "sample", "meas", "version"),
                 extra=None, on_change=None, folder_hint="folder in the project (created if new)", preview=True):
        self.source, self.store, self.app, self.what = source, store, app, what
        self.on_change = on_change or (lambda: None)
        self.on_target = []                  # callbacks when the NOMAD / project of the results changes
        mem = self._mem()
        # ---- where
        self.w_where = W.RadioButtons(options=[("the same NOMAD and project as the data (tab 1)", "same"),
                                               ("another NOMAD or another project", "other")],
                                      value=mem.get("where", "same") if mem.get("where") in ("same", "other")
                                      else "same", layout=W.Layout(width="auto"))
        self.w_same = source.summary()
        self.dest = DataSource(what=what, server_mode=getattr(source, "server_mode", True),
                               work_dir=work_dir or source.work_dir, nomad_only=True, title="NOMAD of the results",
                               open_label="(not used)",
                               default_url=(self._shared().get("inst") or None), opener=source.opener)
        if self._shared().get("custom"):
            self.dest.w_custom.value = self._shared()["custom"]
        self.dest.tree.new_text = "new project: no files yet"
        self.dest.tree.mark = "   ◀ folder of the results"
        self.dest.on_folder.append(lambda f: self._tree_folder(f))
        self.dest.on_project.append(lambda _u: self._target_changed())
        self.dest.on_connect.append(lambda _d: self._target_changed())
        source.on_connect.append(lambda _s: (self.dest.copy_this(source), self._target_changed()))
        source.on_project.append(lambda _u: self._target_changed())
        self.w_where.observe(lambda _c: self._where_changed(), names="value")
        # ---- folder, base name
        self.w_folder = W.Combobox(value=default_folder, placeholder=folder_hint, ensure_option=False,
                                   options=list(mem.get("folders") or []), layout=W.Layout(width="420px"))
        self.w_base = W.Combobox(value=base_name, placeholder=base_hint, ensure_option=False,
                                 options=list(mem.get("bases") or []), layout=W.Layout(width="420px"))
        # ---- naming convention
        self.w_naming = W.Checkbox(value=mem.get("naming", naming_default), indent=False,
                                   description="name the files after the file naming convention",
                                   layout=W.Layout(width="auto"), style={"description_width": "initial"})
        dflt = dict(codes or {})
        shared_codes = (self.store.get("naming_codes", {}) if self.store else {}) or {}
        self.w_nc = {}
        for k, lbl, wd, tip in CODES:
            v = shared_codes.get(k) if k in SHARED_CODES else (mem.get("codes") or {}).get(k)
            self.w_nc[k] = W.Text(value=str(v if v is not None else dflt.get(k, "")), placeholder=lbl,
                                  description=lbl, tooltip=tip, style={"description_width": "initial"},
                                  layout=W.Layout(width=wd, display="flex" if k in show_codes else "none"))
        self.w_names = W.HTML()
        self.preview = preview
        for w in [self.w_naming, self.w_base, *self.w_nc.values()]:
            w.observe(lambda _c: self._preview(), names="value")
        self.w_readme = W.Checkbox(value=mem.get("readme", readme_default), indent=False,
                                   description=f"write a README.md describing the {what} (only where the folder "
                                               f"has none yet)", layout=W.Layout(width="auto"),
                                   style={"description_width": "initial"})
        # ---- authors
        self.authors = AuthorList(client=lambda: self.client, store=store, on_change=self.on_change)
        source.on_connect.append(lambda s: self.authors.fill_me(s.me))
        if source.connected:                     # tab 1 is connected already
            self.authors.fill_me(source.me)
            self.dest.copy_this(source)
        self.w_status = W.HTML()
        self.w_other = W.VBox([self.dest.box], layout=W.Layout(display="none", margin="0 0 0 18px"))
        rows = [W.HBox([_lab("Results go to"), W.VBox([self.w_where, self.w_same])]),
                self.w_other,
                W.HBox([_lab("folder"), self.w_folder]),
                W.HBox([_lab("base name"), self.w_base]),
                W.HBox([_lab("file names"), W.VBox([self.w_naming, W.HBox(list(self.w_nc.values())),
                                                    self.w_names])])]
        self.w_extra = W.VBox(list(extra or []))       # rows of the app (can be set later)
        rows += [self.w_extra, W.HBox([_lab("README"), self.w_readme]), self.authors.box, self.w_status]
        self.box = W.VBox(([store.widget] if store is not None and store.widget is not None else []) + rows)
        if store is not None:
            store.on_load.append(lambda _s: self._load_remembered())
        self._where_changed()
        self._preview()

    # ================================================================== remembered settings
    def _mem(self):
        return (self.store.get(f"target_{self.app}", {}) if self.store else {}) or {}

    def _shared(self):
        return (self.store.get("results_nomad", {}) if self.store else {}) or {}

    def _load_remembered(self):
        """Cookies arrived from the browser after the widgets were made: suggestions, and defaults where the
        user has not entered anything yet."""
        mem = self._mem()
        self.w_folder.options = list(mem.get("folders") or [])
        self.w_base.options = list(mem.get("bases") or [])
        sc = (self.store.get("naming_codes", {}) or {})
        for k, w in self.w_nc.items():
            v = sc.get(k) if k in SHARED_CODES else (mem.get("codes") or {}).get(k)
            if v and not w.value:
                w.value = str(v)

    def remember(self, folder=None, base=None):
        """Store the settings (never the token) in the browser; called after a successful upload (``folder`` /
        ``base``: the ones used, if the fields were empty)."""
        if self.store is None:
            return
        mem = self._mem()
        folder, base = folder or self.folder, base or self.base
        codes = {k: w.value.strip() for k, w in self.w_nc.items()}
        self.store.set(f"target_{self.app}", {
            "where": self.w_where.value, "naming": self.w_naming.value, "readme": self.w_readme.value,
            "folders": remember_list(mem.get("folders"), folder, n=8) if folder else mem.get("folders", []),
            "bases": remember_list(mem.get("bases"), base, n=8) if base else mem.get("bases", []),
            "codes": {k: v for k, v in codes.items() if k not in SHARED_CODES}})
        self.store.set("naming_codes", {k: codes[k] for k in SHARED_CODES if codes.get(k)})
        if self.other:
            self.store.set("results_nomad", {"inst": self.dest.w_inst.value if self.dest.w_inst.value != "__this__"
                                             else None, "custom": self.dest.w_custom.value.strip()})
        self.authors.remember()

    # ================================================================== where
    @property
    def other(self):
        return self.w_where.value == "other"

    def _where_changed(self):
        self.w_other.layout.display = "flex" if self.other else "none"
        self.w_same.layout.display = "none" if self.other else "flex"
        if self.other and not self.dest.connected:
            if self.source._this is not None:
                self.dest.copy_this(self.source)
            self.dest.w_conn.value = ("<small style='color:#b26a00'>choose the NOMAD of the results, enter an API "
                                      "token and press connect</small>")
        self._target_changed()

    def _target_changed(self):
        self._status()
        for cb in self.on_target:
            cb(self)
        self.on_change()

    def _status(self):
        if not self.signed_in:
            t = ("<small style='color:#b26a00'>the results cannot be uploaded yet: "
                 + ("connect to the NOMAD of the results above" if self.other else
                    "connect to NOMAD in tab 1 (NOMAD login or API token)") + "</small>")
        else:
            t = ""
        self.w_status.value = t

    def _tree_folder(self, folder):
        if folder != self.w_folder.value:
            self.w_folder.value = folder

    @property
    def panel(self):
        """The data source panel the results go to (tab 1, or the one of this block)."""
        return self.dest if self.other else self.source

    @property
    def client(self):
        return self.panel.client

    @property
    def url(self):
        return self.panel.url

    @property
    def token(self):
        return self.panel.token

    @property
    def signed_in(self):
        return self.panel.signed_in

    @property
    def upload_id(self):
        return self.panel.upload_id

    @property
    def new_project(self):
        return self.panel.w_proj.value == NEW

    @property
    def project_name(self):
        return self.panel.project_name

    @property
    def differs(self):
        """The results go to another NOMAD or another project than the data of tab 1."""
        if not self.other:
            return False
        return (self.dest.url or "").rstrip("/") != (self.source.url or "").rstrip("/") or \
            self.dest.upload_id != self.source.upload_id or self.new_project

    @property
    def folder(self):
        try:
            return clean_folder(self.w_folder.value)
        except ValueError:
            return ""

    @property
    def base(self):
        # no spaces (NOMAD cannot open .nxs files with spaces in the name), nothing that breaks URLs or paths
        return re.sub(r"[\s#?%&+;\"'<>\\/]+", "_", self.w_base.value.strip()).strip("_")

    def ensure_project(self, default_name=""):
        return self.panel.ensure_project(default_name)

    def gui_url(self, upload_id=None):
        c = self.client
        return c.gui_url(upload_id or self.upload_id) if c is not None and (upload_id or self.upload_id) else None

    # ================================================================== names
    def codes(self, **defaults):
        """The codes of the naming convention: the fields, else ``defaults``."""
        out = {k: naming.clean(v) for k, v in defaults.items() if v}
        out.update({k: naming.clean(w.value) for k, w in self.w_nc.items() if naming.clean(w.value)})
        return out

    def file_name(self, ext=".nxs", n=1, date=None, meas=None, version=None, base=None, **defaults):
        """Name of a result file: after the naming convention (if chosen) or ``<base>[_<n>]<ext>``."""
        ext = ext if (not ext or ext.startswith(".")) else "." + ext
        if self.w_naming.value:
            c = self.codes(**defaults)
            if meas:
                c["meas"] = naming.clean(meas)
            if version is not None:
                c["version"] = naming.clean(version)
            d = naming.ymd(date) if date else time.strftime("%Y%m%d")
            parts = [c.get("proj") or "PROJ", c.get("nameabr") or "NN", c.get("exp") or "EM",
                     naming.clean(c.get("sample") or "sample", naming.SAMPLE_MAX), c.get("meas") or "Res", d,
                     f"{int(n):03d}"] + ([c["version"]] if c.get("version") else [])
            return "_".join(parts) + ext
        b = base or self.base or "result"
        return f"{b}_{int(n):03d}{ext}" if n and n > 1 else b + ext

    def _preview(self):
        if not self.preview:
            return
        try:
            ex = self.file_name(".nxs")
        except Exception as e:  # noqa: BLE001
            ex = f"({e})"
        self.w_names.value = (f"<small style='color:#555'>e.g. <code>{html.escape(ex)}</code>"
                              + ("" if self.w_naming.value else " — tick the box for names after the convention "
                                 "PROJ_NAMEABR_EXP_SAMPLE_MEAS_YYYYMMDD_###_version") + "</small>")

    # ================================================================== upload
    def upload(self, files, folder=None, upload_name="", progress=None, status=None):
        """Files [(local path, name in the folder)] or [local path] into ``folder`` (default: the folder of this
        block) of the project of the results (a new project is created if chosen).  Returns the result of
        :meth:`NomadClient.upload` (upload_id, files ...)."""
        if not self.signed_in:
            raise NomadError("not signed in to the NOMAD of the results" + ("" if self.other else " (tab 1)"))
        uid = self.ensure_project(upload_name or self.base or self.what)
        folder = clean_folder(self.folder if folder is None else folder)
        r = self.client.upload(files, upload_id=uid, folder=folder, tmp_dir=self.panel.work_dir, progress=progress,
                               status=status)
        self.remember()
        try:
            self.panel.tree.load(self.client, uid)
        except Exception:  # noqa: BLE001
            pass
        return r

    def readme_exists(self, folder=None):
        c, uid = self.client, self.upload_id
        if c is None or not uid:
            return False
        f = clean_folder(self.folder if folder is None else folder)
        try:
            return bool(c.raw_exists(uid, f"{f}/README.md" if f else "README.md"))
        except Exception:  # noqa: BLE001
            return False

    def readme(self, title, overview="", files=(), inputs=(), parameters=(), software="", notes="", date=None,
               **defaults):
        """README.md (Markdown) of the folder of the results.  ``files``: [(name, description)];
        ``inputs``: [(where, description)] (e.g. the NOMAD files the results were made from); ``parameters``:
        [(name, value)]; ``software``: name and version."""
        today = (date or dt.date.today()).isoformat() if not isinstance(date, str) else date
        users = [u for u in self.authors.users() if u.get("name")]
        L = ["# README", "", f"Version {today}  ",
             "Author(s): " + (", ".join(u["name"] for u in users) or "unknown")
             + f" (generated by {software or self.app}; please extend it and keep it up to date)", "",
             "## Overview", "", f"- {title}"]
        if overview:
            L += [f"- {overview}"]
        L += [""]
        if self.w_naming.value:
            c = self.codes(**defaults)
            L += ["## File naming convention", "", "Result files in this folder are named after the file naming "
                  "convention (only letters, digits and dashes in a field; fields separated by underscores):", "",
                  f"`{naming.PATTERN}`", ""]
            for k, lbl, _w, tip in CODES:
                L.append(f"- {{{lbl.upper() if k != 'version' else 'version'}}} = {tip.split(':')[0]}"
                         + (f": **{c[k]}**" if c.get(k) else ""))
            L += ["- {YYYYMMDD} = date (ISO 8601)", "- {###} = sequence number", "- {ext} = file format extension",
                  ""]
        if files:
            L += ["## Contents", ""] + [f"- `{n}`: {d}" for n, d in files] + [""]
        if inputs or parameters or software:
            L += ["## Provenance", ""]
            L += [f"- Input: {w}" + (f" — {d}" if d else "") for w, d in inputs]
            if software:
                L += [f"- Software: {software}"]
            if parameters:
                L += ["", "| parameter | value |", "|---|---|"]
                L += [f"| {html.escape(str(k))} | {html.escape(str(v))} |" for k, v in parameters]
            L += [""]
        if users:
            L += ["## Authors", "", "| name | affiliation | ORCID | e-mail | role |", "|---|---|---|---|---|"]
            L += ["| " + " | ".join(str(u.get(k, "")) for k in ("name", "affiliation", "orcid", "email", "role"))
                  + " |" for u in users]
            L += [""]
        if notes:
            L += ["## Notes", "", notes, ""]
        return "\n".join(L)

    def write_readme(self, path, *args, **kw):
        """Write :meth:`readme` to ``path`` (local); returns the path (None if not chosen)."""
        if not self.w_readme.value:
            return None
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.readme(*args, **kw))
        return path

    def summary(self):
        """One line for other places: where the results go."""
        if not self.signed_in:
            return "not connected"
        proj = "a new project" if self.new_project else (self.project_name or self.upload_id or "—")
        where = self.panel._inst_label()
        return f"{where} · {proj} · {self.folder or '(top level)'}"
