# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""OME-XML metadata in TIFF files (OME-TIFF; e.g. written by TRS ImageSP on a Zeiss EM 906 / 900, or by Bio-Formats).

rosettasciio reads such TIFFs as plain images (no calibration, the data bar below the image included).  This
module reads the OME header (``ImageDescription`` of the first page) and

* :func:`apply` calibrates the signal (``PhysicalSizeX/Y`` with their units) and crops it to ``SizeX`` x ``SizeY``
  (ImageSP appends a data bar with operator, date, specimen, magnification, HV and scale bar below the image);
* :func:`hints` gives the acquisition metadata for the form: date, microscope (vendor, model, type), high tension,
  detector, magnification, operator, specimen.

Example header (ImageSP)::

    <OME ...><Experimenter ID="Experimenter:001" UserName="ST"/>
      <Instrument ID="Instrument:01"><Microscope Type="Other" Model="ZEISS906"/>
        <Detector ID="Detector:01" Type="CCD" Manufacturer="Troendle ..." Model="TRS USB (2048x2048, ...)"
                  Voltage="80" VoltageUnit="kV"/>
        <Objective ID="Objective:01" NominalMagnification="10000"/></Instrument>
      <Image ID="Image:001" Name="image02"><Pixels SizeX="2048" SizeY="2048" PhysicalSizeX="4.18787294620415"
             PhysicalSizeXUnit="nm" .../><AcquisitionDate>2026-11-06T12:05:27</AcquisitionDate>
        <Description>Os80_IIb</Description></Image></OME>
