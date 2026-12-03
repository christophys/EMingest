# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""Metadata templates: the metadata of tab 2, saved for later data sets.

* on the server, per NOMAD user (``<dir>/<user id>/<name>.yaml``) or for all users (``<dir>/_shared/``), where
  ``<dir>`` is ``EMINGEST_TEMPLATE_DIR``, by default ``.volumes/fs/emingest/metadata-templates`` next to the
  NOMAD files when running in NOMAD (persistent), else ``~/.local/share/emingest/metadata-templates``;
* as a file to download and load again (:func:`dump` / :func:`parse`).

A template file is YAML::

    emingest_metadata_template: {version: 1, name: ..., saved: <ISO time>, saved_by: ..., saved_by_id: ...}
    metadata: {entry: ..., project: ..., sample: ..., instrument: ..., users: [...], tags: [...]}

:func:`parse` also reads ``eln_data.yaml`` files and ELN archives (``.archive.yaml``) of earlier data sets.
"""
from __future__ import annotations

import copy
import os
import re

import yaml

from . import metadata as md

KEY = "emingest_metadata_template"
SHARED = "_shared"


def template_dir() -> str:
    env = os.environ.get("EMINGEST_TEMPLATE_DIR")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    try:
        from nomad.config import config
        base = os.path.dirname(config.fs.staging.rstrip("/"))       # .volumes/fs, the persistent NOMAD files
        if base:
            return os.path.abspath(os.path.join(base, "emingest", "metadata-templates"))
    except Exception:  # noqa: BLE001, S110 - not running in NOMAD
        pass
    return os.path.expanduser("~/.local/share/emingest/metadata-templates")


def _user_folder(user_id) -> str:
    uid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(user_id or "local"))
    return uid if uid != SHARED else "_" + uid


def slug(name: str) -> str:
    s = re.sub(r"[^\w.-]+", "_", (name or "").strip(), flags=re.UNICODE).strip("._")
    return s[:80] or "template"


def template_metadata(meta: dict) -> dict:
    """What a template keeps: everything but the provenance of a single data set (``source``)."""
    m = copy.deepcopy(meta)
    m.pop("source", None)
    return m


def dump(meta: dict, name: str, user_name: str = "", user_id: str = "") -> str:
    head = {"version": 1, "name": name, "saved": md.now_iso()}
    if user_name:
        head["saved_by"] = user_name
    if user_id:
        head["saved_by_id"] = str(user_id)
    return yaml.safe_dump({KEY: head, "metadata": template_metadata(meta)}, sort_keys=False, allow_unicode=True)


def parse(text) -> tuple[dict, dict]:
    """(metadata, header) of a template, an ``eln_data.yaml`` or an ELN archive (YAML or JSON text / bytes)."""
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig")
    d = yaml.safe_load(text) or {}
    if not isinstance(d, dict):
        raise ValueError("not a metadata file")  # noqa: TRY004 - a content error, reported to the user
    if KEY in d:
        m = md.empty()
        m = md.merge(m, d.get("metadata") or {}, overwrite=True)
        for sec, key, _l in md.HTML_FIELDS:
            v = ((d.get("metadata") or {}).get(sec) or {}).get(key)
            if v:
                m[sec][key] = v
        return m, dict(d[KEY] or {})
    if "data" in d:
        from . import eln as elnm
        return elnm.meta_from_archive(d), {"name": "ELN archive"}
    return md.from_eln_data(d), {"name": "eln_data.yaml"}


def save(meta: dict, name: str, user_id, user_name: str = "", shared: bool = False, root: str | None = None) -> str:
    root = root or template_dir()
    folder = os.path.join(root, SHARED if shared else _user_folder(user_id))
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, slug(name) + ".yaml")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(dump(meta, name, user_name, user_id))
    os.replace(tmp, path)
    return path


def listing(user_id, root: str | None = None) -> list[dict]:
    """Templates of the user and the shared ones: dict(name, path, shared, saved, saved_by, own)."""
    root = root or template_dir()
    out = []
    for shared, folder in ((False, _user_folder(user_id)), (True, SHARED)):
        d = os.path.join(root, folder)
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".yaml"):
                continue
            path = os.path.join(d, fn)
            try:
                with open(path, encoding="utf-8") as f:
                    head = (yaml.safe_load(f) or {}).get(KEY) or {}
            except Exception:  # noqa: BLE001, S112 - unreadable files are not listed
                continue
            out.append({"name": str(head.get("name") or fn[:-5]), "path": path, "shared": shared,
                        "saved": str(head.get("saved") or ""), "saved_by": str(head.get("saved_by") or ""),
                        "own": (not shared) or str(head.get("saved_by_id") or "") == str(user_id or "")})
    return sorted(out, key=lambda t: (t["shared"], t["name"].lower()))


def load(path: str) -> tuple[dict, dict]:
    with open(path, encoding="utf-8") as f:
        return parse(f.read())


def delete(path: str, user_id, root: str | None = None) -> None:
    """Delete a template of the user, or a shared one the user saved."""
    root = os.path.abspath(root or template_dir())
    path = os.path.abspath(path)
    if os.path.dirname(os.path.dirname(path)) != root:
        raise ValueError("not a template")
    folder = os.path.basename(os.path.dirname(path))
    if folder == SHARED:
        _m, head = load(path)
        if str(head.get("saved_by_id") or "") != str(user_id or ""):
            raise PermissionError("only the user who saved a shared template can delete it")
    elif folder != _user_folder(user_id):
        raise PermissionError("not your template")
    os.remove(path)
