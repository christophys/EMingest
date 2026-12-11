# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""NOMAD archives of a TEM data set (written into the NOMAD upload next to the data):

NOMAD base sections throughout (https://docs.nomad-lab.eu/explanation/base_sections.html):

* ``<name>.archive.yaml``           the measurement (``ELNTEMExperiment`` of this plugin, a ``Measurement``; or the
  core ``ELNMeasurement`` if the plugin is not installed): description (rich text), experiment, project, ``samples``
  and ``instruments`` (references, with ``lab_id``), ``results`` (the NXem files), users with ORCID, the data files
  with format and kind, link to elabFTW
* ``<name>.sample.archive.yaml``    the specimen (``TEMSample`` / ``ELNSample``, a ``CompositeSystem``): elemental
  composition, components, history, preparation date -- not written if an entry with the sample's ID exists
* ``<name>.instrument.archive.yaml`` the microscope (``TEMInstrument`` / ``ELNInstrument``, an ``Instrument``) -- not
  written if an entry with the microscope's ID exists
* ``<name>.eln_data.yaml``          the same metadata for pynxtools (NXem), see :mod:`emingest.metadata`
* ``<name>.nxem.archive.yaml``      result of the NXem conversion (``TEMConversion``): input files -> NXem files, status
* ``<name>.workflow.archive.yaml``  workflow: data files + metadata -> one conversion task per file -> NXem files

All paths in the archives are relative to the upload root; ``prefix`` is the folder of the upload with the archives.
"""
from __future__ import annotations

import html
import os

import yaml

from . import metadata as md
from . import richtext

PLUGIN_SECTION = "emingest_nomad.schema_packages.tem.ELNTEMExperiment"
CONVERSION_SECTION = "emingest_nomad.schema_packages.tem.TEMConversion"
CORE_SECTION = "nomad.datamodel.metainfo.eln.ELNMeasurement"
UP = "../upload/archive/mainfile/"


def _pre(prefix):
    p = str(prefix or "").strip().strip("/")
    return p + "/" if p else ""


def _plain(o):
    if isinstance(o, dict):
        return {str(k): _plain(v) for k, v in o.items() if v not in (None, "", [], {})}
    if isinstance(o, (list, tuple)):
        return [_plain(v) for v in o]
    if hasattr(o, "item"):
        return o.item()
    return o


def _dump(path, arch):
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(_plain(arch), f, sort_keys=False, allow_unicode=True, width=120)
    return path


def method_of(kinds):
    ks = [k for k in kinds if k and k != "other"]
    if not ks:
        return "TEM"
    names = {"4D-STEM": "4D-STEM", "spectrum image": "STEM spectrum imaging", "spectrum": "EELS / EDS",
             "line scan": "STEM spectroscopy", "focal series": "focal series", "tilt series": "tomography",
             "diffraction pattern": "electron diffraction", "diffraction series": "electron diffraction",
             "hologram": "electron holography", "image": "imaging", "image series": "imaging"}
    distinct = sorted({names.get(k, k) for k in ks})
    if len(distinct) > 1:
        return "TEM: " + ", ".join(distinct)
    main = ks[0]
    return {"4D-STEM": "4D-STEM", "spectrum image": "STEM spectrum imaging", "spectrum": "EELS / EDS spectroscopy",
            "line scan": "STEM spectroscopy", "focal series": "TEM focal series", "tilt series": "electron tomography",
            "diffraction pattern": "electron diffraction", "diffraction series": "electron diffraction",
            "hologram": "electron holography", "image": "TEM / STEM imaging",
            "image series": "TEM / STEM imaging"}.get(main, "TEM")


def description_html(meta):
    """Description of the ELN entry: the rich text + a short summary of what the form says."""
    e = meta.get("entry") or {}
    return richtext.sanitize(e.get("experiment_description") or "")


SAMPLE_SECTION = "emingest_nomad.schema_packages.tem.TEMSample"
INSTRUMENT_SECTION = "emingest_nomad.schema_packages.tem.TEMInstrument"
COMPONENT_SECTION = "emingest_nomad.schema_packages.tem.TEMSampleComponent"
CORE_SAMPLE = "nomad.datamodel.metainfo.eln.ELNSample"
CORE_INSTRUMENT = "nomad.datamodel.metainfo.eln.ELNInstrument"
RESULT_SECTION = "emingest_nomad.schema_packages.tem.TEMResult"


def instrument_lab_id(ins):
    """The readable ID of the microscope (base section ``lab_id``): its identifier, else its serial number."""
    return str(ins.get("identifier") or ins.get("serial_number") or "").strip()


def elemental_composition(meta):
    """``ElementalComposition`` list: the elements of the sample, with atomic fractions if the sample is given by one
    chemical formula (and no components)."""
    s = meta.get("sample") or {}
    els = md.atom_types_of(meta)
    frac = {}
    f = str(s.get("chemical_formula") or "").replace(" ", "")
    if f and not s.get("components"):
        try:
            from ase.formula import Formula
            cnt = Formula(f).count()
            tot = float(sum(cnt.values()))
            frac = {k: v / tot for k, v in cnt.items()} if tot else {}
        except Exception:  # noqa: BLE001
            frac = {}
    out = []
    for el in els:
        d = {"element": el}
        if el in frac:
            d["atomic_fraction"] = round(frac[el], 6)
        out.append(d)
    return out


def sample_archive(meta, schema="plugin"):
    """The specimen as NOMAD ``CompositeSystem`` entry (``TEMSample`` / core ``ELNSample``)."""
    s = meta.get("sample") or {}
    d = {"m_def": SAMPLE_SECTION if schema == "plugin" else CORE_SAMPLE, "name": s.get("name") or "specimen",
         "lab_id": str(s.get("identifier_sample") or "") or None,
         "description": richtext.sanitize(s.get("history") or "") or None,
         "datetime": md.to_iso(s.get("preparation_date")) or None,
         "elemental_composition": elemental_composition(meta) or None}
    comps = []
    for c in s.get("components") or []:
        if not isinstance(c, dict) or not c.get("name"):
            continue
        x = {"m_def": COMPONENT_SECTION if schema == "plugin" else
             "nomad.datamodel.metainfo.basesections.PureSubstanceComponent", "name": str(c["name"]),
             "substance_name": str(c["name"])}
        if c.get("chemical_formula"):
            x["pure_substance"] = {"name": str(c["name"]),
                                   "molecular_formula": str(c["chemical_formula"]).replace(" ", "")}
        if schema == "plugin" and c.get("space_group"):
            x["space_group"] = str(c["space_group"])
        comps.append(x)
    d["components"] = comps or None
    if schema == "plugin":
        for k in ("chemical_formula", "identifier_owner", "identifier_parent", "physical_form"):
            d[k] = str(s[k]) if s.get(k) not in (None, "") else None
        d["is_simulation"] = bool(s.get("is_simulation"))
        try:
            if s.get("thickness") not in (None, ""):
                fac = {"nm": 1e-9, "um": 1e-6, "µm": 1e-6, "A": 1e-10, "m": 1.0}.get(s.get("thickness_unit") or
                                                                                     "nm", 1e-9)
                d["thickness"] = float(s["thickness"]) * fac
        except (TypeError, ValueError):
            pass
    else:
        extra = [(lbl, s.get(k)) for k, lbl in (("chemical_formula", "Chemical formula"),
                                                ("physical_form", "Physical form"),
                                                ("identifier_owner", "Owner's ID"),
                                                ("identifier_parent", "Parent sample"))]
        if s.get("thickness") not in (None, ""):
            extra.append(("Thickness", f"{s['thickness']} {s.get('thickness_unit') or 'nm'}"))
        rows = "".join(f"<tr><td>{html.escape(a)}</td><td>{html.escape(str(b))}</td></tr>" for a, b in extra if b)
        if rows:
            d["description"] = (d["description"] or "") + f"<table>{rows}</table>"
    return {"data": d}


def instrument_archive(meta, schema="plugin"):
    """The microscope as NOMAD ``Instrument`` entry (``TEMInstrument`` / core ``ELNInstrument``)."""
    ins = meta.get("instrument") or {}
    name = ins.get("name") or " ".join(x for x in (ins.get("vendor"), ins.get("model")) if x) or "TEM"
    d = {"m_def": INSTRUMENT_SECTION if schema == "plugin" else CORE_INSTRUMENT, "name": str(name),
         "lab_id": instrument_lab_id(ins) or None}
    props = [("location", "Location"), ("type", "Type"), ("vendor", "Vendor"), ("model", "Model"),
             ("serial_number", "Serial number"), ("emitter_type", "Electron source"),
             ("capabilities", "Capabilities"), ("detectors", "Detectors")]
    if schema == "plugin":
        for k, _l in props:
            d[k] = str(ins[k]) if ins.get(k) not in (None, "") else None
        try:
            if ins.get("voltage_kV") not in (None, ""):
                d["acceleration_voltage"] = float(ins["voltage_kV"]) * 1e3
        except (TypeError, ValueError):
            pass
    else:
        rows = [(lbl, ins.get(k)) for k, lbl in props]
        if ins.get("voltage_kV") not in (None, ""):
            rows.append(("High tension (nominal)", f"{ins['voltage_kV']} kV"))
        t = "".join(f"<tr><td>{html.escape(a)}</td><td>{html.escape(str(b))}</td></tr>" for a, b in rows if b)
        d["description"] = f"<table>{t}</table>" if t else None
    return {"data": d}


def eln_archive(name, meta, files, schema="plugin", eln_data_file="", nxem_files=(), sample_ref="",
                instrument_ref="", results=()):
    """dict of the ELN archive (see module docstring).  ``files``: [dict(path, kind, format, shape, size, note)];
    ``sample_ref`` / ``instrument_ref``: references (``../upload/archive/mainfile/<path>#data`` or
    ``../uploads/<id>/archive/<entry_id>#data``) of the sample and instrument entries; ``results``: conversion
    results (:func:`emingest.convert.convert_all` with paths in the upload)."""
    e, p, s, ins = (meta.get(k) or {} for k in ("entry", "project", "sample", "instrument"))
    src = meta.get("source") or {}
    now = md.now_iso()
    start = md.to_iso(e.get("start_time")) or now
    title = e.get("experiment_alias") or name
    smp = {"name": s.get("name") or "specimen"}
    if s.get("identifier_sample"):
        smp["lab_id"] = str(s["identifier_sample"])
    if sample_ref:
        smp["reference"] = sample_ref
    inst = {"name": ins.get("name") or " ".join(x for x in (ins.get("vendor"), ins.get("model")) if x) or "TEM"}
    if instrument_lab_id(ins):
        inst["lab_id"] = instrument_lab_id(ins)
    if instrument_ref:
        inst["reference"] = instrument_ref
    data = {"m_def": PLUGIN_SECTION if schema == "plugin" else CORE_SECTION, "name": str(title),
            "datetime": start, "description": description_html(meta),
            "method": method_of([f.get("kind") for f in files]), "samples": [smp], "instruments": [inst],
            "location": ins.get("location") or None}
    if e.get("identifier_experiment"):
        data["lab_id"] = str(e["identifier_experiment"])
    ok = [r for r in results or () if r.get("status") == "ok"]
    if schema == "plugin":
        data["experiment_alias"] = e.get("experiment_alias")
        if md.to_iso(e.get("end_time")):
            data["end_time"] = md.to_iso(e.get("end_time"))
        data["project_name"] = p.get("name")
        data["tags"] = list(meta.get("tags") or [])
        users = []
        for u in meta.get("users") or []:
            d = {k: u.get(k) for k, _l, _v in md.USER_FIELDS if k != "name"}
            first, last = md.split_name(u.get("name"))
            d.update(first_name=first or None, last_name=last or None)
            if d.get("orcid"):
                d["orcid"] = md.norm_orcid(d["orcid"]) or d["orcid"]
            if u.get("nomad_user_id"):
                d["user"] = str(u["nomad_user_id"])        # NOMAD user (AuthorReference: the user ID)
            if any(v for v in d.values()):
                users.append({k: v for k, v in d.items() if v not in (None, "")})
        data["users"] = users
        data["data_files"] = [{"name": os.path.basename(f["path"]),
                               "file": f["path"] if f.get("uploaded", True) else None, "kind": f.get("kind"),
                               "format": f.get("format"), "shape": f.get("shape") or None,
                               "size_mb": round(float(f.get("size") or 0) / 1e6, 3), "note": f.get("note")}
                              for f in files]
        data["eln_data_file"] = eln_data_file
        data["nxem_files"] = list(nxem_files) or [r["output"] for r in ok] or None
        if ok:
            kinds = {os.path.basename(f["path"]): f.get("kind") for f in files}
            data["results"] = [{"m_def": RESULT_SECTION, "name": os.path.basename(r["output"]),
                                "nxem_file": r["output"], "source_file": r["inputs"][0],
                                "kind": kinds.get(os.path.basename(r["inputs"][0])),
                                "reader": r.get("reader")} for r in ok]
        if src.get("elabftw_url"):
            data["elabftw_entry"] = src.get("elabftw_url")
        if src.get("eln_file"):
            data["eln_file"] = src["eln_file"]
        if src.get("session_path"):
            data["acquisition_folder"] = src["session_path"]
    else:
        if ok:
            data["results"] = [{"name": os.path.basename(r["output"])} for r in ok]
        extra = []
        lis = "".join(f"<li>{html.escape(os.path.basename(f['path']))}: {html.escape(str(f.get('kind') or ''))} "
                      f"({html.escape(str(f.get('format') or ''))})</li>" for f in files)
        if lis:
            extra.append(f"<h3>Data files</h3><ul>{lis}</ul>")
        if src.get("elabftw_url"):
            extra.append(f'<p>elabFTW: <a href="{html.escape(src["elabftw_url"])}">'
                         f'{html.escape(src["elabftw_url"])}</a></p>')
        data["description"] = (data["description"] or "") + "".join(extra)
        data["tags"] = list(meta.get("tags") or []) + ["TEM"]
    return {"data": data}


def write_eln(folder, name, meta, files, prefix="", schema="plugin", results=()):
    """Write ``<name>.archive.yaml`` (the measurement) + ``<name>.eln_data.yaml`` into folder, and -- unless the
    data set refers to existing entries (``meta["source"]["sample_ref"]`` / ``["instrument_ref"]``) -- the sample
    (``<name>.sample.archive.yaml``) and the microscope (``<name>.instrument.archive.yaml``) as entries of their
    own.  Returns {kind: local path}."""
    os.makedirs(folder, exist_ok=True)
    pre = _pre(prefix)
    src = meta.get("source") or {}
    eln_yaml = f"{name}.eln_data.yaml"
    out = {"eln_data": md.write_eln_data(meta, os.path.join(folder, eln_yaml))}
    s_ref, i_ref = src.get("sample_ref") or "", src.get("instrument_ref") or ""
    if not s_ref:
        out["sample"] = _dump(os.path.join(folder, f"{name}.sample.archive.yaml"), sample_archive(meta, schema))
        s_ref = f"{UP}{pre}{name}.sample.archive.yaml#/data"
    if not i_ref:
        out["instrument"] = _dump(os.path.join(folder, f"{name}.instrument.archive.yaml"),
                                  instrument_archive(meta, schema))
        i_ref = f"{UP}{pre}{name}.instrument.archive.yaml#/data"
    out["eln"] = _dump(os.path.join(folder, f"{name}.archive.yaml"),
                       eln_archive(name, meta, files, schema=schema, eln_data_file=pre + eln_yaml,
                                   sample_ref=s_ref, instrument_ref=i_ref, results=results))
    return out


def add_results(eln_path, out_path, results):
    """Copy of the ELN archive ``eln_path`` with the NXem files of ``results`` (paths in the upload) as ``results``
    of the measurement -- for conversions after the upload (the NOMAD action).  Returns out_path or ''."""
    try:
        with open(eln_path, encoding="utf-8") as f:
            arch = yaml.safe_load(f) or {}
    except OSError:
        return ""
    d = arch.get("data") or {}
    ok = [r for r in results if r.get("status") == "ok"]
    if not ok or not d:
        return ""
    plugin = d.get("m_def") == PLUGIN_SECTION
    kinds = {x.get("name"): x.get("kind") for x in d.get("data_files") or [] if isinstance(x, dict)}
    d["results"] = [({"m_def": RESULT_SECTION, "name": os.path.basename(r["output"]), "nxem_file": r["output"],
                      "source_file": r["inputs"][0], "kind": kinds.get(os.path.basename(r["inputs"][0])),
                      "reader": r.get("reader")} if plugin else {"name": os.path.basename(r["output"])})
                    for r in ok]
    if plugin:
        d["nxem_files"] = [r["output"] for r in ok]
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    return _dump(out_path, arch)


def write_conversion(folder, name, results, data_files, prefix="", eln_entry="", schema="plugin", software=""):
    """Write ``<name>.nxem.archive.yaml`` and ``<name>.workflow.archive.yaml`` for the conversion results
    (:func:`emingest.convert.convert_all`, with ``inputs`` / ``output`` given as paths in the upload).

    ``data_files``: paths (in the upload) of the data files in the order of the ELN entry's ``data_files``;
    ``eln_entry``: path of the ELN archive in the upload.  Returns {kind: local path}."""
    os.makedirs(folder, exist_ok=True)
    pre = _pre(prefix)
    now = md.now_iso()
    conv_name = f"{name}.nxem.archive.yaml"
    ok = [r for r in results if r.get("status") == "ok"]
    from . import __version__
    conv = {"m_def": CONVERSION_SECTION if schema == "plugin" else "nomad.datamodel.metainfo.eln.ELNAnalysis",
            "name": f"{name}: NXem conversion", "datetime": now,
            "description": (f"<p>Conversion of {len(results)} data file(s) to NeXus NXem with pynxtools "
                            f"(reader <code>tem</code> of emingest {__version__}: pynxtools-em with a rosettasciio "
                            f"fallback); {len(ok)} converted.</p>")}
    if schema == "plugin":
        if eln_entry:
            conv["eln_entry"] = f"{UP}{eln_entry}#/data"
        conv["software"] = software or f"emingest {__version__}"
        conv["conversions"] = [{"name": os.path.basename(r["inputs"][0]), "input_files": list(r["inputs"]),
                                "nxem_file": r["output"] if r.get("status") == "ok" else None,
                                "status": r.get("status"), "message": r.get("message"),
                                "validation_warnings": int(r.get("warnings") or 0),
                                "runtime": float(r.get("runtime_s") or 0), "reader": r.get("reader"),
                                "fallback_reason": r.get("fallback_reason")} for r in results]
        conv["outputs"] = [{"name": os.path.basename(r["output"])} for r in ok] or None
    else:
        lis = "".join(f"<li>{html.escape(', '.join(r['inputs']))} &rarr; {html.escape(r['output'])}: "
                      f"{html.escape(r.get('status', ''))} {html.escape(r.get('message', ''))}</li>" for r in results)
        conv["description"] += f"<ul>{lis}</ul>"
    paths = {"conversion": _dump(os.path.join(folder, conv_name), {"data": conv})}
    # ---------------------------------------------------------------- workflow
    idx = {p: i for i, p in enumerate(data_files)}

    def file_ref(p):
        if eln_entry and p in idx and schema == "plugin":
            return f"{UP}{eln_entry}#/data/data_files/{idx[p]}"
        return f"{UP}{eln_entry}#/data" if eln_entry else f"{UP}{pre}{conv_name}#/data"

    meta_ref = {"name": "metadata (ELN)", "section": f"{UP}{eln_entry}#/data"} if eln_entry else None
    inputs, tasks, outputs = [], [], []
    for k, r in enumerate(results):
        ins = [{"name": os.path.basename(p), "section": file_ref(p)} for p in r["inputs"]]
        inputs += ins
        t = {"m_def": "nomad.datamodel.metainfo.workflow.Task",
             "name": f"NXem: {os.path.basename(r['inputs'][0])}",
             "inputs": [dict(x) for x in ins] + ([dict(meta_ref)] if meta_ref else [])}
        if r.get("status") == "ok":
            o = {"name": os.path.basename(r["output"]), "section": f"{UP}{r['output']}#/data"}
            outputs.append(o)
            t["outputs"] = [dict(o)]
        else:
            t["outputs"] = [{"name": f"{r.get('status')}: {os.path.basename(r['inputs'][0])}",
                             "section": f"{UP}{pre}{conv_name}#/data/conversions/{k}" if schema == "plugin"
                             else f"{UP}{pre}{conv_name}#/data"}]
        tasks.append(t)
    if meta_ref:
        inputs.insert(0, meta_ref)
    seen, uniq = set(), []
    for x in inputs:
        if x["section"] not in seen:
            seen.add(x["section"])
            uniq.append(x)
    outputs.append({"name": "conversion record", "section": f"{UP}{pre}{conv_name}#/data"})
    wf = {"workflow2": {"name": f"{name}: TEM data -> NXem", "inputs": uniq, "outputs": outputs, "tasks": tasks}}
    paths["workflow"] = _dump(os.path.join(folder, f"{name}.workflow.archive.yaml"), wf)
    return paths


# ====================================================================== workflow graph (from fit4dstem.eln)
def _label(link):
    return link.get("name") or link.get("section", "").split("#")[-1]


def workflow_svg(wf, width=980):
    """SVG of the workflow graph: inputs (left) -> tasks (middle, in order) -> outputs (right), with the edges
    NOMAD derives from shared section references."""
    inputs, outputs, tasks = wf.get("inputs", []), wf.get("outputs", []), wf.get("tasks", [])
    col_x = [20, 330, width - 250]
    box_w = [230, 260, 230]
    row_h = 58
    n_rows = max(len(inputs), len(tasks), len(outputs), 1)
    H = 70 + n_rows * row_h + 20
    pos = {}

    def ypos(i, n):
        top = 70 + (n_rows - n) * row_h / 2
        return top + i * row_h

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{H}" font-family="Helvetica, Arial, '
             f'sans-serif" font-size="12">',
             '<defs><marker id="arr" markerWidth="10" markerHeight="8" refX="9" refY="4" orient="auto">'
             '<path d="M0,0 L10,4 L0,8 z" fill="#5a6b7b"/></marker></defs>',
             f'<text x="{col_x[0]}" y="30" font-size="14" font-weight="bold" fill="#2a3a4a">'
             f'{html.escape(wf.get("name", "workflow"))}</text>',
             f'<text x="{col_x[0]}" y="55" fill="#5a6b7b">inputs</text>',
             f'<text x="{col_x[1]}" y="55" fill="#5a6b7b">tasks</text>',
             f'<text x="{col_x[2]}" y="55" fill="#5a6b7b">outputs</text>']
    edges = []
    # sections -> node
    sec_owner = {}
    for i, l in enumerate(inputs):
        y = ypos(i, len(inputs))
        pos[("in", i)] = (col_x[0], y)
        sec_owner.setdefault(l.get("section"), []).append(("in", i))
        parts.append(f'<rect x="{col_x[0]}" y="{y}" rx="18" width="{box_w[0]}" height="40" fill="#e3f0fb" '
                     f'stroke="#2f80c3"/><text x="{col_x[0] + 14}" y="{y + 25}" fill="#123">'
                     f'{html.escape(_label(l))}</text>')
    for i, t in enumerate(tasks):
        y = ypos(i, len(tasks))
        pos[("task", i)] = (col_x[1], y)
        parts.append(f'<rect x="{col_x[1]}" y="{y}" rx="4" width="{box_w[1]}" height="40" fill="#fff1df" '
                     f'stroke="#e08a1e"/><text x="{col_x[1] + 14}" y="{y + 25}" fill="#321">'
                     f'{i + 1}. {html.escape(t.get("name", "task"))}</text>')
    for i, l in enumerate(outputs):
        y = ypos(i, len(outputs))
        pos[("out", i)] = (col_x[2], y)
        parts.append(f'<rect x="{col_x[2]}" y="{y}" rx="18" width="{box_w[2]}" height="40" fill="#e5f6e8" '
                     f'stroke="#2e9e4f"/><text x="{col_x[2] + 14}" y="{y + 25}" fill="#132">'
                     f'{html.escape(_label(l))}</text>')
    # edges: input -> task when a task input shares the section of a workflow input; task -> task when an output
    # section of one task is an input section of a later task; task -> output likewise.
    task_out = {}
    for i, t in enumerate(tasks):
        for l in t.get("outputs", []):
            task_out.setdefault(l.get("section"), []).append(i)
    for i, t in enumerate(tasks):
        for l in t.get("inputs", []):
            s = l.get("section")
            for j, w in enumerate(inputs):
                if w.get("section") == s:
                    edges.append((("in", j), ("task", i)))
            for k in task_out.get(s, []):
                if k != i:
                    edges.append((("task", k), ("task", i)))
    for j, w in enumerate(outputs):
        for k in task_out.get(w.get("section"), []):
            edges.append((("task", k), ("out", j)))
    for a, b in dict.fromkeys(edges):
        xa, ya = pos[a]
        xb, yb = pos[b]
        wa = box_w[{"in": 0, "task": 1, "out": 2}[a[0]]]
        if a[0] == "task" and b[0] == "task":
            # vertical edge on the right side of the task column
            x = xa + wa
            parts.append(f'<path d="M{x},{ya + 20} C{x + 30},{ya + 20} {x + 30},{yb + 20} {x},{yb + 20}" '
                         f'fill="none" stroke="#5a6b7b" marker-end="url(#arr)"/>')
        else:
            parts.append(f'<path d="M{xa + wa},{ya + 20} C{(xa + wa + xb) / 2},{ya + 20} {(xa + wa + xb) / 2},'
                         f'{yb + 20} {xb},{yb + 20}" fill="none" stroke="#5a6b7b" marker-end="url(#arr)"/>')
    parts.append("</svg>")
    return "\n".join(parts)


def preview_svg(path_or_dict):
    if isinstance(path_or_dict, str):
        with open(path_or_dict) as f:
            path_or_dict = yaml.safe_load(f)["workflow2"]
    return workflow_svg(path_or_dict)


def _ref_path(ref):
    """Path in the upload of a reference ``../upload/archive/mainfile/<path>#...`` ('' for other references)."""
    r = str(ref or "")
    return r.split(UP, 1)[1].split("#")[0] if r.startswith(UP) else ""


def meta_from_archive(arch, resolve=None):
    """Metadata from an ELN archive written by :func:`eln_archive` (to reuse the metadata of an earlier data set).
    ``resolve(reference)`` -> archive dict of a referenced sample / instrument entry (or None)."""
    d = (arch or {}).get("data") or {}
    m = md.empty()
    m["entry"].update({k: v for k, v in {
        "experiment_alias": d.get("experiment_alias") or d.get("name"), "start_time": d.get("datetime"),
        "end_time": d.get("end_time"), "identifier_experiment": d.get("lab_id"),
        "experiment_description": d.get("description") or ""}.items() if v is not None})
    if d.get("project_name"):
        m["project"]["name"] = d["project_name"]
    si = d.get("sample_info") or {}
    for k in ("name", "identifier_sample", "identifier_owner", "identifier_parent", "chemical_formula", "atom_types",
              "physical_form", "preparation_date", "thickness", "thickness_unit", "history"):
        if si.get(k) not in (None, ""):
            m["sample"][k] = si[k]
    m["sample"]["is_simulation"] = bool(si.get("is_simulation"))
    if not si and d.get("samples"):
        sref = d["samples"][0] or {}
        m["sample"]["name"] = sref.get("name", "")
        if sref.get("lab_id"):
            m["sample"]["identifier_sample"] = sref["lab_id"]
        sa = ((resolve(sref["reference"]) if resolve and sref.get("reference") else None) or {}).get("data") or {}
        if sa:
            m["sample"].update(_sample_meta(sa))
    ii = d.get("instrument_info") or {}
    if not ii and d.get("instruments"):
        iref = d["instruments"][0] or {}
        ia = ((resolve(iref["reference"]) if resolve and iref.get("reference") else None) or {}).get("data") or {}
        ii = dict(ia, name=ia.get("name") or iref.get("name"))
        if (iref.get("lab_id") or ia.get("lab_id")) and not ii.get("identifier") and not ii.get("serial_number"):
            ii["identifier"] = iref.get("lab_id") or ia.get("lab_id")
    for k in ("name", "location", "type", "vendor", "model", "serial_number", "identifier", "operation_mode",
              "emitter_type", "detectors", "capabilities"):
        if ii.get(k):
            m["instrument"][k] = ii[k]
    if ii.get("acceleration_voltage"):
        m["instrument"]["voltage_kV"] = float(ii["acceleration_voltage"]) / 1e3
    users = []
    for u in d.get("users") or []:
        if not isinstance(u, dict):
            continue
        x = {k: v for k, v in u.items() if v and k not in ("first_name", "last_name", "user", "name")}
        name = " ".join(str(u[k]) for k in ("first_name", "last_name") if u.get(k)) or u.get("name")
        if name:
            x["name"] = name
        if isinstance(u.get("user"), str) and u["user"]:
            x["nomad_user_id"] = u["user"]
        if x:
            users.append(x)
    m["users"] = users or [{}]
    m["tags"] = list(d.get("tags") or [])
    if d.get("elabftw_entry"):
        m["source"] = {"elabftw_url": d["elabftw_entry"]}
    return m


def _sample_meta(sa):
    """Metadata of the sample from a ``TEMSample`` / ``ELNSample`` archive (data section)."""
    out = {"name": sa.get("name") or ""}
    for k, v in (("identifier_sample", sa.get("lab_id")), ("history", sa.get("description")),
                 ("preparation_date", sa.get("datetime")), ("chemical_formula", sa.get("chemical_formula")),
                 ("identifier_owner", sa.get("identifier_owner")), ("identifier_parent", sa.get("identifier_parent")),
                 ("physical_form", sa.get("physical_form"))):
        if v not in (None, ""):
            out[k] = v
    if sa.get("thickness") not in (None, ""):
        out["thickness"] = round(float(sa["thickness"]) * 1e9, 6)
        out["thickness_unit"] = "nm"
    if "is_simulation" in sa:
        out["is_simulation"] = bool(sa["is_simulation"])
    els = [c.get("element") for c in sa.get("elemental_composition") or [] if isinstance(c, dict) and c.get("element")]
    if els:
        out["atom_types"] = ", ".join(els)
    comps = []
    for c in sa.get("components") or []:
        if isinstance(c, dict) and c.get("name"):
            x = {"name": c["name"]}
            f = (c.get("pure_substance") or {}).get("molecular_formula")
            if f:
                x["chemical_formula"] = f
            if c.get("space_group"):
                x["space_group"] = c["space_group"]
            comps.append(x)
    if comps:
        out["components"] = comps
    return out
