# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""Conversion of TEM data files to NXem with pynxtools (reader ``tem`` of :mod:`emingest.nx_reader`).

Every conversion group (:func:`emingest.formats.group_files`: a data file + its sidecar files) gives one NXem file
``<stem>.nxs``.  By default each conversion runs in a child process (memory is given back, a crash or time-out does
not stop the others)::

    python -m emingest.convert --eln eln_data.yaml --out x.nxs data.dm4 [sidecar ...]
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time

import numpy as np

from . import formats, nion


def _patch_reader():
    import pynxtools.dataconverter.convert as pc
    if getattr(pc.get_reader, "_emingest", False):
        return pc
    orig = pc.get_reader

    def get_reader(name):
        if name == "tem":
            from .nx_reader import TEMReader
            return TEMReader
        return orig(name)
    get_reader._emingest = True
    pc.get_reader = get_reader
    return pc


def convert_in_process(files, eln_yaml, output):
    pc = _patch_reader()
    inputs = tuple(list(files) + ([eln_yaml] if eln_yaml else []))
    nion.PENDING.clear()
    # = pynxtools.dataconverter.convert.convert, with large Nion data validated as zero-memory placeholders of
    # the full shape, written as tiny datasets and then streamed into the file (nion.fill_pending)
    from pynxtools.dataconverter import helpers
    from pynxtools.dataconverter.writer import Writer
    nxdl_root, nxdl_f_path = helpers.get_nxdl_root_and_path("NXem")
    data = pc.transfer_data_into_template(input_file=inputs, reader="tem", nxdl_name="NXem", nxdl_root=nxdl_root)
    for key, _src in nion.PENDING:
        if key in data:
            data[key] = np.zeros((1,) * np.ndim(data[key]), dtype=np.asarray(data[key]).dtype)
    helpers.add_default_root_attributes(data=data, filename=os.path.basename(output), append=False)
    Writer(data=data, nxdl_f_path=nxdl_f_path, output_path=output, append=False).write()
    if not os.path.isfile(output):
        raise RuntimeError("pynxtools wrote no file")
    nion.fill_pending(output, log=print)
    return output


def _summary(log):
    # (pynxtools-em writes undocumented profiling fields itself: not counted)
    warn = [ln for ln in log.splitlines() if "WARNING" in ln and "/profiling/" not in ln]
    err = [ln for ln in log.splitlines() if re.search(r"\bERROR\b|Traceback|Error:", ln)]
    return warn, err


def _run(cmd, env, timeout=None, stop=None, poll=0.5):
    """Run the converter child process; kill it on time-out or when ``stop()`` -> True.
    Returns (returncode, log, why) with why '' | 'timeout' | 'stopped'."""
    import tempfile
    with tempfile.TemporaryFile(mode="w+") as buf:
        p = subprocess.Popen(cmd, stdout=buf, stderr=subprocess.STDOUT, text=True, env=env)
        t0, why = time.time(), ""
        while p.poll() is None:
            if timeout and time.time() - t0 > timeout:
                why = "timeout"
            elif stop and stop():
                why = "stopped"
            if why:
                p.kill()
                p.wait()
                break
            time.sleep(poll)
        buf.seek(0)
        return p.returncode, buf.read(), why


def reader_of(log):
    """Which reader converted the file (from the 'tem reader: route=...' line of the log): dict(reader, route,
    fallback_reason)."""
    m = re.search(r"tem reader: route=(\w+) reader=([\w-]+)(?: reason=(.*))?", log or "")
    if not m:
        return {}
    return {"route": m.group(1), "reader": m.group(2), "fallback_reason": (m.group(3) or "").strip()}


