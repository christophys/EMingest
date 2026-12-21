# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""Settings remembered in the user's browser (cookies), shared by the NOMAD dashboards.

The dashboards remember what a user entered last time -- the NOMAD of the results, folders, base names, codes of
the file naming convention, authors (name, affiliation, ORCID, e-mail), servers of the HPC block (login node, user
name, SLURM settings, Galaxy server, history, tool) -- and offer it as default or suggestion the next time.

* The values live in cookies of the browser (``emd_<key>``, JSON, one year, path ``/`` so that all dashboards of
  the same NOMAD share them, ``SameSite=Lax``, ``Secure`` on https).  They are on the user's computer only; the
  NOMAD server receives them with the requests of the dashboard but does not keep them.
* **Never** stored: tokens, API keys, passwords, one-time codes (:data:`FORBIDDEN`; :meth:`BrowserStore.set`
  refuses keys and dict entries that look like one).
* Reading: the dashboard page passes the cookies of the request (:meth:`BrowserStore.preload`), so the values are
  there when the widgets are made; the hidden widget of this module reads ``document.cookie`` in the browser as
  well (Jupyter, or cookies written after the page was loaded) and calls ``on_load``.
* Writing: :meth:`BrowserStore.set` -- the widget writes the cookie in the browser.  It must be displayed somewhere
  (``store.widget``; the panels of this package include it).

Without ipyvue (plain Python) the store keeps the values in memory only.
"""
from __future__ import annotations

import json
import re
import urllib.parse

PREFIX = "emd_"
MAX_BYTES = 3800                          # one cookie (4 kB minus name and attributes)
FORBIDDEN = re.compile(r"token|password|passwd|secret|api_?key|apikey|code$|otp", re.I)

TEMPLATE = r"""
<template><span style="display:none"></span></template>
<script>
module.exports = {
  mounted() { this.read(); this.write(this.pending); },
  watch: { pending(v) { this.write(v); } },
  methods: {
    read() {
      const out = {};
      (document.cookie || "").split(";").forEach((c) => {
        const i = c.indexOf("="); if (i < 0) return;
        const k = c.slice(0, i).trim();
        if (!k.startsWith(this.prefix)) return;
        try { out[k.slice(this.prefix.length)] = JSON.parse(decodeURIComponent(c.slice(i + 1))); } catch (e) {}
      });
      this.loaded = out;
    },
    write(v) {
      if (!v) return;
      const sec = location.protocol === "https:" ? "; Secure" : "";
      Object.entries(v).forEach(([k, val]) => {
        const name = this.prefix + k;
        if (val === null) { document.cookie = name + "=; path=/; max-age=0; SameSite=Lax" + sec; return; }
        document.cookie = name + "=" + encodeURIComponent(JSON.stringify(val)) +
          "; path=/; max-age=31536000; SameSite=Lax" + sec;
      });
    },
  },
};
</script>
"""


def _clean(value):
    """The value without entries whose keys look like secrets (recursively)."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if not FORBIDDEN.search(str(k))}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def parse_cookies(cookies):
    """{key: value} of the ``emd_`` cookies of a request (dict name -> raw value, as the dashboard pages get)."""
    out = {}
    for name, raw in (cookies or {}).items():
        if not str(name).startswith(PREFIX):
            continue
        if isinstance(raw, (list, tuple)):
            raw = raw[0] if raw else ""
        try:
            out[name[len(PREFIX):]] = json.loads(urllib.parse.unquote(str(raw)))
        except (ValueError, TypeError):
            pass
    return out


def remember_list(items, new, key=None, n=10):
    """``items`` with ``new`` first (no duplicates by ``key(x)``, at most ``n``)."""
    key = key or (lambda x: json.dumps(x, sort_keys=True))
    out = [new] + [x for x in (items or []) if key(x) != key(new)]
    return out[:n]


class BrowserStore:
    """See module docstring.  ``get(key, default)``, ``set(key, value)``, ``on_load`` callbacks."""

    def __init__(self, cookies=None):
        self.values = parse_cookies(cookies)
        self._written = {}                # everything set in this session: written again when the widget mounts
        self.on_load = []                 # called with the store when the browser has sent its cookies
        self.widget = None
        try:
            import ipyvue as vue
            import traitlets as tl

            class _Cookies(vue.VueTemplate):
                template = tl.Unicode(TEMPLATE).tag(sync=True)
                prefix = tl.Unicode(PREFIX).tag(sync=True)
                loaded = tl.Dict(allow_none=True, default_value=None).tag(sync=True)
                pending = tl.Dict(allow_none=True, default_value=None).tag(sync=True)

            self.widget = _Cookies()
            self.widget.observe(self._loaded, names="loaded")
        except Exception:  # noqa: BLE001
            import ipywidgets as W
            self.widget = W.HTML()        # nothing to do in the browser

    def preload(self, cookies):
        """Values from the cookies of the request of the page (before the browser widget has run)."""
        for k, v in parse_cookies(cookies).items():
            self.values.setdefault(k, v)

    def _loaded(self, ch):
        new = ch.get("new") or {}
        changed = any(self.values.get(k) != v for k, v in new.items())
        for k, v in new.items():
            self.values.setdefault(k, v)
        if changed:
            for cb in list(self.on_load):
                try:
                    cb(self)
                except Exception:  # noqa: BLE001
                    pass

    def get(self, key, default=None):
        v = self.values.get(key)
        return default if v is None else v

    def set(self, key, value):
        """Remember ``value`` (JSON) under ``key``; None forgets it.  Keys or entries that look like secrets are
        never stored.  False if the value is too large for a cookie."""
        if FORBIDDEN.search(key):
            raise ValueError(f"{key!r} looks like a secret: it is not stored in the browser")
        value = _clean(value)
        if value is not None and len(urllib.parse.quote(json.dumps(value))) > MAX_BYTES:
            return False
        if value is None:
            self.values.pop(key, None)
        else:
            self.values[key] = value
        self._written[key] = value
        if hasattr(self.widget, "pending"):
            self.widget.pending = dict(self._written)
        return True

    def update(self, key, **fields):
        """Merge ``fields`` into the dict stored under ``key``."""
        d = dict(self.get(key, {}) or {})
        d.update(fields)
        return self.set(key, d)

