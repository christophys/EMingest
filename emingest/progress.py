# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""Step-by-step progress of "Upload to NOMAD" (tab 4): an overall progress bar and the list of steps, each with
state (pending / running / done / skipped / failed), detail (file, MB/s, entries processed ...), duration and, for
the running step, its own progress bar (indeterminate where the duration is unknown).

    sp = StepProgress(widget)
    sp.start([("prepare", "Prepare ELN entry", 1), ("upload", "Transfer to NOMAD", 6), ...])
    sp.begin("upload"); sp.update("upload", 0.4, "40 % (12 MB of 30 MB, 5.1 MB/s)"); sp.done("upload", "30 MB")
"""
from __future__ import annotations

import html
import threading
import time

ICON = {"pending": ("○", "#9e9e9e"), "running": ("▶", "#1565c0"), "done": ("✔", "#2e7d32"),
        "skipped": ("–", "#9e9e9e"), "failed": ("✖", "#c62828"), "warning": ("⚠", "#b26a00")}


def _dur(s):
    s = int(round(s))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


class StepProgress:
    def __init__(self, widget=None, title="Upload to NOMAD", min_interval=0.25):
        self.widget = widget
        self.title = title
        self.min_interval = min_interval
        self.steps = []                 # [dict(key, label, weight, state, detail, frac, t0, t1)]
        self.t0 = None
        self._last = 0.0
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ steps
    def start(self, steps):
        """``steps``: [(key, label, weight)] in their order."""
        with self._lock:
            self.steps = [dict(key=k, label=lbl, weight=float(w), state="pending", detail="", frac=None, t0=None,
                               t1=None) for k, lbl, w in steps]
            self.t0 = time.time()
        self.render(force=True)

    def add(self, key, label, weight=1.0):
        """Append a step (e.g. a retry that was not planned)."""
        with self._lock:
            if self.t0 is None:
                self.t0 = time.time()
            self.steps.append(dict(key=key, label=label, weight=float(weight), state="pending", detail="", frac=None,
                                   t0=None, t1=None))
        self.render(force=True)

    def _get(self, key):
        for s in self.steps:
            if s["key"] == key:
                return s
        return None

    def has(self, key):
        return self._get(key) is not None

    def begin(self, key, detail=""):
        s = self._get(key)
        if s is None:
            return
        s.update(state="running", detail=detail, frac=None, t0=time.time(), t1=None)
        self.render(force=True)

    def update(self, key, frac=None, detail=None):
        """Progress of a running step: ``frac`` 0..1 (None: unknown), ``detail`` text."""
        s = self._get(key)
        if s is None:
            return
        if s["state"] != "running":
            s.update(state="running", t0=s["t0"] or time.time())
        s["frac"] = None if frac is None else max(0.0, min(1.0, float(frac)))
        if detail is not None:
            s["detail"] = detail
        self.render()

    def _end(self, key, state, detail):
        s = self._get(key)
        if s is None:
            return
        now = time.time()
        s.update(state=state, t1=now, t0=s["t0"] or now, frac=1.0 if state == "done" else s["frac"])
        if detail is not None:
            s["detail"] = detail
        self.render(force=True)

    def done(self, key, detail=None):
        self._end(key, "done", detail)

    def skip(self, key, detail=None):
        self._end(key, "skipped", detail)

    def warn(self, key, detail=None):
        self._end(key, "warning", detail)

    def fail(self, key=None, detail=None):
        """Mark ``key`` (default: the running step) as failed."""
        if key is None:
            key = next((s["key"] for s in self.steps if s["state"] == "running"), None)
        if key is not None:
            self._end(key, "failed", detail)

    # ------------------------------------------------------------------ view
    def fraction(self):
        tot = sum(s["weight"] for s in self.steps) or 1.0
        got = 0.0
        for s in self.steps:
            if s["state"] in ("done", "skipped", "warning"):
                got += s["weight"]
            elif s["state"] == "running" and s["frac"]:
                got += s["weight"] * s["frac"]
        return got / tot

    def html(self):
        now = time.time()
        n = len(self.steps)
        cur = next((i for i, s in enumerate(self.steps) if s["state"] == "running"), None)
        failed = any(s["state"] == "failed" for s in self.steps)
        finished = all(s["state"] in ("done", "skipped", "warning") for s in self.steps) and n
        frac = self.fraction()
        head = (f"<b>{html.escape(self.title)}</b> — " +
                ("<span style='color:#c62828'>failed</span>" if failed else
                 "<span style='color:#2e7d32'>finished</span>" if finished else
                 f"step {cur + 1} of {n}" if cur is not None else "…") +
                (f" · {_dur(now - self.t0)}" if self.t0 else ""))
        bar = (f"<div style='display:flex;align-items:center;gap:8px;margin:3px 0 4px 0'>"
               f"<progress value='{frac * 1000:.0f}' max='1000' style='width:420px;height:14px'></progress>"
               f"<b>{100 * frac:.0f} %</b></div>")
        rows = []
        for s in self.steps:
            ic, col = ICON[s["state"]]
            t = ""
            if s["t0"]:
                t = _dur((s["t1"] or now) - s["t0"])
            sub = ""
            if s["state"] == "running":
                sub = ("<progress style='width:200px;height:10px;margin-left:6px'></progress>" if s["frac"] is None
                       else f"<progress value='{s['frac'] * 1000:.0f}' max='1000' "
                            f"style='width:200px;height:10px;margin-left:6px'></progress>")
            label = f"<b>{html.escape(s['label'])}</b>" if s["state"] == "running" else html.escape(s["label"])
            rows.append(
                f"<tr><td style='color:{col};width:18px;padding:1px 4px'>{ic}</td>"
                f"<td style='padding:1px 8px 1px 0;white-space:nowrap'>{label}</td>"
                f"<td style='padding:1px 0'>{sub}</td>"
                f"<td style='padding:1px 8px;color:#555'><small>{html.escape(s['detail'] or '')}</small></td>"
                f"<td style='padding:1px 4px;color:#888;text-align:right'><small>{t}</small></td></tr>")
        return (f"<div style='border:1px solid #ddd;border-radius:6px;padding:6px 10px;margin:4px 0;"
                f"max-width:900px'>{head}{bar}<table style='font-size:13px;border-collapse:collapse'>"
                f"{''.join(rows)}</table></div>")

    def render(self, force=False):
        if self.widget is None:
            return
        now = time.time()
        if not force and now - self._last < self.min_interval:
            return
        self._last = now
        with self._lock:
            self.widget.value = self.html()

    def clear(self):
        self.steps, self.t0 = [], None
        if self.widget is not None:
            self.widget.value = ""
