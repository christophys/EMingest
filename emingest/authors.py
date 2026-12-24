# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""The authors of results (name, affiliation, e-mail, ORCID, role), shared by the NOMAD dashboards.

Part of the results block (:mod:`emingest.target`).  Each row can be linked to a user of the NOMAD the results go
to (button with the person icon); linked users can be made co-authors of the NOMAD project.  Authors entered once
are remembered in the browser (:mod:`emingest.browserstore`, key ``authors``) and offered again: type the
beginning of a name and choose it, the other fields are filled in.  The first of them (the main author of the last
upload in this browser) is the default author of a new data set; the signed-in NOMAD user is the default only where
nothing is remembered.
"""
from __future__ import annotations

import html
import re

import ipywidgets as W

from . import metadata as md

FIELDS = [("name", "Name", "210px"), ("affiliation", "Affiliation", "210px"), ("email", "E-mail", "190px"),
          ("orcid", "ORCID", "190px"), ("role", "Role", "110px")]
KEEP = ("nomad_user_id", "source_operator", "address", "telephone_number")   # kept when the row is edited
ORCID = re.compile(r"^(https?://orcid\.org/)?\d{4}-\d{4}-\d{4}-\d{3}[\dX]$")
REMEMBER = 12


class AuthorList:
    """Rows of authors.  ``client()``: the NOMAD client for linking users (or None); ``store``: a
    :class:`~emingest.browserstore.BrowserStore`; ``on_change()``: called when a value changes."""

    def __init__(self, client=None, store=None, on_change=None, title="Authors",
                 note="(name, affiliation, e-mail, ORCID — NXem /ENTRY/userID, README, NOMAD co-authors)"):
        self.client = client or (lambda: None)
        self.store = store
        self.on_change = on_change or (lambda: None)
        self.rows = []
        self._auto = None          # how the only row was filled by default: "stored" / "me" (None: by the user)
        self._filling = False
        self.w_rows = W.VBox([])
        b_add = W.Button(description="add author", icon="user-plus", layout=W.Layout(width="130px"))
        b_add.on_click(lambda _: self.add({}))
        self.w_note = W.HTML()
        self.box = W.VBox([W.HTML(f"<b>{html.escape(title)}</b> <small>{html.escape(note)}</small>"), self.w_rows,
                           W.HBox([b_add, self.w_note])])
        self.add({})
        self.fill_remembered()                 # cookies passed with the page request: there already
        if store is not None:
            store.on_load.append(lambda _s: (self._suggest(), self.fill_remembered()))

    # ------------------------------------------------------------------ remembered authors
    def known(self):
        return [a for a in (self.store.get("authors", []) if self.store else []) if isinstance(a, dict)
                and a.get("name")]

    def _suggest(self):
        names = [a["name"] for a in self.known()]
        for e in self.rows:
            e["w"]["name"].options = names
        if names:
            self.w_note.value = (f"<small style='color:#777'>{len(names)} author(s) remembered in this browser: "
                                 f"type the beginning of a name</small>")

    def remember(self):
        """Store the authors of the rows in the browser (newest first, at most 12)."""
        if self.store is None:
            return
        old = self.known()
        new = [{k: v for k, v in u.items() if k in ("name", "affiliation", "email", "orcid", "role")}
               for u in self.users() if u.get("name")]
        names = {u["name"].lower() for u in new}
        self.store.set("authors", (new + [a for a in old if a["name"].lower() not in names])[:REMEMBER])
        self._suggest()

    # ------------------------------------------------------------------ rows
    def add(self, u):
        ws = {}
        for k, lbl, wd in FIELDS:
            if k == "name":
                ws[k] = W.Combobox(value=str(u.get(k) or ""), placeholder=lbl, ensure_option=False,
                                   options=[a["name"] for a in self.known()], layout=W.Layout(width=wd))
            else:
                ws[k] = W.Text(value=str(u.get(k) or ""), placeholder=lbl, layout=W.Layout(width=wd))
        rm = W.Button(icon="times", tooltip="remove", layout=W.Layout(width="36px"))
        b_find = W.Button(icon="user", tooltip="link to a user of the NOMAD the results go to (the person then appears "
                                               "under 'Authors' of the entries with their account)",
                          layout=W.Layout(width="36px"))
        w_link = W.HTML(layout=W.Layout(width="150px"))
        w_pick = W.Dropdown(options=[], layout=W.Layout(width="240px", display="none"))
        row = W.VBox([W.HBox(list(ws.values()) + [b_find, w_link, rm]), w_pick])
        entry = {"row": row, "w": ws, "link": w_link, "pick": w_pick,
                 "extra": {k: str(u[k]) for k in KEEP if u.get(k)}}
        for w in ws.values():
            w.observe(lambda _ch: self._changed(), names="value")
        ws["name"].observe(lambda ch: self._known_name(entry, ch["new"]), names="value")
        ws["orcid"].observe(lambda ch: self._check_orcid(entry), names="value")
        self.rows.append(entry)
        self.show_link(entry)

        def remove(_):
            if entry in self.rows:
                self.rows.remove(entry)
            self.w_rows.children = [e["row"] for e in self.rows]
            self.on_change()
        rm.on_click(remove)
        b_find.on_click(lambda _: self.find(entry))
        w_pick.observe(lambda ch: self._pick(entry, ch["new"]), names="value")
        self.w_rows.children = [e["row"] for e in self.rows]
        return entry

    def _changed(self):
        if not self._filling:
            self._auto = None
        self.on_change()

    def _only_row(self):
        """The single row if it is empty or was filled by default, else None."""
        if len(self.rows) != 1:
            return None
        r = self.rows[0]
        empty = not any((w.value or "").strip() for w in r["w"].values())
        return r if empty or self._auto else None

    def _fill(self, r, u, how, replace=False):
        self._filling = True
        try:
            for k, w in r["w"].items():
                v = str(u.get(k) or "")
                if v and (replace or not (w.value or "").strip()):
                    w.value = v
                elif replace and k != "name":
                    w.value = ""
        finally:
            self._filling = False
        self._auto = how
        self.on_change()

    def fill_remembered(self):
        """The main author remembered in this browser (the first one of the last upload) as the default author."""
        known = self.known()
        r = self._only_row()
        if not known or r is None or self._auto == "stored":
            return
        a = known[0]
        cur = (r["w"]["name"].value or "").strip()
        if cur and cur.lower() == a["name"].lower():          # the signed-in user: keep the link, add the rest
            self._fill(r, a, "stored")
            return
        if cur:                                                # another signed-in user: the remembered one wins
            r["extra"].pop("nomad_user_id", None)
        self._fill(r, a, "stored", replace=True)
        self.show_link(r)

    def _known_name(self, entry, name):
        a = next((x for x in self.known() if x["name"] == name), None)
        if not a:
            return
        for k, w in entry["w"].items():
            if k != "name" and a.get(k) and not w.value.strip():
                w.value = str(a[k])

    def _check_orcid(self, entry):
        v = entry["w"]["orcid"].value.strip()
        if v and not ORCID.match(v):
            self.show_link(entry, "ORCID: 0000-0000-0000-0000")
        else:
            self.show_link(entry)

    def users(self):
        """[dict(name, affiliation, email, orcid, role, nomad_user_id ...)] of the filled rows."""
        out = []
        for e in self.rows:
            u = {k: w.value.strip() for k, w in e["w"].items() if (w.value or "").strip()}
            u.update(e["extra"])
            if u:
                out.append(u)
        return out

    def set_users(self, users):
        self._auto = None
        self.rows = []
        for u in users or [{}]:
            self.add(u)
        self.w_rows.children = [e["row"] for e in self.rows]

    def fill_me(self, me):
        """The signed-in NOMAD user as the first author, if no author is entered (or remembered) yet; if the
        remembered main author is that user, the row is linked to the account."""
        name = str((me or {}).get("name") or (me or {}).get("username") or "")
        r = self._only_row()
        if not name or r is None:
            return
        cur = (r["w"]["name"].value or "").strip()
        if cur and cur.lower() != name.lower():               # another (remembered) author: left as it is
            return
        if not cur:
            self._fill(r, {"name": name, "affiliation": me.get("affiliation"), "email": me.get("email")}, "me")
        if me.get("user_id"):
            r["extra"]["nomad_user_id"] = str(me["user_id"])
            self.show_link(r)

    # ------------------------------------------------------------------ NOMAD users
    def show_link(self, entry, note=""):
        uid = entry["extra"].get("nomad_user_id")
        entry["link"].value = (f"<small style='color:#2e7d32' title='NOMAD user {html.escape(uid)}'>✔ NOMAD user"
                               f"</small>" if uid and not note else
                               f"<small style='color:#999'>{html.escape(note)}</small>")

    def search(self, name):
        """Users of the NOMAD whose name starts like the last (or first) name in ``name``."""
        client = self.client()
        first, last = md.split_name(name)
        found = {}
        for q in [x for x in (last, first.split(" ")[0] if first else "") if x and len(x) >= 2]:
            for d in client.search_users(q):
                if d.get("user_id"):
                    found[d["user_id"]] = d
            if found:
                break
        return list(found.values())

    def find(self, entry):
        name = entry["w"]["name"].value.strip()
        if not self.client():
            self.show_link(entry, "connect to NOMAD first")
            return
        if not name:
            self.show_link(entry, "enter the name first")
            return
        try:
            found = self.search(name)
        except Exception as e:  # noqa: BLE001
            self.show_link(entry, f"search failed: {e}")
            return
        if not found:
            entry["extra"].pop("nomad_user_id", None)
            entry["pick"].layout.display = "none"
            self.show_link(entry, "not a user of this NOMAD")
            return

        def label(d):
            full = " ".join(x for x in (d.get("first_name"), d.get("last_name")) if x) or d.get("name") or d["user_id"]
            return full + (f" · {d['affiliation']}" if d.get("affiliation") else "")
        entry["_found"] = {d["user_id"]: d for d in found}
        entry["pick"].options = [("— not linked —", "")] + [(label(d), d["user_id"]) for d in found]
        entry["pick"].value = entry["extra"].get("nomad_user_id") if entry["extra"].get("nomad_user_id") in \
            entry["_found"] else ""
        entry["pick"].layout.display = "flex"
        self.show_link(entry, f"{len(found)} user(s) found: choose")

    def _pick(self, entry, uid):
        if uid:
            d = (entry.get("_found") or {}).get(uid) or {}
            entry["extra"]["nomad_user_id"] = uid
            full = " ".join(x for x in (d.get("first_name"), d.get("last_name")) if x)
            if full and not entry["w"]["name"].value.strip():
                entry["w"]["name"].value = full
            if d.get("affiliation") and not entry["w"]["affiliation"].value.strip():
                entry["w"]["affiliation"].value = d["affiliation"]
            entry["pick"].layout.display = "none"
        else:
            entry["extra"].pop("nomad_user_id", None)
        self.show_link(entry)

    def link_all(self):
        """Link rows not linked yet to the NOMAD user with exactly that name (if exactly one).  Number of links."""
        if not self.client():
            return 0
        n = 0
        for e in self.rows:
            name = e["w"]["name"].value.strip()
            if not name or e["extra"].get("nomad_user_id"):
                continue
            f, la = md.split_name(name)
            want, alt = " ".join(f"{f} {la}".lower().split()), " ".join(f"{la} {f}".lower().split())
            try:
                hits = [d for d in self.search(name) if " ".join(
                    f"{d.get('first_name') or ''} {d.get('last_name') or ''}".lower().split()) in (want, alt)]
            except Exception:  # noqa: BLE001
                continue
            if len(hits) == 1:
                e["extra"]["nomad_user_id"] = hits[0]["user_id"]
                self.show_link(e)
                n += 1
        return n