"""
from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET

TIFF_SUFFIXES = (".tif", ".tiff", ".ome.tif", ".ome.tiff")

# vendor names recognised in model / manufacturer strings
VENDORS = [("zeiss", "Zeiss"), ("jeol", "JEOL"), ("thermo", "Thermo Fisher"), ("fei", "FEI"), ("philips", "Philips"),
           ("hitachi", "Hitachi"), ("tescan", "Tescan"), ("nion", "Nion"), ("tfs", "Thermo Fisher")]
UNITS = {"µm": "µm", "um": "µm", "nm": "nm", "pm": "pm", "mm": "mm", "m": "m", "Å": "Å", "A": "Å",
         "1/nm": "1/nm", "1/Å": "1/Å", "mrad": "mrad"}
VOLT = {"kv": 1.0, "v": 1e-3, "mv": 1e3, "megavolt": 1e3}


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _strip_ns(el):
    for e in el.iter():
        e.tag = _local(e.tag)
        e.attrib = {_local(k): v for k, v in e.attrib.items()}
    return el


def _float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def description(path):
    """ImageDescription of the first page ('' if none / not a TIFF)."""
    try:
        import tifffile
    except ImportError:
        return ""
    log = logging.getLogger("tifffile")
    lvl = log.level
    log.setLevel(logging.CRITICAL)                       # malformed vendor tags are no reason for warnings here
    try:
        with tifffile.TiffFile(path) as t:
            tag = t.pages[0].tags.get(270)
            v = tag.value if tag is not None else ""
            return v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v or "")
    except Exception:  # noqa: BLE001
        return ""
    finally:
        log.setLevel(lvl)


def parse(xml):
    """dict of the OME header (None if ``xml`` is no OME-XML): image (name, description, date, size_x/y/z/c/t,
    pixel_x/y (+ units), type), microscope (model, manufacturer, type), detectors [..], objective (magnification),
    experimenters [..]."""
    if not xml or "<OME" not in xml:
        return None
    i = xml.find("<OME")
    try:
        root = _strip_ns(ET.fromstring(xml[i:xml.rfind("</OME>") + len("</OME>")] if "</OME>" in xml else xml[i:]))
    except ET.ParseError:
        return None
    out = {"image": {}, "microscope": {}, "detectors": [], "objective": {}, "experimenters": []}
    for e in root.findall("Experimenter"):
        a = e.attrib
        out["experimenters"].append({k: a[k] for k in ("UserName", "FirstName", "MiddleName", "LastName", "Email",
                                                       "Institution") if a.get(k)})
    ins = root.find("Instrument")
    if ins is not None:
        mic = ins.find("Microscope")
        if mic is not None:
            out["microscope"] = {k.lower(): v for k, v in mic.attrib.items() if v and k != "ID"}
        for d in ins.findall("Detector"):
            out["detectors"].append({k: v for k, v in d.attrib.items() if v and k != "ID"})
        ob = ins.find("Objective")
        if ob is not None and _float(ob.get("NominalMagnification")):
            out["objective"]["magnification"] = _float(ob.get("NominalMagnification"))
    img = root.find("Image")
    if img is not None:
        im = out["image"]
        im["name"] = img.get("Name") or ""
        for k, t in (("date", "AcquisitionDate"), ("description", "Description")):
            el = img.find(t)
            if el is not None and (el.text or "").strip():
                im[k] = el.text.strip()
        px = img.find("Pixels")
        if px is not None:
            for k in ("SizeX", "SizeY", "SizeZ", "SizeC", "SizeT"):
                if px.get(k, "").isdigit():
                    im[k.lower().replace("size", "size_")] = int(px.get(k))
            for ax in ("X", "Y", "Z"):
                v = _float(px.get(f"PhysicalSize{ax}"))
                if v and v > 0:
                    im[f"pixel_{ax.lower()}"] = v
                    im[f"pixel_{ax.lower()}_unit"] = UNITS.get(px.get(f"PhysicalSize{ax}Unit") or "µm",
                                                              px.get(f"PhysicalSize{ax}Unit") or "µm")
            im["type"] = px.get("Type") or ""
    exp = root.find("Experiment")
    if exp is not None:
        d = exp.find("Description")
        if d is not None and (d.text or "").strip():
            out["experiment"] = d.text.strip()
    return out


def read(path):
    """The OME header of a TIFF file (see :func:`parse`) or None."""
    if not str(path).lower().endswith(TIFF_SUFFIXES):
        return None
    return parse(description(path))


def vendor_of(*texts):
    for t in texts:
        low = str(t or "").lower()
        for k, v in VENDORS:
            if re.search(rf"(^|[^a-z]){k}", low):
                return v
    return ""


def voltage_kV(ome):
    """High tension in kV: ``Voltage`` of a detector given in kV/V/MV (ImageSP writes the HT there)."""
    for d in ome.get("detectors") or []:
        v = _float(d.get("Voltage"))
        f = VOLT.get(str(d.get("VoltageUnit") or "").strip().lower())
        if v and f and v * f >= 1:                       # a detector bias of some volts is not the HT
            return v * f
    return None


def operator(ome):
    for e in ome.get("experimenters") or []:
        full = " ".join(e[k] for k in ("FirstName", "MiddleName", "LastName") if e.get(k))
        if full or e.get("UserName"):
            return full or e["UserName"], e
    return "", {}


def hints(ome):
    """Acquisition metadata in the keys of :func:`emingest.formats._instrument_hints` (plus ``operator``,
    ``operator_email``, ``operator_affiliation``, ``specimen``, ``title``, ``pixel_size``, ``instrument_type``)."""
    if not ome:
        return {}
    out = {}
    im, mic = ome.get("image") or {}, ome.get("microscope") or {}
    if im.get("date"):
        out["date"] = im["date"]
    model = mic.get("model") or ""
    if model:
        out["microscope"] = model
    v = vendor_of(mic.get("manufacturer"), model)
    if v:
        out["vendor"] = v
    kv = voltage_kV(ome)
    if kv:
        out["voltage_kV"] = kv
        out["instrument_type"] = "tem" if kv >= 40 else "sem"
    dets = []
    for d in ome.get("detectors") or []:
        txt = " ".join(x for x in (vendor_of(d.get("Manufacturer")) or d.get("Manufacturer"), d.get("Model")) if x)
        if d.get("Type") and d.get("Type") != "Other":
            txt = f"{txt} ({d['Type']})" if txt else d["Type"]
        if txt:
            dets.append(txt)
    if dets:
        out["detector"] = ", ".join(dets)
    if (ome.get("objective") or {}).get("magnification"):
        out["magnification"] = ome["objective"]["magnification"]
    name, e = operator(ome)
    if name:
        out["operator"] = name
        if e.get("Email"):
            out["operator_email"] = e["Email"]
        if e.get("Institution"):
            out["operator_affiliation"] = e["Institution"]
    if im.get("description"):
        out["specimen"] = im["description"]
    if im.get("name"):
        out["title"] = im["name"]
    if im.get("pixel_x"):
        out["pixel_size"] = f"{im['pixel_x']:.4g} {im.get('pixel_x_unit', '')}".strip()
    return out


def note(ome):
    """Short summary for the file table, e.g. 'OME: 10000x, 80 kV, 4.188 nm/px, data bar removed'."""
    h = hints(ome)
    parts = []
    if h.get("magnification"):
        parts.append(f"{h['magnification']:g}x")
    if h.get("voltage_kV"):
        parts.append(f"{h['voltage_kV']:g} kV")
    if h.get("pixel_size"):
        parts.append(f"{h['pixel_size']}/px")
    return "OME: " + ", ".join(parts) if parts else "OME header"


def apply(signal, ome):
    """Calibrate and crop a rosettasciio signal dict (2D image or stack: last two axes y, x) in place.  Returns
    True if the data bar was cut off."""
    im = (ome or {}).get("image") or {}
    data = signal.get("data")
    axes = signal.get("axes") or []
    if data is None or getattr(data, "ndim", 0) < 2 or len(axes) != data.ndim:
        return False
    cut = False
    ny, nx = im.get("size_y"), im.get("size_x")
    if ny and nx and (data.shape[-2] > ny or data.shape[-1] > nx) and data.shape[-2] >= ny and data.shape[-1] >= nx:
        signal["data"] = data[..., :ny, :nx]
        axes[-2]["size"], axes[-1]["size"] = ny, nx
        cut = True
    for ax, key in ((axes[-1], "x"), (axes[-2], "y")):
        if im.get(f"pixel_{key}") and (not ax.get("units") or ax.get("units") in ("", "<undefined>", "px")) and \
                float(ax.get("scale") or 1) == 1:
            ax["scale"] = im[f"pixel_{key}"]
            ax["units"] = im.get(f"pixel_{key}_unit") or "µm"
            ax["name"] = key
    md = signal.setdefault("metadata", {})
    h = hints(ome)
    tem = md.setdefault("Acquisition_instrument", {}).setdefault("TEM", {})
    for k in ("microscope", "vendor", "detector", "magnification"):
        if h.get(k) and not tem.get(k):
            tem[k] = h[k]
    if h.get("voltage_kV") and not tem.get("beam_energy"):
        tem["beam_energy"] = h["voltage_kV"]
    gen = md.setdefault("General", {})
    if h.get("date") and not gen.get("date"):
        d, _, t = h["date"].partition("T")
        gen["date"], gen["time"] = d, t or "00:00:00"
    if h.get("title") and not gen.get("title"):
        gen["title"] = h["title"]
    signal["ome"] = ome
    return cut
