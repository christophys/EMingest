# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""The people of a TEM data set as *authors* of its NOMAD entries (the "Authors" of the entry overview and search).

NOMAD derives ``metadata.authors`` from the main author, the coauthors of the upload and ``entry_coauthors``.
:func:`set_entry_authors` puts the users of the data set into ``entry_coauthors`` of the entry: a person registered
in this NOMAD (Oasis) as that user (NOMAD user ID from the dashboard's user search, else a unique user of exactly
that name), anybody else as an :class:`~nomad.datamodel.data.Author` with name and affiliation.  Making users with an
account coauthors of the upload (edit rights) is done by the dashboard (option in tab 4).

Used by the ELN schema (:class:`~emingest_nomad.schema_packages.tem.ELNTEMExperiment`) and by the normalizer
:mod:`emingest_nomad.normalizers` for the NXem files (``/ENTRY/userID``: ``name``, ``affiliation``, ``ORCID``,
``facility_user_id`` = ``nomad:<user ID>``).
"""
from __future__ import annotations

NOMAD_USER_PREFIX = "nomad:"


def split_name(name):
    """(first names, last name) of a full name ("Last, First" or "First Middle Last")."""
    name = " ".join(str(name or "").split())
    if "," in name:
        last, first = [x.strip() for x in name.split(",", 1)]
        return first, last
    parts = name.split(" ")
    return (" ".join(parts[:-1]), parts[-1]) if len(parts) > 1 else ("", name)


def nomad_user_id(value):
    """NOMAD user ID from ``nomad:<id>`` (facility_user_id of NXuser) or a plain ID; '' otherwise."""
    v = str(value or "").strip()
    if v.startswith(NOMAD_USER_PREFIX):
        return v[len(NOMAD_USER_PREFIX):].strip()
    return ""


def _norm(s):
    return " ".join(str(s or "").lower().replace(",", " ").split())


def find_user(name, search=None):
    """The ID of the one user of this NOMAD whose full name is ``name`` (case and spacing ignored); '' if there is
    none or more than one.  ``search(prefix) -> [User or dict]`` (default: NOMAD's user management)."""
    first, last = split_name(name)
    want = {_norm(f"{first} {last}"), _norm(f"{last} {first}")}
    if not last:
        return ""
    if search is None:
        try:
            from nomad.auth import user_management
            search = user_management.user_management.search_user
        except Exception:  # noqa: BLE001
            return ""
    try:
        found = list(search(last) or [])
    except Exception:  # noqa: BLE001
        return ""
    ids = set()
    for u in found:
        g = u.get if isinstance(u, dict) else (lambda k, u=u: getattr(u, k, None))
        full = _norm(f"{g('first_name') or ''} {g('last_name') or ''}") or _norm(g("name"))
        if full in want and g("user_id"):
            ids.add(g("user_id"))
    return ids.pop() if len(ids) == 1 else ""


def people_to_authors(people, main_author_id="", search=None):
    """``people``: [dict(name, first_name, last_name, affiliation, user_id)] -> values for ``entry_coauthors``
    (user IDs and :class:`Author` sections), without the main author and without duplicates."""
    from nomad.datamodel.data import Author

    out, seen = [], set()
    for p in people or []:
        first, last = p.get("first_name") or "", p.get("last_name") or ""
        if not (first or last) and p.get("name"):
            first, last = split_name(p["name"])
        uid = p.get("user_id") or ""
        if not uid and (first or last) and search is not False:
            uid = find_user(f"{first} {last}", search=search)
        if uid:
            if uid == main_author_id or uid in seen:
                continue
            seen.add(uid)
            out.append(uid)
            continue
        key = _norm(f"{first} {last}")
        if not key or key in seen:
            continue
        seen.add(key)
        a = Author()
        if first:
            a.first_name = first
        if last:
            a.last_name = last
        if p.get("affiliation"):
            a.affiliation = str(p["affiliation"])
        out.append(a)
    return out


def set_entry_authors(archive, people, logger=None, search=None):
    """Put ``people`` (see :func:`people_to_authors`) into ``archive.metadata.entry_coauthors``."""
    md = getattr(archive, "metadata", None)
    if md is None:
        return []
    main = ""
    try:
        main = (md.main_author.user_id if md.main_author is not None else "") or ""
    except Exception:  # noqa: BLE001
        main = ""
    main_name = ""
    try:
        main_name = _norm(md.main_author.name) if md.main_author is not None else ""
    except Exception:  # noqa: BLE001
        pass
    authors = []
    for a in people_to_authors(people, main, search=search):
        if not isinstance(a, str) and main_name and _norm(f"{a.first_name or ''} {a.last_name or ''}") == main_name:
            continue                                    # the main author, written without the NOMAD ID
        authors.append(a)
    try:
        md.entry_coauthors = authors
    except Exception as e:  # noqa: BLE001
        if logger:
            logger.warning("emingest: could not set the authors of the entry", exc_info=e)
        return []
    return authors


def nxem_people(h5):
    """Users (NXuser groups of the NXentry groups) of an open NeXus/HDF5 file: [dict(name, affiliation, orcid,
    user_id)]."""
    def txt(g, k):
        if k not in g:
            return ""
        v = g[k][()]
        if hasattr(v, "decode"):
            v = v.decode()
        if hasattr(v, "tolist"):
            v = v.tolist()
            if isinstance(v, list):
                v = v[0] if v else ""
            if hasattr(v, "decode"):
                v = v.decode()
        return str(v or "").strip()

    def cls(g):
        c = g.attrs.get("NX_class", b"")
        return c.decode() if hasattr(c, "decode") else str(c)

    out = []
    for en in h5.values():
        if not hasattr(en, "attrs") or cls(en) != "NXentry":
            continue
        for g in en.values():
            if hasattr(g, "attrs") and cls(g) == "NXuser":
                p = {"name": txt(g, "name"), "affiliation": txt(g, "affiliation"), "orcid": txt(g, "ORCID"),
                     "user_id": nomad_user_id(txt(g, "facility_user_id"))}
                if p["name"] or p["user_id"]:
                    out.append(p)
    return out
