# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""pynxtools reader ``tem`` (``dataconverter --reader tem --nxdl NXem``): NXem from TEM data of any format that
rosettasciio reads, with the metadata of ``eln_data.yaml``.

1. the ``em`` reader of pynxtools-em is used for the ELN file and for all data files it knows (vendor metadata of
   Thermo Fisher / Velox, Gatan, Nion, Bruker, EDAX, Oxford, JEOL, Hitachi, Tescan, Zeiss, MRC + mdoc ...);
2. if it wrote no data (format it does not know, e.g. TIA .ser/.emi, Bruker .bcf, Merlin .mib, blockfile, .hspy,
   DENS, TVIPS, generic TIFF / PNG ...), every signal that rosettasciio reads from the file is written as NXimage /
   NXspectrum of an event (image_2d, image_3d for focal / tilt / time series, image_4d for 4D-STEM, spectrum_0d .. 3d
   for spectra, line scans and spectrum images; other dimensionalities as NXdata);
   Nion Swift exports (``.npy`` + ``.json`` or ``.zip``, :mod:`emingest.nion`) take this path too; their high
   tension, convergence angle and acquisition time are written, and large data are streamed into the file after
   pynxtools has written it (``nion.fill_pending``);
3. the instrument (``/ENTRY/measurement/instrument``: name, location, fabrication, high tension) and the sample
   fields that pynxtools-em does not read (identifier, parent, physical form, description) are added.
