# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""File naming convention and README files (CRC 1772 "File Naming Convention" worksheet V02, after K. Briney,
https://doi.org/10.7907/894q-zr22) -- used for all data sets, not only those of the CRC.

File names::

    {PROJ}_{NAMEABR}_{EXP}_{SAMPLE}_{MEAS}_{YYYYMMDD}_{###}[_{version}].{ext}
    e.g.  A01_CK_TEM_BTOonSTO_Img_20261120_003.dm4   (and A01_CK_TEM_BTOonSTO_Img_20261120_003.nxs)

* fields only of letters, digits and dashes, separated by underscores; ideally at most 50 characters;
* PROJ project code (e.g. A01), NAMEABR initials of the data creator, EXP technique (TEM, STEM, SEM, FIB),
  SAMPLE sample code, MEAS measurement (Img, HRTEM, Diff, EELS, EDX, 4D, ...), date of acquisition (ISO 8601),
  sequence number within the same prefix, optional version / processing stage;
* the data file and its NXem file share the name (only the extension differs); sidecar files (``.emi`` of a
  ``.ser``, ``.json`` of a Nion ``.npy``, ``.mdoc`` of a ``.mrc``) are renamed with their data file;
* session folder: ``{PROJ}_{NAMEABR}_{EXP}_{SAMPLE}_{YYYYMMDD}``, in a top folder ``EM``.

:func:`readme` writes the README.md of a folder after the worksheet's template (overview, naming convention with
every code used and its meaning, contents, experiment summary and provenance, measurement table with the
original file names).  The codes (experiments, measurements, versions, projects, sample codes) can be extended in
the knowledge base of the chatbot (``naming:`` in a YAML file, see emingest/assistant_kb/knowledge.yaml).
"""
from __future__ import annotations

import datetime as dt
import os
import re

from . import metadata as md
from . import richtext

PATTERN = "{PROJ}_{NAMEABR}_{EXP}_{SAMPLE}_{MEAS}_{YYYYMMDD}_{###}_{version}.{ext}"
FOLDER_PATTERN = "{PROJ}_{NAMEABR}_{EXP}_{SAMPLE}_{YYYYMMDD}"
TOP_FOLDER = "EM"
MAX_LEN = 50
SAMPLE_MAX = 12

EXPERIMENTS = {"TEM": "Transmission Electron Microscopy", "STEM": "Scanning Transmission Electron Microscopy",
               "SEM": "Scanning Electron Microscopy", "FIB": "Focused Ion Beam microscopy",
               "EM": "Electron Microscopy"}
# file kind (emingest.formats.KINDS) -> measurement code
MEASUREMENTS = {"image": "Img", "diffraction pattern": "Diff", "spectrum": "Sp", "image series": "ImgSer",
                "focal series": "FS", "tilt series": "TS", "diffraction series": "DiffSer", "4D-STEM": "4D",
                "spectrum image": "SI", "line scan": "LS", "hologram": "Holo", "other": "Data"}
MEAS_MEANING = {"Img": "Image", "HRTEM": "High-Resolution TEM imaging", "Diff": "Diffraction pattern",
                "SAED": "Selected area electron diffraction", "Sp": "Spectrum", "EELS": "Electron energy-loss spectrum",
                "EDX": "Energy-dispersive X-ray spectrum", "ImgSer": "Image series", "FS": "Focal series",
                "TS": "Tilt series", "DiffSer": "Diffraction series", "4D": "4D-STEM data set",
                "SI": "Spectrum image", "EELS-SI": "EELS spectrum image", "EDX-SI": "EDX spectrum image",
                "LS": "Line scan", "EELS-LS": "EELS line scan", "EDX-LS": "EDX line scan", "Holo": "Hologram",
                "Ptyc": "Ptychography", "Data": "Other data"}
VERSIONS = {"": "raw data as recorded (no version field)", "BG": "Background subtraction",
            "FT": "Fourier filtering", "PSD": "Particle size distribution", "COMP": "Composition of the sample from EDX",
            "ES": "Energy spectrum after background subtraction of EELS data", "DA": "Diffraction analysis"}
EXTENSIONS = {".nxs": "NeXus / HDF5 file (NXem application definition) made by EMingest -- open format",
              ".dm3": "Gatan DigitalMicrograph (proprietary; readable with rosettasciio, Fiji)",
              ".dm4": "Gatan DigitalMicrograph (proprietary; readable with rosettasciio, Fiji)",
              ".emd": "Velox / Berkeley EMD (HDF5)", ".ser": "FEI TIA series (with .emi)", ".emi": "FEI TIA metadata",
              ".tif": "TIFF image", ".tiff": "TIFF image", ".mrc": "MRC (open format)", ".mdoc": "SerialEM metadata",
              ".msa": "EMSA/MSA spectrum (open format)", ".npy": "NumPy array (Nion Swift export)",
              ".json": "JSON metadata", ".zip": "ZIP archive", ".bcf": "Bruker spectrum image (proprietary)",
              ".h5": "HDF5", ".hspy": "HyperSpy HDF5", ".mib": "Merlin/Quantum Detectors data",
              ".png": "PNG image", ".jpg": "JPEG image", ".txt": "text"}


def clean(s, maxlen=None):
    """A field of the file name: letters, digits and dashes only."""
    s = re.sub(r"[^A-Za-z0-9-]+", "-", str(s or "")).strip("-")
    s = re.sub(r"-{2,}", "-", s)
    return s[:maxlen].strip("-") if maxlen else s


def ymd(value):
    t = md.to_iso(value) if value else ""
    if not t:
        return ""
    try:
        return dt.datetime.fromisoformat(t).strftime("%Y%m%d")
    except ValueError:
        return re.sub(r"\D", "", t)[:8]


# ------------------------------------------------------------------------------------------------ codes
def operator(meta):
    users = [u for u in meta.get("users") or [] if u.get("name")]
    ops = [u for u in users if "operat" in str(u.get("role") or "").lower()]
    return (ops or users or [{}])[0]


def default_codes(meta, kb_naming=None):
    """Suggested codes of the fields that are the same for the whole data set."""
    kbn = kb_naming or {}
    p, s, ins = (meta.get(k) or {} for k in ("project", "sample", "instrument"))
    proj = clean(p.get("code") or "")
    if not proj:
        for code, name in (kbn.get("projects") or {}).items():
            if name and p.get("name") and str(name).lower() in str(p["name"]).lower():
                proj = clean(code)
    u = operator(meta)
    nameabr = clean(u.get("abbreviation") or md.initials(u.get("name") or "")) if u else ""
    typ = str(ins.get("type") or "").lower()
    exp = {"tem": "TEM", "sem": "SEM", "fib": "FIB"}.get(typ, "")
    if not exp:
        caps = str(ins.get("capabilities") or "") + " " + str(ins.get("name") or "") + " " + str(ins.get("model") or "")
        exp = "SEM" if re.search(r"\bSEM\b|gemini|sigma|auriga|nvision|crossbeam", caps, re.I) else "TEM"
    return {"proj": proj or "PRJ", "nameabr": nameabr or "XX", "exp": exp, "sample": sample_code(meta, kbn),
            "version": ""}


def sample_code(meta, kb_naming=None):
    """Short sample code: the given code, a known abbreviation, the formula, the components or the name."""
    s = meta.get("sample") or {}
    if s.get("short_name"):
        return clean(s["short_name"], SAMPLE_MAX)
    codes = {re.sub(r"\(s\)$", "", str(v).strip()).lower(): k
             for k, v in ((kb_naming or {}).get("samples") or {}).items()}
    nm = str(s.get("name") or "")
    if nm.lower() in codes:
        return clean(codes[nm.lower()], SAMPLE_MAX)
    abbreviated = False
    if codes:                                    # known abbreviations of words: graphene -> G, carbon nanotubes -> CNT
        for meaning in sorted(codes, key=len, reverse=True):
            new = re.sub(r"(?i)\b" + re.escape(meaning) + r"s?\b", codes[meaning], nm)
            abbreviated |= new != nm
            nm = new
    comps = [c for c in s.get("components") or [] if isinstance(c, dict)]
    if comps and all(c.get("chemical_formula") for c in comps):
        f = [str(c["chemical_formula"]).replace(" ", "") for c in comps]
        cand = "on".join(f) if len(f) == 2 else "-".join(f)          # film on substrate: BaTiO3onSrTiO3
        if len(clean(cand)) <= SAMPLE_MAX:
            return clean(cand)
    if s.get("chemical_formula") and len(clean(s["chemical_formula"])) <= SAMPLE_MAX:
        return clean(s["chemical_formula"])
    words = re.findall(r"[A-Za-z0-9]+", nm)
    if not abbreviated and s.get("identifier_sample") and len(clean(s["identifier_sample"])) <= SAMPLE_MAX:
        return clean(s["identifier_sample"])
    generic = {"lamella", "sample", "specimen", "the", "a", "an", "of", "piece", "section", "sections", "grid"}
    small = {"on", "in", "with", "and"}

    def join(ws):
        return "".join(w if (w.lower() in small or any(ch.isupper() or ch.isdigit() for ch in w)) and
                       w.lower() not in generic else w[:1].upper() + w[1:] for w in ws)
    cand = join(words)
    if len(cand) > SAMPLE_MAX:
        cand = join([w for w in words if w.lower() not in generic]) or cand
    cand = "".join(w.lower() if w.lower() in small else w for w in [cand])
    return clean(cand, SAMPLE_MAX) or "Sample"


def meas_code(info, kb_naming=None):
    kind = info.get("kind_user") or info.get("kind") or "other"
    m = dict(MEASUREMENTS, **((kb_naming or {}).get("measurement_codes") or {}))
    code = m.get(kind, "Data")
    st = str(info.get("signal_type") or "").upper()
    spec = "EELS" if "EELS" in st else "EDX" if ("EDS" in st or "EDX" in st) else ""
    if spec and kind == "spectrum":
        code = spec
    elif spec and kind in ("spectrum image", "line scan"):
        code = f"{spec}-{code}"
    return clean(code)


def exp_code(info, codes):
    kind = info.get("kind_user") or info.get("kind") or ""
    if codes.get("exp") == "TEM" and kind in ("4D-STEM", "spectrum image", "line scan"):
        return "STEM"
    mode = str((info.get("metadata") or {}).get("mode") or "")
    if codes.get("exp") == "TEM" and re.search(r"\bSTEM\b", mode):
        return "STEM"
    return clean(codes.get("exp") or "EM")


# ------------------------------------------------------------------------------------------------ names
def _primary_and_members(infos):
    """Groups of files that are renamed together: [(primary info, [member infos])] (sidecars with their data)."""
    from .formats import group_files
    by_path = {i["path"]: i for i in infos}
    out = []
    for g in group_files(list(by_path)):
        out.append((by_path[g[0]], [by_path[p] for p in g if p in by_path]))
    grouped = {p for _pr, mem in out for p in (m["path"] for m in mem)}
    for i in infos:                                    # files group_files leaves out (e.g. metadata files)
        if i["path"] not in grouped:
            out.append((i, [i]))
    return out


def _common_stem(names):
    stems = [os.path.splitext(n)[0] if not n.lower().endswith(".mrc.mdoc") else n[:-9] for n in names]
    pre = os.path.commonprefix(stems)
    return pre


def plan(infos, meta, codes=None, kb_naming=None, session_date=None):
    """New names of the files: [dict(path, original, name, primary, fields)] in the order of acquisition.
    ``infos``: emingest.formats.inspect_file results (with kind / kind_user)."""
    codes = dict(default_codes(meta, kb_naming), **{k: v for k, v in (codes or {}).items() if v not in (None, "")})
    day0 = ymd(session_date or (meta.get("entry") or {}).get("start_time")) or dt.date.today().strftime("%Y%m%d")
    groups = _primary_and_members(infos)
    rows = []
    for prim, mem in groups:
        date = ymd((prim.get("metadata") or {}).get("date")) or day0
        f = {"PROJ": clean(codes["proj"]), "NAMEABR": clean(codes["nameabr"]), "EXP": exp_code(prim, codes),
             "SAMPLE": clean(codes["sample"], SAMPLE_MAX), "MEAS": meas_code(prim, kb_naming), "YYYYMMDD": date}
        rows.append((prim, mem, f, (prim.get("metadata") or {}).get("date") or "", prim["name"]))
    rows.sort(key=lambda r: (str(r[3]), r[4].lower()))
    seq, out = {}, []
    version = clean(codes.get("version") or "")
    for prim, mem, f, _t, _n in rows:
        key = tuple(f.values())
        seq[key] = seq.get(key, 0) + 1
        f["###"] = f"{seq[key]:03d}"
        stem = "_".join([f["PROJ"], f["NAMEABR"], f["EXP"], f["SAMPLE"], f["MEAS"], f["YYYYMMDD"], f["###"]] +
                        ([version] if version else []))
        common = _common_stem([m["name"].split("/")[-1] for m in mem])
        for m in mem:
            sub, _sl, n = m["name"].rpartition("/")             # files in subfolders keep their subfolder
            rest = n[len(common):] if common and n.startswith(common) else os.path.splitext(n)[1]
            new = stem + rest
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", new):          # e.g. a space in a sidecar's own suffix
                new = stem + "".join(os.path.splitext(n)[1:]).lower()
            if sub:
                new = f"{sub}/{new}"
            out.append({"path": m["path"], "original": n, "name": new, "primary": m is prim, "fields": dict(f),
                        "kind": prim.get("kind_user") or prim.get("kind"), "date": (prim.get("metadata") or {}).get(
                            "date"), "format": m.get("format"), "shape": m.get("shape"), "size": m.get("size")})
    return out


def folder_name(meta, codes=None, kb_naming=None, rows=None):
    """Session folder ``{PROJ}_{NAMEABR}_{EXP}_{SAMPLE}_{YYYYMMDD}``: the date of the session, else of the first
    acquisition (``rows`` of :func:`plan`), else today."""
    c = dict(default_codes(meta, kb_naming), **{k: v for k, v in (codes or {}).items() if v not in (None, "")})
    first = min((r["fields"]["YYYYMMDD"] for r in rows or [] if r.get("date")), default="")
    day = ymd((meta.get("entry") or {}).get("start_time")) or first or dt.date.today().strftime("%Y%m%d")
    exp = clean(c["exp"])
    return "_".join([clean(c["proj"]), clean(c["nameabr"]), exp, clean(c["sample"], SAMPLE_MAX), day])


def problems(rows):
    """Warnings about the names: too long, duplicates."""
    out = []
    seen = {}
    for r in rows:
        if len(r["name"]) > MAX_LEN:
            out.append(f"{r['name']}: {len(r['name'])} characters (ideally at most {MAX_LEN})")
        if r["name"].lower() in seen:
            out.append(f"{r['name']}: twice")
        seen[r["name"].lower()] = 1
    return out


# ------------------------------------------------------------------------------------------------ README
def _li(code, meaning):
    return f"  - {code} = {meaning}"


def readme(meta, rows, folder, codes=None, kb_naming=None, originals="", generator="EMingest", nxs=True,
           kind="session"):
    """README.md of a data-set folder (``kind="session"``) or of its folder of original data
    (``kind="originals"``) after the worksheet's template."""
    kbn = kb_naming or {}
    c = dict(default_codes(meta, kbn), **{k: v for k, v in (codes or {}).items() if v not in (None, "")})
    e, p, s, ins = (meta.get(k) or {} for k in ("entry", "project", "sample", "instrument"))
    op = operator(meta)
    today = dt.date.today().isoformat()
    exp_meaning = dict(EXPERIMENTS, **(kbn.get("experiments") or {}))
    meas_meaning = dict(MEAS_MEANING, **(kbn.get("measurements") or {}))
    ver_meaning = dict(VERSIONS, **(kbn.get("versions") or {}))
    proj_meaning = (kbn.get("projects") or {}).get(c["proj"]) or p.get("name") or "project"
    prim = [r for r in rows if r["primary"]]
    exps = sorted({r["fields"]["EXP"] for r in prim}) or [c["exp"]]
    meas = sorted({r["fields"]["MEAS"] for r in prim})
    exts = sorted({os.path.splitext(r["name"])[1].lower() for r in rows if os.path.splitext(r["name"])[1]} |
                  ({".nxs"} if nxs and kind == "session" else set()))
    comp = s.get("chemical_formula") or "; ".join(
        f"{x.get('name')}: {x.get('chemical_formula')}" for x in s.get("components") or [] if isinstance(x, dict)) \
        or s.get("atom_types") or ""
    sname = s.get("name") or "the specimen"
    fname = folder.rstrip("/").split("/")[-1]
    L = ["# README", "", f"Version {today}  ", f"Author: {op.get('name') or 'unknown'} "
         f"(generated by {generator}; please extend it and keep it up to date)", ""]
    L += ["## Overview", ""]
    if kind == "originals":
        L += [f"- This folder holds the **original data files** of the data set in `../` as recorded by the "
              f"microscope, renamed after the file naming convention below. The original names are listed in the "
              f"table at the end; the NeXus (NXem) files made from them are in the parent folder.", ""]
    else:
        L += [f"- File naming convention in this folder is for files from electron microscopy "
              f"({', '.join(exp_meaning.get(x, x) for x in exps)}) of {sname}.",
              f"- Short description: {richtext.to_text(e.get('experiment_description') or '').strip() or e.get('experiment_alias') or 'see the NOMAD entry of this data set'}",
              f"- Folder name: `{fname}` = `{FOLDER_PATTERN}` (project, data creator, experiment, sample, date of "
              f"the session)", ""]
    L += ["## File naming convention", "",
          "Every data file in this folder follows this file naming convention (only letters, digits and dashes "
          "in a field; fields separated by underscores):", "",
          f"`{PATTERN}`", "",
          f"- {{PROJ}} = Project attribution", _li(c["proj"], proj_meaning),
          f"- {{NAMEABR}} = Name abbreviation of data creator", _li(c["nameabr"], op.get("name") or "data creator"),
          "- {EXP} = Type of experiment"] + [_li(x, exp_meaning.get(x, x)) for x in exps]
    smean = ", ".join(x for x in (sname, f"ID {s['identifier_sample']}" if s.get("identifier_sample") else "", comp)
                      if x)
    L += ["- {SAMPLE} = Sample ID or description", _li(clean(c["sample"], SAMPLE_MAX), smean)]
    for code, meaning in (kbn.get("samples") or {}).items():
        if code != c["sample"] and code in str(c["sample"]):
            L.append(_li(code, meaning))
    L += ["- {MEAS} = Measurement"] + [_li(x, meas_meaning.get(x, x)) for x in meas]
    L += ["- {YYYYMMDD} = Date of acquisition according to ISO 8601 (from the file; else the date of the session)",
          "- {###} = Sequence number (in the order of acquisition, per prefix)",
          "- {version} = Version or processing stage"]
    vers = sorted({r["name"].rsplit(".", 1)[0].split("_")[7] for r in prim if len(r["name"].split("_")) > 8}) or [""]
    L += [_li(v or "(none)", ver_meaning.get(v, v)) for v in vers]
    L += ["- {ext} = File format extension"] + [_li(x, EXTENSIONS.get(x, x.lstrip(".") + " file")) for x in exts]
    L += [""]
    L += ["## Dataset contents", ""]
    if kind == "session":
        L += [f"- `{originals}/`: raw EM data files in the format of the microscope software (see {{ext}})"
              if originals else "- raw EM data files: in their NOMAD project (not in this folder)",
              "- `*.nxs`: NeXus / HDF5 files (NXem) made from each raw data file, with the same name -- open "
              "format, readable with h5py, H5Web, NOMAD; they contain the data, calibrated axes, the "
              "acquisition metadata and the complete vendor metadata",
              "- `*.archive.yaml`: NOMAD entries of the session (Measurement), the specimen (CompositeSystem), "
              "the microscope (Instrument) and the conversion; `*.eln_data.yaml`: metadata for the conversion",
              "- Derived data (images, spectra, processing, analyses, reports, presentations): add them with the "
              "same name and a {version} field, and describe them here", ""]
    else:
        L += ["- Raw EM data files (formats: " + ", ".join(exts) + ")", ""]
    L += ["## Experiment summary and provenance", ""]
    t0, t1 = md.to_iso(e.get("start_time")), md.to_iso(e.get("end_time"))
    L += [f"- Experiment {', '.join(exps)}: {', '.join(exp_meaning.get(x, x) for x in exps)}",
          "  - Instrument:",
          f"    - Model: {' '.join(v for v in (ins.get('vendor'), ins.get('model')) if v) or ins.get('name') or 'unknown'}"]
    if ins.get("identifier") or ins.get("serial_number"):
        L.append(f"    - ID: {ins.get('identifier') or ins.get('serial_number')}")
    if ins.get("voltage_kV"):
        L.append(f"  - Acceleration voltage: {ins['voltage_kV']} kV (nominal; each file records its own)")
    if t0:
        L.append(f"  - Acquisition timestamps: {t0}" + (f" to {t1}" if t1 else ""))
    if ins.get("location"):
        L.append(f"  - Owner / location: {ins['location']}")
    L += ["- Sample:", f"  - Name: {sname}"]
    if s.get("identifier_sample"):
        L.append(f"  - ID: {s['identifier_sample']}")
    if comp:
        L.append(f"  - Composition: {comp}")
    if s.get("physical_form"):
        L.append(f"  - Physical form: {s['physical_form']}")
    hist = richtext.to_text(s.get("history") or "").strip()
    if hist:
        L.append(f"  - Preparation: {hist}")
    people = [u for u in meta.get("users") or [] if u.get("name")]
    if people:
        L += ["- People:"] + [f"  - {u['name']}" + (f" ({u['role']})" if u.get("role") else "") +
                              (f", ORCID {u['orcid']}" if u.get("orcid") else "") for u in people]
    L += [""]
    L += ["## Measurement summary", "", "| File | Original name | Measurement | Acquired |",
          "|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r['name']} | {r['original']} | {meas_meaning.get(r['fields']['MEAS'], r['fields']['MEAS'])}"
                 f"{'' if r['primary'] else ' (sidecar)'} | {md.to_iso(r.get('date')) or ''} |")
    L += ["", "END README", ""]
    return "\n".join(L)
