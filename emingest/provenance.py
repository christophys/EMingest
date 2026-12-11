# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""Acquisition metadata and their provenance in the NXem file (findings of the EMingest validation report,
E. Rotunno, 10 Dec 2026).

* :func:`velox_event_metadata` -- Thermo Fisher Velox EMD read by pynxtools-em (<= 0.4.6): its mapping assumes nm,
  mm, mrad, µm and degrees, but Velox stores SI (m, rad, s; cf. rosettasciio, which converts the tilts from rad and
  the camera length from m).  The event-level optics, stage and scan values are rewritten from the original
  metadata in SI; the active detector (name, exposure time, binning), illumination mode, spot size, operating mode
  (translated: 1 = TEM, 2 = STEM) are added; the image keeps the data type of the file and its axes the
  NXdata indices of ``axes = [axis_j, axis_i]``.  The source file and its checksum are recorded per event.
* :func:`original_metadata_notes` -- the complete vendor metadata (rosettasciio ``original_metadata``) as JSON in
  ``/ENTRY/noteID[noteN]`` (NXem: "serialized resources ... formatted using proprietary data models"), linked to
  the source file by its SHA-256: nothing the mapping leaves out is lost.
* :func:`attribute_sample` -- ``eventID/identifier_sample`` only when the event's acquisition time lies within the
  session (start/end time of the data set); otherwise nothing is asserted.
* :func:`record_conflicts` -- values of the data set (eLabFTW, form) that differ from those in the file are kept
  out of the file's fields and listed in a note.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re

import numpy as np

ENTRY = 1
PRE = f"/ENTRY[entry{ENTRY}]"
VELOX_MODES = {"1": "TEM", "2": "STEM"}
MAX_NOTE_BYTES = 2_000_000


def _flat(d, prefix=""):
    out = {}
    if isinstance(d, dict):
        for k, v in d.items():
            out.update(_flat(v, f"{prefix}{k}/"))
    else:
        out[prefix[:-1]] = d
    return out


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _event_ids(template):
    ids = set()
    for k in template.keys():
        m = re.search(r"/measurement/eventID\[event(\d+)\]", k)
        if m:
            ids.add(int(m.group(1)))
    return sorted(ids)


def _json_default(o):
    try:
        if isinstance(o, np.generic):
            return o.item()
        if isinstance(o, np.ndarray):
            return o.tolist() if o.size <= 1000 else f"<array {o.shape} {o.dtype}>"
    except ImportError:
        pass
    if isinstance(o, bytes):
        return o.decode("utf-8", "replace")
    return str(o)


# ------------------------------------------------------------------------------------------------ Velox (P1-P3)
def velox_objects(path):
    """The rosettasciio objects of a Velox EMD in the order in which pynxtools-em makes events of them
    (same filters as pynxtools_em.parsers.rsciio_velox).  [] if the file is not a Velox EMD."""
    if not path.lower().endswith(".emd"):
        return []
    from rsciio.emd import file_reader

    try:
        objs = file_reader(path)
    except Exception:  # noqa: BLE001
        return []
    try:
        from pynxtools_em.utils.velox_utils import velox_image_spectrum_or_generic_nxdata
    except ImportError:                                 # pragma: no cover
        velox_image_spectrum_or_generic_nxdata = lambda axes: "x"  # noqa: E731
    out = []
    for o in objs:
        if not isinstance(o, dict) or not all(k in o for k in ("data", "axes", "metadata", "original_metadata")):
            continue
        if not ((o.get("metadata") or {}).get("General") or {}).get("title"):
            continue
        if not velox_image_spectrum_or_generic_nxdata(o["axes"]):
            continue
        out.append(o)
    if not any("Optics" in (o.get("original_metadata") or {}) or "Stage" in (o.get("original_metadata") or {})
               for o in out):
        return []
    return out


def _set(t, key, value, unit=None):
    if value is None:
        return
    t[key] = value
    if unit:
        t[key + "/@units"] = unit


