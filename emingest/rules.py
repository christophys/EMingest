# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""Rule-based reading of the chatbot's free answers, without a language model.

Each function returns the fields it could read with certainty (a dict, possibly empty).  The chatbot uses them
first; a language model, if one is available, is asked only for long answers or for what the rules left open, and
the rules' values (dates, numbers, ORCID, formulas) take precedence over the model's.
"""
from __future__ import annotations

import datetime as dt
import re

from . import metadata as md

ELEMENTS = set("""H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As Se Br Kr
Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os
Ir Pt Au Hg Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr""".split())
MONTHS = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                          "nov", "dec"))}
MONTHS.update({"mär": 3, "mai": 5, "okt": 10, "dez": 12})
VENDORS = [("thermo fisher", "Thermo Fisher Scientific"), ("thermofisher", "Thermo Fisher Scientific"),
           ("tfs", "Thermo Fisher Scientific"), ("fei", "FEI"), ("jeol", "JEOL"), ("hitachi", "Hitachi"),
           ("zeiss", "ZEISS"), ("nion", "Nion"), ("tescan", "TESCAN"), ("philips", "Philips"),
           ("gatan", "Gatan")]
MODELS = (r"Titan(?:\s+(?:Themis|Krios|G2|Cubed))?(?:\s+\d+)?|Spectra(?:\s+(?:Ultra|\d+))*|Talos(?:\s+[A-Z]\d+[A-Z]*)?|"
          r"Themis(?:\s+Z)?|Tecnai(?:\s+\w+)?|Krios|Glacios|Tundra|Iliad|"
          r"(?:Grand)?ARM\s*-?\s*\d+\w*|JEM-?\s*[A-Z]*\d+\w*|NEOARM|HF-?\d+|HD-?\d+|HT\d+|"
          r"Libra(?:\s+\d+)?|GeminiSEM(?:\s+\d+)?|Gemini|Crossbeam(?:\s+\d+)?|Sigma(?:\s+\d+)?|Auriga|Ultra\s*\d+|"
          r"Helios(?:\s+\w+)?|Scios(?:\s+\d+)?|Quanta(?:\s+\d+\w*)?|Apreo(?:\s+\d+)?|Verios|Nova\s*NanoSEM|"
          r"UltraSTEM(?:\s+\d+)?|ChromaTEM|MIRA|LYRA|AMBER|SOLARIS")
SEM_HINT = re.compile(r"\b(SEM|GeminiSEM|Gemini|Sigma|Auriga|Apreo|Verios|Quanta|NanoSEM|MIRA)\b", re.I)
FIB_HINT = re.compile(r"\b(FIB|Helios|Scios|Crossbeam|LYRA|AMBER|SOLARIS)\b", re.I)
FORMS = [(r"lamella|lamellae|\bfib\b|lift-?out", "lamella"), (r"nano-?particles?|\bnps?\b", "nanoparticles"),
         (r"powder", "powder"), (r"flakes?|exfoliated", "flake"), (r"\bfoil\b", "foil"),
         (r"thin[ -]film|\bfilm\b|layer", "thin_film"), (r"\bbulk\b", "bulk")]
ROLES = [("principal investigator", "principal investigator"), (r"\bpi\b", "principal investigator"),
         ("operator", "operator"), ("preparation", "sample preparation"), ("prepared", "sample preparation"),
         ("supervisor", "supervisor"), ("student", "student")]
ORCID = re.compile(r"\b\d{4}-\d{4}-\d{4}-\d{3}[\dX]\b")
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
FORMULA = re.compile(r"\b(?:[A-Z][a-z]?(?:\d+(?:\.\d+)?)?){1,8}\b")


# ------------------------------------------------------------------ chemistry
def _parts(token):
    return re.findall(r"([A-Z][a-z]?)(\d+(?:\.\d+)?)?", token)


def is_formula(token, alone=False):
    """A chemical formula: only element symbols (with counts); two or more elements, or one with a count -- a
    single element symbol only if it is the whole answer (``alone``), since 'In', 'As', 'I' are also words."""
    if not token or not re.fullmatch(r"(?:[A-Z][a-z]?(?:\d+(?:\.\d+)?)?)+", token):
        return False
    parts = _parts(token)
    if not all(e in ELEMENTS for e, _n in parts):
        return False
    if token.isupper() and not any(c.isdigit() for c in token) and not alone:
        return False                         # FIB, TEM, HAADF ...: abbreviations, not formulas
    return len(parts) >= 2 or bool(parts[0][1]) or alone


def formulas(text):
    out = []
    for t in FORMULA.findall(str(text)):
        if is_formula(t, alone=str(text).strip() == t) and t not in out:
            out.append(t)
    return out


def elements_of(formulas_):
    els = []
    for f in formulas_:
        for e, _n in _parts(f):
            if e not in els:
                els.append(e)
    return els


def composition(text):
    """chemical_formula / atom_types / components / physical_form from e.g. 'a BaTiO3 film on SrTiO3, FIB lamella',
    'SrTiO3', 'Sr, Ti, O'."""
    s = str(text).strip()
    out = {}
    if re.fullmatch(r"[A-Z][a-z]?(\s*,\s*[A-Z][a-z]?)+", s) and all(x.strip() in ELEMENTS for x in s.split(",")):
        return {"atom_types": ", ".join(x.strip() for x in s.split(","))}
    fs = formulas(s)
    m = re.search(r"((?:[A-Z][a-z]?\d*(?:\.\d+)?)+)\s+(?:thin\s+)?(?:film|layer)?\s*(?:grown\s+)?on\s+"
                  r"(?:an?\s+|the\s+)?((?:[A-Z][a-z]?\d*(?:\.\d+)?)+)", s)
    if m and is_formula(m.group(1)) and is_formula(m.group(2)):
        out["components"] = [{"name": "film", "chemical_formula": m.group(1)},
                             {"name": "substrate", "chemical_formula": m.group(2)}]
    elif len(fs) == 1:
        out["chemical_formula"] = fs[0]
    if fs:
        out["atom_types"] = ", ".join(elements_of(fs))
    low = s.lower()
    for pat, form in FORMS:
        if re.search(pat, low):
            out["physical_form"] = form
            break
    return out


# ------------------------------------------------------------------ dates and numbers
def _year_default():
    return dt.datetime.now().year


def dates(text):
    """[(ISO date string, (start, end) of the match)] in the order found: 2026-11-18, 18.11.2026, 18 Nov 2026,
    Nov 18 2026, '18 Nov' (this year)."""
    s = str(text)
    out = []
    for m in re.finditer(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", s):
        out.append(((int(m[1]), int(m[2]), int(m[3])), m.span()))
    for m in re.finditer(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})\b", s):
        y = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
        out.append(((y, int(m[2]), int(m[1])), m.span()))
    for m in re.finditer(r"\b(\d{1,2})\.?\s+([A-Za-zä]{3})[a-zä]*\.?(?:\s+(\d{4}))?\b", s):
        mo = MONTHS.get(m[2].lower()[:3])
        if mo:
            out.append(((int(m[3]) if m[3] else _year_default(), mo, int(m[1])), m.span()))
    for m in re.finditer(r"\b([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", s):
        mo = MONTHS.get(m[1].lower()[:3])
        if mo:
            out.append(((int(m[3]), mo, int(m[2])), m.span()))
    res = []
    for (y, mo, d), span in sorted(out, key=lambda x: x[1][0]):
        try:
            res.append((dt.date(y, mo, d).isoformat(), span))
        except ValueError:
            continue
    return res


def times(text):
    """start_time / end_time from '2026-11-20 10:00 to 16:30', '20.11.2026 10:00-16:30', '20 Nov 2026'."""
    s = str(text)
    ds = dates(s)
    if not ds:
        return {}
    day, span = ds[0]
    tms = re.findall(r"\b(\d{1,2}):(\d{2})\b", s[span[1]:])
    out = {"start_time": md.to_iso(f"{day} {int(tms[0][0]):02d}:{tms[0][1]}" if tms else day)}
    if len(ds) > 1:
        day2 = ds[1][0]
        t2 = re.findall(r"\b(\d{1,2}):(\d{2})\b", s[ds[1][1][1]:])
        out["end_time"] = md.to_iso(f"{day2} {int(t2[0][0]):02d}:{t2[0][1]}" if t2 else day2)
    elif len(tms) > 1:
        out["end_time"] = md.to_iso(f"{day} {int(tms[1][0]):02d}:{tms[1][1]}")
    return {k: v for k, v in out.items() if v}


def thickness_nm(text):
    m = re.search(r"(\d+(?:\.\d+)?)\s*(nm|µm|um|Å|angstrom)\b", str(text))
    if not m:
        return None
    v = float(m[1])
    return {"nm": v, "µm": v * 1e3, "um": v * 1e3, "Å": v / 10, "angstrom": v / 10}[m[2]]


def preparation(text):
    out = {"history": str(text).strip()}
    ds = dates(text)
    if ds:
        out["preparation_date"] = ds[0][0]
    th = thickness_nm(text)
    if th is not None:
        out["thickness_nm"] = th
    return out


# ------------------------------------------------------------------ microscope and people
def instrument(text):
    s = str(text)
    low = s.lower()
    out = {}
    vendor = next((v for k, v in VENDORS if re.search(r"\b" + re.escape(k) + r"\b", low)), None)
    model = re.search(r"\b(" + MODELS + r")\b", s, re.I)
    if vendor:
        out["vendor"] = vendor
    if model:
        out["model"] = re.sub(r"\s+", " ", model.group(1)).strip()
    kv = re.search(r"(\d+(?:\.\d+)?)\s*kV\b", s, re.I)
    if kv:
        out["voltage_kV"] = float(kv.group(1))
    if vendor or model:
        out["type"] = "fib" if FIB_HINT.search(s) else "sem" if SEM_HINT.search(s) else "tem"
    loc = re.search(r"\b(?:in|at)\s+((?:room|raum|lab|building)\s+[\w./-]+|[A-Z][\w./-]*(?:\s+[A-Z][\w./-]*){0,3})",
                    s)
    if loc and not re.fullmatch(MODELS, loc.group(1), re.I):
        out["location"] = loc.group(1).strip(" ,.")
    if out.get("vendor") or out.get("model"):
        out["name"] = " ".join(x for x in (out.get("vendor"), out.get("model")) if x)
    return out


def person(text):
    s = str(text)
    out = {}
    o = ORCID.search(s)
    if o:
        out["orcid"] = o.group(0)
    e = EMAIL.search(s)
    if e:
        out["email"] = e.group(0)
    low = s.lower()
    role = next((r for k, r in ROLES if re.search(k, low)), None)
    if role:
        out["role"] = role
    name = ORCID.sub("", EMAIL.sub("", s))
    name = re.sub(r"\(.*?\)", "", name)
    name = re.split(r"[,;:(]|\s+-\s+|\b(?:who|did|was|is|as|the|operator|prepared|pi)\b", name, flags=re.I)[0]
    name = re.sub(r"\s+", " ", name).strip(" ,;.")
    if name and len(name.split()) <= 5 and not any(c.isdigit() for c in name):
        out["name"] = name
    return out


def is_simple(text, found, wanted):
    """The rules suffice: a short answer, or everything wanted was found."""
    words = len(re.findall(r"\w+", str(text)))
    return words <= 4 or all(found.get(k) not in (None, "", []) for k in wanted)
