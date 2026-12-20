# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""File tree of a NOMAD project (upload) in the dashboard (tab 1): choose files that are already in NOMAD for
processing, choose the folder of the data set, create folders and drop files into a folder.

:class:`UploadTree` lists the whole upload (``GET /uploads/{id}/rawdir/...``, recursively, up to ``max_entries``)
and shows it as an indented tree.  Clicking a folder makes it the folder of the data set; "add the selected files"
hands the selected files (and all files of selected folders) to ``on_add([path, ...])``.  A new project shows an
empty tree, in which folders can be created.  Files dropped on the drop zone (or chosen with it) go into the
chosen folder: ``on_drop(info)`` (the dashboard transfers and uploads them).
"""
from __future__ import annotations

import html
import posixpath

import ipywidgets as W

FOLDER, FILE = "📁", "📄"
SKIP_DIRS = {".volumes"}


def _mb(n):
    n = float(n or 0)
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.1f} MB" if n >= 1e5 else f"{n / 1e3:.0f} kB"


def list_tree(client, upload_id, max_entries=5000):
    """{path: (is_file, size)} of all files and folders of the upload (breadth first, at most ``max_entries``);
    second value: True if the listing was cut."""
    out, todo, cut = {}, [""], False
    while todo:
        d = todo.pop(0)
        for name, is_file, size in client.listdir(upload_id, d):
            if not name or name in SKIP_DIRS:
                continue
            p = f"{d}/{name}" if d else name
            out[p] = (bool(is_file), int(size or 0))
            if not is_file:
                todo.append(p)
            if len(out) >= max_entries:
                return out, True
    return out, cut


def tree_rows(entries):
    """[(path, label)] in tree order (folders first, then files; alphabetical), labels indented with NBSPs."""
    kids = {}
    for p in entries:
        kids.setdefault(posixpath.dirname(p), []).append(p)
    rows = []

    def walk(d, depth):
        ch = sorted(kids.get(d, []), key=lambda p: (entries[p][0], p.lower()))
        for p in ch:
            is_file, size = entries[p]
            ind = " " * (4 * depth)
            name = posixpath.basename(p)
            rows.append((p, f"{ind}{FILE} {name}  ({_mb(size)})" if is_file else f"{ind}{FOLDER} {name}/"))
            if not is_file:
                walk(p, depth + 1)
    walk("", 1)
    return rows


class UploadTree:
    """See module docstring.  ``drop``: a file-input widget (chunked transfer) used as drop zone, or None."""

    def __init__(self, on_add=None, on_folder=None, drop=None, rows=12, add_label="process the selected files",
                 add_tooltip=None, compact=False, width="560px"):
        self.client = None
        self.upload_id = None
        self.entries = {}
        self.virtual = set()             # folders created here, not yet in NOMAD
        self.folder = ""
        self._quiet = False
        self.on_load = None              # called after the project was read
        self.mark = "   ◀ data set"          # after the chosen folder
        self.new_text = ("new project: no files yet — create a folder and drop files into it, or upload them with "
                         "the data set (tab 4)")
        self.on_add = on_add
        self.on_folder = on_folder
        self.drop = drop
        self.w_list = W.SelectMultiple(options=[], rows=rows, layout=W.Layout(width=width))
        self.w_list.add_class("emingest-tree")
        self.w_list.observe(self._clicked, names="value")
        self.w_folder = W.HTML()
        self.w_new = W.Text(placeholder="new folder (e.g. tem/2026-12-04_STO)", layout=W.Layout(width="300px"))
        self.b_new = W.Button(description="create", icon="folder", layout=W.Layout(width="90px"),
                              tooltip="new folder in the chosen folder (created in NOMAD with the first files)")
        self.b_new.on_click(lambda _: self.new_folder(self.w_new.value))
        self.b_add = W.Button(description=add_label, icon="plus", button_style="info",
                              layout=W.Layout(width="230px"),
                              tooltip=add_tooltip or "add the selected files (and all files of selected folders) to "
                                                     "the files of this data set; they are not uploaded again")
        self.b_add.on_click(lambda _: self.add_selected())
        self.b_refresh = W.Button(icon="refresh", tooltip="read the files of the project again",
                                  layout=W.Layout(width="40px"))
        self.b_refresh.on_click(lambda _: self.load(self.client, self.upload_id))
        self.w_info = W.HTML()
        style = W.HTML("<style>.emingest-tree select{font-family:monospace;font-size:12px}</style>")
        self.w_buttons = W.VBox([self.b_add, self.b_refresh])        # more buttons can be added by the caller
        parts = [style, W.HBox([self.w_list, self.w_buttons])]
        if not compact:                          # compact: folder line and new folder are shown by the caller
            parts += [W.HBox([self.w_folder]), W.HBox([self.w_new, self.b_new])]
        if drop is not None:
            self.w_drop_lbl = W.HTML()
            parts.append(W.HBox([W.Box([drop], layout=W.Layout(width="560px")), self.w_drop_lbl]))
        parts.append(self.w_info)
        self.box = W.VBox(parts)
        self._show_folder()
        self.render()

    # ------------------------------------------------------------------ data
    def load(self, client, upload_id):
        """List the project ``upload_id`` (None: new project, empty tree)."""
        self.client, self.upload_id = client, upload_id
        self.entries, cut = {}, False
        if client is not None and upload_id:
            try:
                self.entries, cut = list_tree(client, upload_id)
            except Exception as e:  # noqa: BLE001
                self.w_info.value = f"<small style='color:crimson'>files of the project not read: " \
                                    f"{html.escape(str(e))}</small>"
                self.render()
                return False
        self.virtual = {v for v in self.virtual if v not in self.entries}
        n = sum(1 for f, _s in self.entries.values() if f)
        self.w_info.value = (f"<small>{self.new_text}</small>" if not upload_id else
                             f"<small>{n} file(s) in the project" + (" (list cut at 5000 entries)" if cut else "")
                             + "</small>")
        self.render()
        if self.on_load:
            self.on_load()
        return True

    def render(self):
        ent = dict(self.entries)
        for v in self.virtual:                           # created folders and their parents
            p = v
            while p and p not in ent:
                ent[p] = (False, 0)
                p = posixpath.dirname(p)
        rows = [("", f"{FOLDER} (project)/")] + tree_rows(ent)
        if self.folder and self.folder not in ent:
            self.folder = ""
        self._all = ent
        keep = [v for v in self.w_list.value if v in ent]
        self._quiet = True                       # no clicks while the list is rebuilt
        try:
            self.w_list.options = [(lbl + (self.mark if p == self.folder and p else ""), p) for p, lbl in rows]
            self.w_list.value = tuple(keep)
        finally:
            self._quiet = False
        self._show_folder()

    def _clicked(self, ch):
        if self._quiet:
            return
        sel = list(ch["new"] or ())
        if len(sel) == 1 and (sel[0] == "" or not self._all.get(sel[0], (True, 0))[0]):
            self.set_folder(sel[0])

    def set_folder(self, folder, notify=True):
        folder = "/".join(s for s in str(folder or "").replace("\\", "/").split("/") if s)
        if ".." in folder.split("/"):
            return
        changed = folder != self.folder
        self.folder = folder
        if folder and folder not in self.entries:
            self.virtual.add(folder)
        if changed:
            self.render()
        self._show_folder()
        if notify and changed and self.on_folder:
            self.on_folder(folder)

    def _show_folder(self):
        f = html.escape(self.folder) if self.folder else "not chosen (default: tem/&lt;title of the experiment&gt;)"
        self.w_folder.value = (f"<small>folder of the data set (NXem files, ELN entry): <b>{f}</b> — click a folder "
                               f"to choose it, the first line for the default</small>")
        if getattr(self, "w_drop_lbl", None) is not None:
            self.w_drop_lbl.value = ""

    def new_folder(self, name):
        name = "/".join(s for s in str(name or "").replace("\\", "/").split("/") if s)
        if not name or ".." in name.split("/"):
            return None
        path = name if name.startswith(self.folder + "/") or not self.folder else f"{self.folder}/{name}"
        self.virtual.add(path)
        self.w_new.value = ""
        self.set_folder(path)
        return path

    def selected_files(self):
        """Selected files and all files below selected folders (paths in the upload)."""
        out = []
        for v in self.w_list.value:
            if v in self.entries and self.entries[v][0]:
                out.append(v)
            elif v == "" or v in self._all:
                pre = f"{v}/" if v else ""
                out += sorted(p for p, (f, _s) in self.entries.items() if f and p.startswith(pre))
        seen = set()
        return [p for p in out if not (p in seen or seen.add(p))]

    def add_selected(self):
        files = self.selected_files()
        if not files:
            self.w_info.value = "<small style='color:#b26a00'>select files or folders in the tree first</small>"
            return []
        if self.on_add:
            self.on_add(files)
        return files

    def size(self, path):
        return self.entries.get(path, (True, 0))[1]
