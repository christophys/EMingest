# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""Transfer of a whole NOMAD project (upload) to another NOMAD Oasis: every file with its folder, as it is.

Nothing is converted and no metadata are changed: NeXus files, ELN entries (``*.archive.yaml``), eln_data.yaml and
README files are copied byte for byte, and the receiving Oasis processes them again.  The files are copied in
batches (at most ``batch_gb`` GB on the disk at a time), each batch as one zip into the same project.

References of ELN entries to entries of *other* projects still point to those projects (in the first Oasis).
"""
from __future__ import annotations

import os
import shutil
import tempfile

from .nomad import NomadError


def list_files(client, upload_id, path=""):
    """[(path, size)] of all files of the project, folders walked recursively."""
    out = []
    for name, is_file, size in client.listdir(upload_id, path):
        p = f"{path}/{name}" if path else name
        if is_file:
            out.append((p, int(size or 0)))
        else:
            out += list_files(client, upload_id, p)
    return out


def project_summary(client, upload_id):
    files = list_files(client, upload_id)
    return len(files), sum(s for _p, s in files)


def transfer_project(src, src_upload, dst, dst_upload=None, new_name="", work_dir=None, batch_gb=5.0,
                     progress=None, stop=None, log=print):
    """Copy all files of ``src_upload`` (client ``src``) into ``dst_upload`` of ``dst`` (a new project named
    ``new_name`` if None).  ``progress(done_bytes, total_bytes, text)``.  Returns dict(upload_id, files, bytes)."""
    files = list_files(src, src_upload)
    if not files:
        raise NomadError("the project has no files")
    total = sum(s for _p, s in files)
    limit = max(int(batch_gb * 1e9), 1)
    batches, cur, size = [], [], 0
    for p, s in files:
        if cur and size + s > limit:
            batches.append(cur)
            cur, size = [], 0
        cur.append((p, s))
        size += s
    batches.append(cur)
    done = 0
    uid = dst_upload
    for k, batch in enumerate(batches):
        tmp = tempfile.mkdtemp(prefix="emingest_transfer_", dir=work_dir)
        try:
            items = []
            for p, s in batch:
                if stop and stop():
                    raise NomadError("transfer stopped")
                local = os.path.join(tmp, *p.split("/"))
                base = done

                def prog(d, t, base=base, p=p):
                    if progress:
                        progress(base + d, total, f"downloading {p}")
                src.download_to(src_upload, p, local, progress=prog)
                done += s
                items.append((local, p))
            if progress:
                progress(done, total, f"uploading part {k + 1} of {len(batches)} ({len(items)} files)")
            r = dst.upload(items, upload_id=uid or "", folder="", upload_name=new_name if not uid else "",
                           tmp_dir=work_dir)
            uid = r["upload_id"]
            dst.wait_processed(uid, timeout=3600)
            log(f"part {k + 1} of {len(batches)}: {len(items)} file(s) transferred")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return {"upload_id": uid, "files": len(files), "bytes": total}