def velox_event_metadata(template, path, checksum):
    """Correct and complete the event metadata pynxtools-em wrote for a Velox EMD (see module docstring).
    Returns a list of short notes (what was changed)."""
    objs = velox_objects(path)
    events = _event_ids(template)
    notes = []
    if not objs or len(objs) != len(events):
        if objs:
            notes.append(f"Velox: {len(objs)} data sets but {len(events)} events: event metadata left as read")
        return notes
    for ev, o in zip(events, objs):
        om = _flat(o.get("original_metadata") or {})
        g = f"{PRE}/measurement/eventID[event{ev}]"
        ins = f"{g}/instrument"
        # P1: SI as stored by Velox
        for fld, src, unit in (("defocus", "Optics/Defocus", "m"), ("camera_length", "Optics/CameraLength", "m"),
                               ("semi_convergence_angle", "Optics/BeamConvergence", "rad"),
                               ("rotation", "Optics/ScanRotation", "rad")):
            if src in om:
                _set(template, f"{ins}/optics/{fld}", _num(om[src]), unit)
        if "Scan/DwellTime" in om:
            _set(template, f"{ins}/ebeam_column/scan_controller/dwell_time", _num(om["Scan/DwellTime"]), "s")
        for fld, src in (("tilt1", "Stage/AlphaTilt"), ("tilt2", "Stage/BetaTilt")):
            if src in om:
                _set(template, f"{ins}/stageID[stage]/{fld}", _num(om[src]), "rad")
        pos = [_num(om.get(f"Stage/Position/{c}")) for c in "xyz"]
        if all(p is not None for p in pos):
            _set(template, f"{ins}/stageID[stage]/position", np.asarray(pos, dtype=np.float64), "m")
        # operating mode in words (not the vendor code)
        mode = VELOX_MODES.get(str(om.get("Optics/OperatingMode", "")).strip(), "")
        sub = str(om.get(f"Optics/{mode.capitalize()}OperatingSubMode", "") or
                  om.get("Optics/TemOperatingSubMode", "") or "").strip() if mode else ""
        if mode:
            template[f"{ins}/ebeam_column/operation_mode"] = f"{mode} {sub}".strip()
        # P2: the active detector with its exposure time and binning; illumination
        det_name = str(om.get("BinaryResult/Detector") or "").strip()
        di = str(om.get("BinaryResult/DetectorIndex", "")).strip()
        dp = f"Detectors/Detector-{di}/" if di else ""
        if det_name:
            dg = f"{ins}/detectorID[detector1]"
            template[f"{dg}/local_name"] = det_name
            if dp and f"{dp}DetectorType" in om:
                template[f"{dg}/type"] = str(om[f"{dp}DetectorType"])
            if dp and f"{dp}ExposureTime" in om:
                _set(template, f"{dg}/count_time", _num(om[f"{dp}ExposureTime"]), "s")
            dmode = str(om.get(f"{dp}ExposureMode") or "").strip() if dp else ""
            template[f"{dg}/operation_mode"] = dmode or str(om.get("BinaryResult/AcquisitionUnit") or "unknown")
            for k in list(template.keys()):                 # image / spectrum -> the NXdetector instance
                mm = re.match(re.escape(g) + r"/(\w+ID\[\w+\])/(image|spectrum)_\w+/(real|intensity)$", k)
                if mm:
                    template[f"{g}/{mm.group(1)}/PROCESS[process]/detector_identifier"] = "detector1"
        if not template.get(f"{g}/start_time"):            # acquisition time (Velox: AcquisitionStartDatetime)
            t = unix_or_iso(o.get("metadata"))
            if t:
                template[f"{g}/start_time"] = t
        extra = {}
        if dp:
            bw, bh = om.get(f"{dp}Binning/width"), om.get(f"{dp}Binning/height")
            if bw is not None and bh is not None:
                extra["binning"] = f"{bw} x {bh}"
        for k, src in (("illumination_mode", "Optics/IlluminationMode"), ("spot_index", "Optics/SpotIndex"),
                       ("probe_mode", "Optics/ProbeMode")):
            if src in om and str(om[src]).strip() not in ("", "None"):
                extra[k] = str(om[src])
        for k, v in extra.items():
            template[f"{g}/COLLECTION[acquisition_settings]/{k}"] = v
        # P3: data type of the file, NXdata axis indices of axes = [axis_j, axis_i]
        data = o.get("data")
        for k in list(template.keys()):
            if not k.startswith(g + "/"):
                continue
            if k.endswith("/image_2d/real") and data is not None:
                arr = np.asarray(data)
                if arr.ndim == 3 and arr.shape[0] == 1:
                    arr = arr[0]
                cur = template[k]
                cur_a = getattr(cur, "get", None) and cur.get("compress") if isinstance(cur, dict) else cur
                try:
                    if np.shape(cur_a) == arr.shape and np.array_equal(np.asarray(cur_a), arr):
                        template[k] = {"compress": arr, "strength": 1} if isinstance(cur, dict) else arr
                except Exception:  # noqa: BLE001
                    pass
            if k.endswith("/image_2d/@AXISNAME_indices[axis_j_indices]"):
                template[k] = np.uint64(0)
            if k.endswith("/image_2d/@AXISNAME_indices[axis_i_indices]"):
                template[k] = np.uint64(1)
        for k in list(template.keys()):                     # axes in float64 from scale and offset
            m = re.match(re.escape(g) + r"/(\w+ID\[\w+\])/image_2d/AXISNAME\[axis_([ij])\]$", k)
            if not m:
                continue
            axes = [a for a in o.get("axes") or [] if not a.get("navigate")]
            ax = {"j": axes[0], "i": axes[1]}.get(m.group(2)) if len(axes) == 2 else None
            if ax and ax.get("scale") is not None:
                n = int(ax.get("size") or np.shape(template[k])[0])
                vals = ax.get("offset", 0.0) + ax["scale"] * np.arange(n, dtype=np.float64)
                unit = str(template.get(k + "/@units") or ax.get("units") or "")
                if unit and unit != str(ax.get("units")):
                    try:
                        from pint import UnitRegistry
                        vals = (UnitRegistry().Quantity(vals, str(ax["units"]).replace("µ", "u"))).to(unit).magnitude
                    except Exception:  # noqa: BLE001
                        continue
                template[k] = np.asarray(vals, dtype=np.float64)
        # source of the event
        for k in list(template.keys()):
            mm = re.match(re.escape(g) + r"/(\w+ID\[\w+\])/(image|spectrum)_\w+/real$", k) or \
                re.match(re.escape(g) + r"/(\w+ID\[\w+\])/(image|spectrum)_\w+/intensity$", k)
            if mm:
                src = f"{g}/{mm.group(1)}/PROCESS[process]/input"
                template[f"{src}/file_name"] = os.path.basename(path)
                template[f"{src}/checksum"] = checksum
                template[f"{src}/algorithm"] = "sha256"
                template[f"{src}/type"] = "file"
                template[f"{src}/context"] = ("read with the Velox parser of pynxtools-em; optics, stage and scan "
                                              "settings in SI as stored by Velox (corrected by EMingest), "
                                              "detector, exposure time and binning added")
    notes.append(f"Velox: event metadata of {len(objs)} data set(s) in SI, detector and settings added")
    return notes