def convert_group(files, eln_yaml, output, isolate=True, timeout=None, max_gb=None, stop=None):
    """Convert one group.  Returns dict(inputs, output, status ok|failed|skipped|stopped, message, warnings, log).
    ``stop()`` -> True kills the running conversion (isolate=True) and gives status 'stopped'."""
    files = [str(f) for f in files]
    output = os.path.join(os.path.dirname(output), formats.nexus_safe_name(os.path.basename(output)))  # no spaces
    res = {"inputs": files, "output": output, "status": "failed", "message": "", "warnings": 0, "log": "",
           "runtime_s": 0.0}
    size = sum(os.path.getsize(f) for f in files if os.path.isfile(f))
    if max_gb and size > max_gb * 1e9:
        res.update(status="skipped", message=f"{size / 1e9:.1f} GB > limit of {max_gb} GB: not converted")
        return res
    os.makedirs(os.path.dirname(os.path.abspath(output)) or ".", exist_ok=True)
    t0 = time.time()
    if isolate:
        cmd = [sys.executable, "-m", "emingest.convert", "--out", output] + \
              (["--eln", eln_yaml] if eln_yaml else []) + files
        env = dict(os.environ)
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env["PYTHONPATH"] = here + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        rc, log, why = _run(cmd, env, timeout=timeout, stop=stop)
        ok = rc == 0 and not why and os.path.isfile(output)
        if why == "timeout":
            log = f"time-out after {timeout} s\n" + log
        elif why == "stopped":
            if os.path.isfile(output):
                os.remove(output)
            res.update(status="stopped", message="stopped by the user", log=log[-20000:],
                       runtime_s=round(time.time() - t0, 1))
            return res
    else:
        import io
        import logging
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        h.setLevel(logging.INFO)
        loggers = [logging.getLogger(n) for n in ("pynxtools", "pynxtools_em", "")]
        for lg in loggers:
            lg.addHandler(h)
        try:
            convert_in_process(files, eln_yaml, output)
            ok = True
        except Exception as e:  # noqa: BLE001
            buf.write(f"ERROR {type(e).__name__}: {e}\n")
            ok = False
        finally:
            for lg in loggers:
                lg.removeHandler(h)
        log = buf.getvalue()
    warn, err = _summary(log)
    res.update(log=log[-20000:], warnings=len(warn), runtime_s=round(time.time() - t0, 1), **reader_of(log))
    if ok:
        res.update(status="ok", message=f"{len(warn)} validation warning(s)" if warn else "valid")
        if res.get("route") == "fallback" and formats.pynxtools_em_accepts(files[0]) and \
                not formats.prefer_generic(files[0]):
            res["message"] += (f"; generic reader ({res['fallback_reason']}): acquisition settings not mapped")
    else:
        res.update(message=(err[-1] if err else log.strip().splitlines()[-1] if log.strip() else "failed")[:300])
        if os.path.isfile(output):
            os.remove(output)
    return res


def output_names(groups, suffix=".nxs", rename=None):
    """Unique NXem names <stem>.nxs for the groups -- without spaces and special characters (NOMAD's file viewer
    could not open 'Ceta 290 kx 1142.nxs', validation report).  ``rename``: {path of the data file: its new name}
    (file naming convention: the NXem file gets the stem of the renamed data file)."""
    used, out = set(), []
    for g in groups:
        src = (rename or {}).get(g[0]) or g[0]
        st = re.sub(r"[^\w.-]+", "_", formats._stem(src)).strip("_") or "data"
        n, k = st + suffix, 2
        while n.lower() in used:
            n, k = f"{st}_{k}{suffix}", k + 1
        used.add(n.lower())
        out.append(n)
    return out


def convertible(path):
    n = path.lower()
    return not n.endswith(formats.SKIP_NAMES + formats.NEXUS_SUFFIXES) and (
        n.endswith(".npy") or (n.endswith(".zip") and os.path.isfile(path) and nion.is_nion(path))
        or formats.pynxtools_em_accepts(n) or bool(formats.rsciio_plugins_for(n)))


def convert_all(paths, eln_yaml, out_dir, callback=None, stop=None, isolate=True, timeout=None, max_gb=None,
                only=None, rename=None):
    """Convert all convertible files (grouped with their sidecars) into out_dir.  ``callback(i, n, name)``, ``stop()``
    -> True to stop.  ``only``: base names of the data files to convert.  Returns the list of results."""
    groups = [g for g in formats.group_files(paths) if convertible(g[0])]
    if only:
        sel = {os.path.basename(x) for x in only}
        groups = [g for g in groups if os.path.basename(g[0]) in sel]
    names = output_names(groups, rename=rename)
    results = []
    for i, (g, n) in enumerate(zip(groups, names)):
        if stop and stop():
            break
        if callback:
            callback(i, len(groups), os.path.basename(g[0]))
        results.append(convert_group(g, eln_yaml, os.path.join(out_dir, n), isolate=isolate, timeout=timeout,
                                     max_gb=max_gb, stop=stop))
        if results[-1]["status"] == "stopped":
            break
    if callback:
        callback(len(groups), len(groups), "")
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description="TEM data -> NXem (pynxtools, reader 'tem')")
    ap.add_argument("--eln", default="")
    ap.add_argument("--out", required=True)
    ap.add_argument("files", nargs="+")
    a = ap.parse_args(argv)
    out = os.path.join(os.path.dirname(a.out), formats.nexus_safe_name(os.path.basename(a.out)))
    if out != a.out:
        print(f"tem reader: output renamed to {out} (no spaces in NeXus file names)")
    convert_in_process(a.files, a.eln or None, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
