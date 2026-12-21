# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""A small client of the Galaxy API (https://usegalaxy.eu and other Galaxy servers), for the HPC block
(:mod:`emingest.hpc`): histories, data sets (from a URL -- e.g. a NOMAD file with a signature token -- or uploaded
from here), tools and their inputs, running a tool or a workflow, the state of the jobs, and downloading outputs.

Authentication: the API key of the user (Galaxy: User → Preferences → Manage API Key), sent as ``x-api-key``.  It is
kept in memory only.  Only the standard library is used.
"""
from __future__ import annotations

import io
import json
import mimetypes
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

SERVERS = [("usegalaxy.eu (Europe)", "https://usegalaxy.eu"), ("usegalaxy.org (USA)", "https://usegalaxy.org"),
           ("usegalaxy.org.au (Australia)", "https://usegalaxy.org.au")]
DONE = ("ok", "error", "deleted", "failed", "paused", "deleting", "deleted_new", "skipped", "cancelled")


class GalaxyError(RuntimeError):
    pass


class _Multipart(io.RawIOBase):
    """A multipart/form-data body read in pieces (the file is not read into memory)."""

    def __init__(self, fields, name, path, filename):
        self.boundary = uuid.uuid4().hex
        head = b"".join(f"--{self.boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
                        for k, v in fields.items())
        ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        head += (f"--{self.boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{filename}\"\r\n"
                 f"Content-Type: {ctype}\r\n\r\n").encode()
        self.parts = [io.BytesIO(head), open(path, "rb"), io.BytesIO(f"\r\n--{self.boundary}--\r\n".encode())]
        self.length = len(head) + os.path.getsize(path) + len(self.parts[2].getvalue())
        self.sent, self.progress = 0, None

    def readable(self):
        return True

    def read(self, n=-1):
        n = 1 << 20 if n is None or n < 0 else n
        while self.parts:
            b = self.parts[0].read(n)
            if b:
                self.sent += len(b)
                if self.progress:
                    self.progress(self.sent, self.length)
                return b
            self.parts.pop(0).close()
        return b""


class GalaxyClient:
    def __init__(self, url, key="", timeout=120, opener=None):
        url = str(url or "").strip().rstrip("/")
        if url and not url.startswith(("http://", "https://")):
            url = "https://" + url
        self.url = url[:-4] if url.endswith("/api") else url
        self.key = (key or "").strip()
        self.timeout = timeout
        self.opener = opener or urllib.request.urlopen

    # ------------------------------------------------------------------ requests
    def _req(self, method, path, params=None, body=None, data=None, ctype=None, raw=False, timeout=None):
        url = self.url + "/api" + path + ("?" + urllib.parse.urlencode(params) if params else "")
        headers = {"Accept": "application/json"}
        if self.key:
            headers["x-api-key"] = self.key
        if body is not None:
            data, ctype = json.dumps(body).encode(), "application/json"
        if ctype:
            headers["Content-Type"] = ctype
        if hasattr(data, "length"):
            headers["Content-Length"] = str(data.length)
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            r = self.opener(req, timeout=timeout or self.timeout)
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read().decode() or "{}").get("err_msg") or e.reason
            except Exception:  # noqa: BLE001
                msg = e.reason
            hint = {401: " (check the API key)", 403: " (not allowed with this API key)",
                    404: " (not found on this Galaxy)"}.get(e.code, "")
            raise GalaxyError(f"Galaxy answered {e.code}: {msg}{hint}") from None
        except urllib.error.URLError as e:
            raise GalaxyError(f"{self.url} is not reachable ({e.reason})") from None
        if raw:
            return r                      # the caller reads and closes it
        with r:
            t = r.read()
        return json.loads(t.decode() or "null")

    # ------------------------------------------------------------------ user, histories
    def me(self):
        u = self._req("GET", "/users/current")
        if not u or not u.get("id"):
            raise GalaxyError("not signed in: enter your Galaxy API key (User → Preferences → Manage API Key)")
        return u

    def histories(self):
        return [h for h in self._req("GET", "/histories", {"keys": "id,name,update_time,count"}) or []
                if isinstance(h, dict)]

    def create_history(self, name):
        return self._req("POST", "/histories", body={"name": name})

    def contents(self, history_id):
        return [d for d in self._req("GET", f"/histories/{history_id}/contents",
                                     {"v": "dev", "keys": "id,name,state,extension,hid,history_content_type,deleted"})
                or [] if not d.get("deleted")]

    # ------------------------------------------------------------------ data sets
    def from_url(self, history_id, url, name, ext="auto"):
        """A data set fetched by Galaxy from ``url`` (e.g. a NOMAD raw file with a signature token)."""
        r = self._req("POST", "/tools/fetch", body={
            "history_id": history_id,
            "targets": [{"destination": {"type": "hdas"},
                         "elements": [{"src": "url", "url": url, "name": name, "ext": ext, "dbkey": "?"}]}]})
        return self._outputs(r)[0]

    def upload(self, history_id, path, name=None, ext="auto", progress=None):
        """A data set uploaded from a local file (streamed; for large files prefer :meth:`from_url`)."""
        name = name or os.path.basename(path)
        inputs = {"files_0|NAME": name, "files_0|type": "upload_dataset", "file_type": ext, "dbkey": "?"}
        body = _Multipart({"tool_id": "upload1", "history_id": history_id, "inputs": json.dumps(inputs)},
                          "files_0|file_data", path, name)
        body.progress = progress
        r = self._req("POST", "/tools", data=body, ctype=f"multipart/form-data; boundary={body.boundary}",
                      timeout=max(self.timeout, 3600))
        return self._outputs(r)[0]

    @staticmethod
    def _outputs(r):
        outs = (r or {}).get("outputs") or []
        if not outs:
            raise GalaxyError("Galaxy did not create the data set: " + json.dumps(r)[:300])
        return outs

    def dataset(self, dataset_id):
        return self._req("GET", f"/datasets/{dataset_id}")

    def wait(self, dataset_ids, timeout=3600, callback=None, stop=None):
        """Wait until the data sets are no longer queued / running; returns {id: state}."""
        t0, states = time.time(), {}
        while True:
            states = {i: (self.dataset(i) or {}).get("state", "?") for i in dataset_ids}
            if callback:
                callback(states)
            if all(s in DONE for s in states.values()):
                return states
            if stop and stop():
                raise InterruptedError
            if time.time() - t0 > timeout:
                raise GalaxyError(f"still not finished after {timeout} s: {states}")
            time.sleep(5)

    def download(self, dataset_id, dest_dir, name=None, progress=None):
        d = self.dataset(dataset_id) or {}
        name = name or d.get("name") or dataset_id
        if d.get("extension") and "." not in name:
            name += "." + d["extension"]
        name = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
        os.makedirs(dest_dir, exist_ok=True)
        path = os.path.join(dest_dir, name)
        r = self._req("GET", f"/datasets/{dataset_id}/display", {"to_ext": d.get("extension") or "data"}, raw=True,
                      timeout=max(self.timeout, 3600))
        size, got = int(r.headers.get("Content-Length") or 0), 0
        with r, open(path + ".part", "wb") as fh:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                fh.write(b)
                got += len(b)
                if progress:
                    progress(got, size)
        os.replace(path + ".part", path)
        return path

    # ------------------------------------------------------------------ tools, workflows
    def search_tools(self, query):
        """[(id, name)] of the tools found for ``query``."""
        ids = self._req("GET", "/tools", {"q": query}) or []
        out = []
        for t in ids[:30]:
            tid = t if isinstance(t, str) else t.get("id")
            if tid:
                out.append(tid)
        return out

    def tool(self, tool_id):
        return self._req("GET", f"/tools/{urllib.parse.quote(tool_id, safe='')}", {"io_details": "true"})

    @staticmethod
    def tool_inputs(tool):
        """[(name, label, kind, default)] of the top-level inputs of a tool: kind "data" (data set / collection)
        or "value" (text, number, select, boolean)."""
        out = []

        def walk(inputs, prefix=""):
            for p in inputs or []:
                t = p.get("model_class", "")
                name = prefix + p.get("name", "")
                if t in ("DataToolParameter", "DataCollectionToolParameter"):
                    out.append((name, p.get("label") or name, "data", None))
                elif t in ("Conditional",):
                    test = p.get("test_param") or {}
                    out.append((f"{name}|{test.get('name')}", test.get("label") or test.get("name"), "value",
                                test.get("value")))
                    case = next((c for c in p.get("cases") or [] if c.get("value") == test.get("value")), None)
                    if case:
                        walk(case.get("inputs"), f"{name}|")
                elif t == "Section":
                    walk(p.get("inputs"), f"{name}|")
                elif t == "Repeat":
                    continue
                elif "name" in p:
                    out.append((name, p.get("label") or name, "value", p.get("value")))
        walk((tool or {}).get("inputs"))
        return out

    def run_tool(self, history_id, tool_id, inputs):
        """Run a tool; ``inputs``: {name: value} with data sets as {"src": "hda", "id": ...}.  Returns
        dict(jobs, outputs)."""
        r = self._req("POST", "/tools", body={"tool_id": tool_id, "history_id": history_id, "inputs": inputs})
        if not (r or {}).get("jobs"):
            raise GalaxyError("the tool did not start: " + json.dumps(r)[:300])
        return r

    def workflows(self):
        return [w for w in self._req("GET", "/workflows") or [] if isinstance(w, dict)]

    def invoke(self, workflow_id, history_id, inputs):
        """Run a workflow; ``inputs``: {step index or label: {"src": "hda", "id": ...}}."""
        return self._req("POST", f"/workflows/{workflow_id}/invocations",
                         body={"history_id": history_id, "inputs": inputs, "inputs_by": "step_index|step_uuid|name"})

    def job(self, job_id):
        return self._req("GET", f"/jobs/{job_id}", {"full": "true"})

    def job_outputs(self, job_id):
        return [o.get("dataset") or o for o in self._req("GET", f"/jobs/{job_id}/outputs") or []]

    def cancel(self, job_id):
        return self._req("DELETE", f"/jobs/{job_id}")

    def history_url(self, history_id):
        return f"{self.url}/histories/view?id={history_id}"