# ------------------------------------------------------------------------------------------------ E5
def original_metadata_notes(template, path, checksum, sigs=None, start=None):
    """The vendor metadata of ``path`` as JSON in /ENTRY/noteID[noteN] (one note per file).  ``sigs``: rosettasciio
    signals already read (else read here).  Returns the note number used (or None)."""
    om = []
    if sigs is None:
        objs = velox_objects(path)
        if not objs:
            try:
                from . import formats
                _p, objs = formats.read_signals(path, lazy=True)
            except Exception:  # noqa: BLE001
                objs = []
        sigs = objs
    for s in sigs or []:
        o = s.get("original_metadata") if isinstance(s, dict) else None
        if o:
            title = ((s.get("metadata") or {}).get("General") or {}).get("title") or f"data set {len(om) + 1}"
            om.append({"title": str(title), "original_metadata": o})
    if not om:
        return None
    text = json.dumps(om if len(om) > 1 else om[0]["original_metadata"], default=_json_default, ensure_ascii=False)
    if len(text.encode()) > MAX_NOTE_BYTES:
        text = text[:MAX_NOTE_BYTES] + "…(truncated)"
    n = start or 1 + max([int(m.group(1)) for k in template.keys()
                          for m in [re.search(r"/noteID\[note(\d+)\]", k)] if m] or [0])
    ng = f"{PRE}/noteID[note{n}]"
    template[f"{ng}/type"] = "application/json"
    template[f"{ng}/file_name"] = os.path.basename(path)
    template[f"{ng}/checksum"] = checksum
    template[f"{ng}/algorithm"] = "sha256"
    template[f"{ng}/description"] = ("complete vendor metadata of the source file (rosettasciio original_metadata), "
                                     "kept unchanged; the file itself is identified by the checksum")
    template[f"{ng}/data"] = np.bytes_(text.encode("utf-8"))      # NX_BINARY
    return n