"""
from __future__ import annotations

import hashlib
import os
import re

import numpy as np
import yaml
from pynxtools.dataconverter.readers.base.reader import BaseReader

from . import formats, nion, provenance

ENTRY = 1
NOMAD_USER_PREFIX = "nomad:"          # NXuser/facility_user_id of a user registered in the NOMAD (Oasis)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def _unit(u):
    """pint-compatible unit string or None."""
    u = str(u or "").strip()
    if not u or u in ("<undefined>", "t.u.", "a.u.", "px", "pixel", "pixels", "counts", "Counts"):
        return None
    u = u.replace("µ", "u").replace("μ", "u").replace("Å", "angstrom").replace("°", "degree")
    try:
        from pynxtools_em.utils.pint_custom_unit_registry import ureg
        ureg.Unit(u)
        return u
    except Exception:  # noqa: BLE001
        return None


class _Shared(np.ndarray):
    """Array that ``copy.deepcopy`` does not copy: the validation of pynxtools deep-copies the template several
    times, which would multiply the memory needed for the data."""

    def __deepcopy__(self, memo):
        return self

    def __copy__(self):
        return self


def shared(a):
    a = np.asarray(a)
    return a.view(_Shared) if a.ndim else a


def _compressed(a):
    a = shared(a)
    if a.ndim == 0 or a.size < 1024:
        return a
    try:
        from pynxtools.dataconverter.chunk import prioritized_axes_heuristic
        chunks = prioritized_axes_heuristic(a, np.arange(a.ndim))
    except Exception:  # noqa: BLE001
        chunks = True
    return {"compress": a, "chunks": chunks, "strength": 1}


def has_data(template):
    keys = [k for k in template.keys() if "/measurement/eventID[" in k]
    return any(k.endswith(("/real", "/intensity", "/complex", "/data")) or "/DATA[" in k for k in keys)


def _layout(nav, sig, energy):
    """(group, signal field, axis names in array order) or None for generic NXdata."""
    if sig == 1 and energy:
        names = {0: [], 1: ["axis_i"], 2: ["axis_j", "axis_i"], 3: ["axis_k", "axis_j", "axis_i"]}.get(nav)
        if names is None:
            return None
        return ("spectrumID[spectrum1]", f"spectrum_{nav}d", "intensity", names + ["axis_energy"])
    if sig == 1 and nav == 0:
        return ("imageID[image1]", "image_1d", "real", ["axis_i"])
    if sig == 2:
        names = {0: ["axis_j", "axis_i"], 1: ["axis_k", "axis_j", "axis_i"],
                 2: ["axis_m", "axis_k", "axis_j", "axis_i"]}.get(nav)
        if names is None:
            return None
        return ("imageID[image1]", f"image_{nav + 2}d", "real", names)
    return None


def write_signal(template, signal, event, source, checksum, kind="", plugin="", detector="", fallback=""):
    """One rosettasciio signal -> NXem event (see module docstring).  Returns the target group."""
    data = signal["data"]
    stream = data is None and signal.get("source") and signal.get("shape")    # large Nion export: written later
    ev_time = provenance.unix_or_iso(signal.get("metadata"))   # acquisition time of the file (E4)
    if ev_time and not template.get(f"/ENTRY[entry{ENTRY}]/measurement/eventID[event{event}]/start_time"):
        template[f"/ENTRY[entry{ENTRY}]/measurement/eventID[event{event}]/start_time"] = ev_time
    if stream:       # full shape for the validation, no memory (convert_in_process writes a tiny dataset)
        data = shared(np.broadcast_to(np.zeros((), dtype=np.dtype(signal["dtype"])), tuple(signal["shape"])))
    else:
        if hasattr(data, "compute"):
            data = data.compute()
        data = np.asarray(data)
        if signal.get("original_metadata") is not None and "summary" in signal:          # Nion: lossless type
            t = nion.lossless_dtype(data)
            if t != data.dtype:
                data = data.astype(t)
    shape = tuple(signal["shape"]) if stream else data.shape
    axes = list(signal.get("axes") or [])
    if len(axes) != data.ndim or any(int(a.get("size", -1)) != n for a, n in zip(axes, shape)):
        axes = [{"name": f"dim_{i}", "size": n, "scale": 1.0, "offset": 0.0, "units": "", "navigate": i < data.ndim - 2}
                for i, n in enumerate(shape)]
    nav = sum(1 for a in axes if a.get("navigate"))
    sig = data.ndim - nav
    energy = sig == 1 and formats._unit_class(axes[-1].get("units")) in ("energy",) or (
        sig == 1 and "eels" in str(((signal.get("metadata") or {}).get("Signal") or {}).get("signal_type", "")).lower())
    # navigation axes first (rosettasciio gives them in array order; make sure the signal axes are last)
    order = [i for i, a in enumerate(axes) if a.get("navigate")] + [i for i, a in enumerate(axes)
                                                                    if not a.get("navigate")]
    if order != list(range(data.ndim)):
        if stream:
            raise ValueError("streamed data must have the navigation axes first")
        data = np.transpose(data, order)
        axes = [axes[i] for i in order]
    md = signal.get("metadata") or {}
    title = str((md.get("General") or {}).get("title") or os.path.basename(source))
    prfx = f"/ENTRY[entry{ENTRY}]/measurement/eventID[event{event}]"
    lay = _layout(nav, sig, energy)
    if lay is None:
        grp = f"{prfx}/DATA[data1]"
        names = [f"axis_{c}" for c in "ijkmnopq"[: data.ndim]][::-1]
        sigf = "data"
        src_grp = grp
    else:
        sub, nxname, sigf, names = lay
        if np.iscomplexobj(data):
            sigf = "complex" if sigf == "real" else sigf
        src_grp = f"{prfx}/{sub}"
        grp = f"{src_grp}/{nxname}"
    template[f"{src_grp}/PROCESS[process]/input/file_name"] = os.path.basename(source)
    template[f"{src_grp}/PROCESS[process]/input/checksum"] = checksum
    template[f"{src_grp}/PROCESS[process]/input/algorithm"] = "sha256"
    template[f"{src_grp}/PROCESS[process]/input/type"] = "file"
    ctx = f"read with rosettasciio ({plugin})" if plugin else "read with rosettasciio"
    if fallback:                                       # make the reduced metadata explicit (validation report E1)
        ctx += (f"; generic reader instead of a vendor parser ({fallback}): only data, axes and calibration are "
                f"mapped, acquisition settings stay in the original file")
    if signal.get("ome"):
        ctx += ", calibrated from the OME header"
    if signal.get("colour"):
        ctx += f"; {signal['colour']}"
    if signal.get("calibration"):
        ctx += f"; {signal['calibration']}"
    template[f"{src_grp}/PROCESS[process]/input/context"] = ctx
    # required by NXem: the detector of the form, else "unknown"
    template[f"{src_grp}/PROCESS[process]/detector_identifier"] = detector or "unknown"
    template[f"{grp}/title"] = f"{title}" + (f" ({kind})" if kind else "")
    template[f"{grp}/@signal"] = sigf
    if stream:
        template[f"{grp}/{sigf}"] = data
        nion.PENDING.append((f"{grp}/{sigf}", signal["source"]))
    else:
        template[f"{grp}/{sigf}"] = _compressed(data)
    template[f"{grp}/{sigf}/@long_name"] = "Intensity" if sigf != "complex" else "Complex amplitude"
    template[f"{grp}/@axes"] = list(names)
    for idx, (nm, a) in enumerate(zip(names, axes)):
        n = shape[idx]
        vals = np.asarray(float(a.get("offset") or 0.0) + np.arange(n) * float(a.get("scale") or 1.0),
                          dtype=np.float64)
        key = f"{grp}/AXISNAME[{nm}]"
        template[f"{grp}/@AXISNAME_indices[{nm}_indices]"] = np.uint32(idx)
        template[key] = shared(vals)
        u = _unit(a.get("units"))
        if u:
            template[f"{key}/@units"] = u
        label = str(a.get("name") or "").strip() or nm.replace("axis_", "")
        template[f"{key}/@long_name"] = f"{label}" + (f" ({u})" if u else "")
    return grp


_DATA_GROUP = re.compile(
    r"^(/ENTRY\[entry(\d+)\]/measurement/eventID\[event(\d+)\]/(?:(imageID|spectrumID)\[(?:image|spectrum)(\d+)\]/"
    r"(?:image|spectrum|stack)_\dd|DATA\[data(\d+)\]))/")
_SIGNALS = ("real", "complex", "intensity", "magnitude", "data")


def set_default_plot(template, entry=ENTRY):
    """``@default`` chain (root -> entry -> measurement -> event -> image / spectrum -> NXdata) to the first data set
    of the file: the image, diffraction pattern, spectrum, series, 4D-STEM data or spectrum image of the first event
    (lowest event number; in an event images before spectra).  Replaces the choice of pynxtools-em, which prefers
    spectra over images and does not know 4D data.  Returns the NXdata path or None."""
    cands = {}
    for k in template.keys():
        m = _DATA_GROUP.match(k)
        if not m or int(m.group(2)) != entry:
            continue
        grp = m.group(1)
        if grp in cands:
            continue
        has = f"{grp}/@signal" in template or any(f"{grp}/{s}" in template for s in _SIGNALS)
        if has:
            sub = int(m.group(5) or m.group(6) or 0)
            cands[grp] = (int(m.group(3)), 0 if m.group(4) == "imageID" else 1 if m.group(4) else 2, sub, grp)
    if not cands:
        return None
    grp = min(cands.values())[3]
    for k in [k for k in template.keys() if k.endswith("/@default") or k == "/@default"]:
        del template[k]
    trg = "/"
    for part in grp.strip("/").split("/"):
        m = re.match(r"^[^\[]*\[([^\]]+)\]$", part)
        template[f"{trg}@default"] = m.group(1) if m else part
        trg += f"{part}/"
    return grp


def _id_type(v):
    lv = v.lower()
    if lv.startswith(("10.", "doi:", "https://doi.org/")):
        return "DOI"
    if lv.startswith(("http://", "https://")):
        return "URL"
    if lv.startswith("elabftw:"):
        return "elabFTW"
    if re.match(r"^\d{8}-[0-9a-f]{8,}$", lv):
        return "eLabFTW elabid"
    return "local"


def add_extra_metadata(template, eln):
    """Instrument and sample keys of eln_data.yaml that pynxtools-em does not read.  Values of the file win over
    those of the data set; returns the differences [(field, data set, file)] (also written as a note)."""
    ins = eln.get("instrument") or {}
    base = f"/ENTRY[entry{ENTRY}]/measurement/instrument"
    conflicts = []
    put = lambda k, v, lbl=None: provenance.set_static(template, k, v, conflicts, lbl)  # noqa: E731
    # identity of the instrument from the data set; a value the file reports itself is kept (conflicts noted)
    put(f"{base}/name", str(ins.get("name") or "") or None, "instrument name")
    for k in ("location", "type"):
        put(f"{base}/{k}", str(ins.get(k) or "") or None, f"instrument {k}")
    if ins.get("emitter_type"):
        put(f"{base}/ebeam_column/electron_source/emitter_type", str(ins["emitter_type"]), "emitter type")
        put(f"{base}/ebeam_column/electron_source/probe", "electron")
    for k in ("vendor", "model", "serial_number"):
        put(f"{base}/fabrication/{k}", str(ins.get(k) or "") or None, f"instrument {k}")
    if ins.get("identifier"):
        template[f"{base}/identifierNAME[identifier_instrument]"] = str(ins["identifier"])
        template[f"{base}/identifierNAME[identifier_instrument]/@type"] = _id_type(str(ins["identifier"]))
    # nominal settings of the session: static level only, never into the events (those come from the file)
    v = ins.get("voltage")
    if isinstance(v, dict) and v.get("value") is not None:
        k = f"{base}/ebeam_column/electron_source/voltage"
        if template.get(k) is None:
            template[k] = float(v["value"])
            template[k + "/@units"] = str(v.get("unit") or "kV")
    if ins.get("operation_mode"):
        put(f"{base}/ebeam_column/operation_mode", str(ins["operation_mode"]), "operation mode")
    e = eln.get("entry") or {}
    if e.get("identifier_experiment") and not template.get(f"/ENTRY[entry{ENTRY}]/identifier_experiment"):
        template[f"/ENTRY[entry{ENTRY}]/identifier_experiment"] = str(e["identifier_experiment"])
        template[f"/ENTRY[entry{ENTRY}]/identifier_experiment/@type"] = _id_type(str(e["identifier_experiment"]))
    s = eln.get("sample") or {}
    sb = f"/ENTRY[entry{ENTRY}]/sampleID[sample]"
    for k in ("identifier_sample", "identifier_parent", "physical_form", "description"):
        if s.get(k):
            template[f"{sb}/{k}"] = str(s[k])
            if k.startswith("identifier"):
                template[f"{sb}/{k}/@type"] = _id_type(str(s[k]))
    if s.get("identifier_owner"):
        template[f"{sb}/identifierNAME[identifier_owner]"] = str(s["identifier_owner"])
        template[f"{sb}/identifierNAME[identifier_owner]/@type"] = "sample owner identifier"
    for i, c in enumerate(s.get("components") or [], start=1):
        if not isinstance(c, dict) or not c.get("name"):
            continue
        cg = f"{sb}/SAMPLE_COMPONENT[component{i}]"
        template[f"{cg}/name"] = str(c["name"])
        if c.get("chemical_formula"):
            template[f"{cg}/chemical_formula"] = str(c["chemical_formula"]).replace(" ", "")
        if c.get("space_group"):
            template[f"{cg}/space_group"] = str(c["space_group"])
    if s.get("atom_types") and not template.get(f"{sb}/atom_types"):
        template[f"{sb}/atom_types"] = str(s["atom_types"])
    # users: the ORCID into the NXuser field ORCID and the NOMAD user ID into facility_user_id -- not as
    # identifierNAME, from which NOMAD (pynxtools) makes a separate "identifier" entry for every user
    for k in list(template.keys()):                     # pynxtools-em: ORCID as undocumented "identifier" (DOI)
        if "/userID[" in k and (k.endswith("/identifier") or k.endswith("/identifier/@type")):
            del template[k]
    i = 0
    for u in eln.get("user") or []:
        if not isinstance(u, dict) or not u:
            continue
        i += 1                                          # numbering of pynxtools-em: non-empty user records
        ug = f"/ENTRY[entry{ENTRY}]/userID[user{i}]"
        m = re.search(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", str(u.get("orcid") or ""))
        if m:
            template[f"{ug}/ORCID"] = f"https://orcid.org/{m.group(0)}"
        if u.get("nomad_user_id"):
            template[f"{ug}/facility_user_id"] = f"{NOMAD_USER_PREFIX}{u['nomad_user_id']}"
        if not template.get(f"{ug}/name") and u.get("name"):
            template[f"{ug}/name"] = str(u["name"])
    if ins and not template.get(f"{base}/name"):
        template[f"{base}/name"] = str(ins.get("model") or ins.get("vendor") or "electron microscope")
    provenance.record_conflicts(template, conflicts)
    return conflicts


def file_eln(eln_path, data):
    """``eln_data.yaml`` for this group of files: if a data file has its own acquisition metadata (OME-TIFF header),
    they replace those of the data set (start time, sample name, microscope; see
    :func:`emingest.metadata.file_overrides`).  Returns (path to use, temporary file to delete or None)."""
    from . import metadata as md
    from . import ome
    hints = {}
    for f in data:
        hints = ome.hints(ome.read(f))
        if hints:
            break
    if not hints:
        return eln_path, None
    with open(eln_path, encoding="utf-8") as fh:
        eln = yaml.safe_load(fh) or {}
    new, done = md.file_overrides(eln, hints)
    if not done:
        return eln_path, None
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".eln_data.yaml", prefix="file_")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        yaml.safe_dump(new, fh, sort_keys=False, allow_unicode=True)
    print(f"tem reader: metadata of {os.path.basename(data[0])} replace the data set's: {', '.join(done)}")
    return path, path


class TEMReader(BaseReader):
    """See module docstring."""

    supported_nxdls = ["NXem"]

    def read(self, template=None, file_paths=(), objects=None):
        files = tuple(str(f) for f in file_paths or ())
        elns = [f for f in files if f.lower().endswith(("eln_data.yaml", "eln_data.yml"))]
        data = [f for f in files if f not in elns and not f.lower().endswith((".yaml", ".yml"))]
        em_data = [f for f in data if formats.pynxtools_em_accepts(f)]
        tmp_eln = None
        if elns:                                        # metadata of the file itself (OME header) win
            elns[0], tmp_eln = file_eln(elns[0], data)
        try:
            return self._read(template, elns, data, em_data)
        finally:
            if tmp_eln and os.path.isfile(tmp_eln):
                os.remove(tmp_eln)

    def _read(self, template, elns, data, em_data):
        from pynxtools_em.reader import EMReader

        out = None
        why = ""
        if not em_data:
            why = "no pynxtools-em parser for this file type"
        elif len(em_data) != len(data):
            why = "data files of different types in one group"
        elif any(nion.is_nion(f) for f in data):
            why = "Nion Swift data (read by EMingest)"
        elif any(formats.prefer_generic(f) for f in data):
            why = next(formats.prefer_generic(f) for f in data if formats.prefer_generic(f))
        else:
            try:
                out = EMReader().read(template=template, file_paths=tuple(em_data + elns[:1]))
            except Exception as e:  # noqa: BLE001  -- vendor parser failed: generic path below
                why = f"pynxtools-em failed: {type(e).__name__}: {e}"[:300]
                out = None
            # NB: pynxtools' Template keeps its entries in sub-dicts: len(template) == 0 even when it is filled,
            # so it must never be tested with "not out" (that silently dropped every native read before 0.6.0)
            if out is not None and not has_data(out):
                why = "pynxtools-em found no data in the file"
                out = None
        if out is not None:
            print("tem reader: route=native reader=pynxtools-em")
            for f in em_data:
                chk = _sha256(f)
                for n in provenance.velox_event_metadata(out, f, chk):
                    print(f"tem reader: {n}")
                provenance.original_metadata_notes(out, f, chk)
        else:
            print(f"tem reader: route=fallback reader=rosettasciio reason={why}")
            template.clear()
            out = EMReader().read(template=template, file_paths=tuple(elns[:1])) if elns else template
            if out is None:
                out = template
            event = 1
            detector = ""
            if elns:
                with open(elns[0], encoding="utf-8") as fh:
                    dets = ((yaml.safe_load(fh) or {}).get("instrument") or {}).get("detectors") or []
                # the instrument's detector only if it has just one (several: which one was used is unknown)
                detector = str(dets[0]) if len(dets) == 1 else ""
            for f in data:
                if formats.is_sidecar(f):
                    continue
                try:
                    _fmt, sigs = formats.read_signals(f, lazy=nion.is_nion(f))   # Nion: large data streamed
                except Exception as e:  # noqa: BLE001
                    print(f"tem reader: rosettasciio cannot read {f}: {e}")
                    continue
                chk = _sha256(f)
                if _fmt != nion.FORMAT:
                    provenance.original_metadata_notes(out, f, chk, sigs=sigs)
                if _fmt == nion.FORMAT:
                    nion.nx_metadata(out, sigs[0]["summary"], ENTRY, event)
                    detector = detector or str(sigs[0]["summary"].get("detector") or "")
                for s in sigs:
                    write_signal(out, s, event, f, chk, kind=formats.classify(s, os.path.splitext(f)[1].lower(),
                                                                              os.path.basename(f)),
                                 plugin=_fmt, detector=detector,
                                 fallback=why if formats.pynxtools_em_accepts(f) and not
                                 formats.prefer_generic(f) else "")
                    event += 1
            if data and event == 1:
                raise ValueError("no data could be read from " + ", ".join(os.path.basename(f) for f in data))
        if elns:
            with open(elns[0], encoding="utf-8") as f:
                eln = yaml.safe_load(f) or {}
            for c in add_extra_metadata(out, eln):
                print(f"tem reader: conflict {c[0]}: data set {c[1]!r}, file {c[2]!r} (file kept)")
            print(f"tem reader: {provenance.attribute_sample(out, eln)}")
        if not set_default_plot(out):
            print("tem reader: no default plot")
        return out


READER = TEMReader