# ------------------------------------------------------------------------------------------------ E4
def _parse_time(s):
    if not s:
        return None
    if isinstance(s, (dt.datetime, dt.date)):
        t = s if isinstance(s, dt.datetime) else dt.datetime.combine(s, dt.time())
    else:
        try:
            t = dt.datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if t.tzinfo is None:
        from .metadata import local_tz
        t = t.replace(tzinfo=local_tz())
    return t


def attribute_sample(template, eln):
    """``eventID/identifier_sample`` for the events acquired within the session (start_time .. end_time of the
    data set).  Returns a short note."""
    s = eln.get("sample") or {}
    ident = str(s.get("identifier_sample") or "").strip()
    e = eln.get("entry") or {}
    t0, t1 = _parse_time(e.get("start_time")), _parse_time(e.get("end_time"))
    if not ident:
        return "events not linked to the sample: the sample has no identifier"
    if not (t0 and t1):
        return "events not linked to the sample: the session has no start and end time"
    linked, outside, unknown = 0, 0, 0
    for ev in _event_ids(template):
        g = f"{PRE}/measurement/eventID[event{ev}]"
        t = _parse_time(template.get(f"{g}/start_time"))
        if t is None:
            unknown += 1
        elif t0 <= t <= t1:
            template[f"{g}/identifier_sample"] = ident
            linked += 1
        else:
            outside += 1
    parts = [f"{linked} event(s) linked to sample {ident}"]
    if outside:
        parts.append(f"{outside} acquired outside the session (not linked)")
    if unknown:
        parts.append(f"{unknown} without acquisition time (not linked)")
    return "; ".join(parts)


# ------------------------------------------------------------------------------------------------ E3
def _norm(v):
    return re.sub(r"\s+", " ", str(v)).strip().lower()


def record_conflicts(template, conflicts):
    """``conflicts``: [(field, value of the data set, value of the file)] -> a text note (the file's values stay)."""
    if not conflicts:
        return None
    n = 1 + max([int(m.group(1)) for k in template.keys() for m in [re.search(r"/noteID\[note(\d+)\]", k)] if m]
                or [0])
    ng = f"{PRE}/noteID[note{n}]"
    template[f"{ng}/type"] = "text/plain"
    template[f"{ng}/file_name"] = "metadata_conflicts.txt"
    template[f"{ng}/description"] = ("values of the data set (eLabFTW / form) that differ from the data file: the "
                                     "file's values are kept in the NeXus fields")
    template[f"{ng}/data"] = np.bytes_("\n".join(f"{f}: data set {a!r} / file {b!r}"
                                                  for f, a, b in conflicts).encode("utf-8"))
    return n


def set_static(template, key, value, conflicts, label=None):
    """Static instrument field from the data set: written if the file has none; a different value of the file is
    kept and the difference recorded."""
    if value in (None, ""):
        return
    cur = template.get(key)
    if cur in (None, ""):
        template[key] = value
    elif _norm(cur) != _norm(value):
        conflicts.append((label or key.split("]/", 1)[-1], value, cur))


def unix_or_iso(md):
    """Acquisition time of a rosettasciio signal (metadata General.date / time / time_zone) as ISO 8601."""
    g = (md or {}).get("General") or {}
    d, t = g.get("date"), g.get("time")
    if not d:
        return ""
    s = f"{d}T{t or '00:00:00'}"
    tt = _parse_time(s)
    if tt is None:
        return ""
    tz = g.get("time_zone")
    if tz and tt.tzinfo is not None and not (t and re.search(r"[+-]\d\d:?\d\d$", str(t))):
        try:
            from zoneinfo import ZoneInfo
            tt = tt.replace(tzinfo=ZoneInfo(str(tz)))
        except Exception:  # noqa: BLE001
            pass
    return tt.isoformat()
