"""Shared blocks: browser store, results target (emingest.target), authors, HPC panel with SLURM and Galaxy."""
import json
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from emingest import browserstore as bs
from emingest import datasource as dsrc
from emingest import hpc as hpcmod
from emingest.target import ResultTarget
from mocks import TOKEN


@pytest.fixture(autouse=True)
def sync_hpc(monkeypatch):
    monkeypatch.setattr(hpcmod.HpcPanel, "synchronous", True)


def source(mock, tmp_path):
    p = dsrc.DataSource(work_dir=str(tmp_path / "w"))
    p.use_this_nomad(TOKEN, [mock.url], public_url="https://nomad.example.org/api/v1")
    return p


# ---------------------------------------------------------------------------------------------- browser store
def test_store_never_keeps_secrets_and_reads_request_cookies():
    st = bs.BrowserStore({"emd_target_x": urllib.parse.quote(json.dumps({"folders": ["a"]})), "other": "1"})
    assert st.get("target_x") == {"folders": ["a"]} and st.get("other") is None
    with pytest.raises(ValueError):
        st.set("api_token", "x")
    st.set("galaxy", {"url": "https://usegalaxy.eu", "api_key": "K", "password": "p", "history": "h"})
    assert st.get("galaxy") == {"url": "https://usegalaxy.eu", "history": "h"}
    assert st.widget.pending["galaxy"] == {"url": "https://usegalaxy.eu", "history": "h"}   # the browser writes it
    assert st.set("big", "x" * 5000) is False
    st.widget.loaded = {"authors": [{"name": "Ada Lovelace"}]}          # cookies read by the browser later
    assert st.get("authors") == [{"name": "Ada Lovelace"}]
    assert bs.remember_list(["b", "a"], "a") == ["a", "b"]


# ---------------------------------------------------------------------------------------------- results target
def test_target_same_nomad_names_readme_upload_and_remember(mock, tmp_path):
    src = source(mock, tmp_path)
    st = bs.BrowserStore()
    t = ResultTarget(src, store=st, app="inlineholo", what="reconstruction", default_folder="results/r1",
                     codes={"exp": "TEM", "meas": "Holo", "version": "FRWR"})
    assert t.w_where.value == "same" and t.signed_in and t.upload_id == "U1" and t.client is src.client
    assert t.authors.users()[0]["name"] == "Test User"                      # the signed-in user
    t.w_nc["proj"].value, t.w_nc["nameabr"].value, t.w_nc["sample"].value = "A01", "CTK", "STO film"
    assert t.file_name(".nxs", n=2, date="2026-12-21") == "A01_CTK_TEM_STO-film_Holo_20261221_002_FRWR.nxs"
    t.w_naming.value = False
    t.w_base.value = "STO focal series"
    assert t.base == "STO_focal_series" and t.file_name(".nxs") == "STO_focal_series.nxs"
    a = t.authors.rows[0]["w"]
    a["orcid"].value, a["email"].value = "0000-0002-1825-0097", "ada@example.org"
    md = t.readme("Exit wave of STO", "FRWR reconstruction", files=[("x.nxs", "exit wave")],
                  inputs=[("NOMAD U1/raw/a.dm3", "focal series")], parameters=[("iterations", 40)],
                  software="inlineHolo 0.4.0")
    assert "| iterations | 40 |" in md and "0000-0002-1825-0097" in md and "`x.nxs`: exit wave" in md
    f = tmp_path / "x.nxs"
    f.write_bytes(b"nx")
    t.upload([(str(f), "x.nxs")])
    assert mock.uploads["U1"]["results/r1/x.nxs"] == b"nx"
    mem = st.get("target_inlineholo")
    assert mem["folders"] == ["results/r1"] and mem["bases"] == ["STO_focal_series"] and not mem["naming"]
    assert st.get("naming_codes") == {"proj": "A01", "nameabr": "CTK"}
    assert st.get("authors")[0]["orcid"] == "0000-0002-1825-0097"
    assert "token" not in json.dumps(st.values).lower() and TOKEN not in json.dumps(st.values)
    # next time: suggestions and defaults from the browser
    t2 = ResultTarget(source(mock, tmp_path), store=st, app="inlineholo")
    assert t2.w_folder.options == ("results/r1",) and t2.w_nc["proj"].value == "A01" and not t2.w_naming.value
    t2.authors.rows[0]["w"]["name"].value = ""
    t2.authors.add({})["w"]["name"].value = "Test User"
    assert t2.authors.rows[-1]["w"]["email"].value == "ada@example.org"


def test_target_another_nomad_new_project(mock, tmp_path):
    src = source(mock, tmp_path)
    t = ResultTarget(src, store=bs.BrowserStore(), app="fit4dstem", default_folder="maps")
    t.w_where.value = "other"
    assert t.w_other.layout.display == "flex" and not t.signed_in and "connect" in t.w_status.value
    assert t.dest.w_inst.options[0][1] == dsrc.THIS                     # this NOMAD is offered there too
    assert t.dest.connect(url=mock.url, token=TOKEN)
    t.dest.select_project(None, "results of the fit")
    assert t.signed_in and t.new_project and t.differs
    f = tmp_path / "m.npz"
    f.write_bytes(b"m")
    r = t.upload([str(f)])
    assert r["upload_id"] != "U1" and mock.uploads[r["upload_id"]] == {"maps/m.npz": b"m"}
    assert mock.names[r["upload_id"]] == "results of the fit"
    assert t.store.get("target_fit4dstem")["where"] == "other"


# ---------------------------------------------------------------------------------------------- HPC: SLURM
class FakeCluster:
    instances = []

    def __init__(self, address, user="", trusted=None, timeout=20):
        self.host, self.user, self.label, self.connected = address, user, address + ":22", False
        FakeCluster.instances.append(self)

    def connect(self, password, code=""):
        assert password == "pw"
        self.connected = True

    def status(self, job):
        return f"JOBID {job} RUNNING"

    def cancel(self, job):
        return f"cancelled {job}"

    def close(self):
        self.connected = False


def test_hpc_slurm_login_submit_and_remembered_servers(tmp_path):
    st = bs.BrowserStore()
    started = []
    p = hpcmod.HpcPanel(app="fitlarbed", store=st, cluster_cls=FakeCluster, work_dir=str(tmp_path),
                        slurm_defaults={"partition": "gpu", "venv": "~/venvs/fitlarbed"}, job_name=lambda: "larbed_1",
                        on_submit=lambda c, panel: (started.append(c.host), panel.line("Submitted batch job 42")))
    p.w_host.value, p.w_user.value = "hpc.example.org", "ab123"
    p.b_submit.click()
    assert "enter your password" in p.w_msg.value and not started
    p.w_pass.value = "pw"
    p.b_submit.click()
    assert started == ["hpc.example.org"] and "Submitted batch job 42" in p.w_out.value and p.w_pass.value == ""
    p._status()
    assert "larbed_1 RUNNING" in p.w_out.value
    servers = st.get("hpc_servers")
    assert servers[0]["host"] == "hpc.example.org" and servers[0]["partition"] == "gpu"
    assert "pw" not in json.dumps(st.values)
    q = hpcmod.HpcPanel(app="fit4dstem", store=st, cluster_cls=FakeCluster)
    assert q.w_host.value == "hpc.example.org" and q.w_user.value == "ab123" and q.w_slurm["venv"].value == \
        "~/venvs/fitlarbed" and "ab123@hpc.example.org" in q.w_server.options[0][0]


# ---------------------------------------------------------------------------------------------- HPC: Galaxy
class MockGalaxy:
    def __init__(self):
        self.datasets, self.jobs, self.calls = {}, {}, []
        g = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj=None, raw=None):
                b = raw if raw is not None else json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def _route(self, method):
                u = urllib.parse.urlparse(self.path)
                parts = [x for x in u.path.split("/") if x][1:]
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                g.calls.append((method, "/".join(parts)))
                if self.headers.get("x-api-key") != "GKEY":
                    return self._send(401, {"err_msg": "no key"})
                if parts == ["users", "current"]:
                    return self._send(200, {"id": "u1", "username": "ada", "quota_percent": 3.0})
                if parts == ["histories"] and method == "GET":
                    return self._send(200, [{"id": "h0", "name": "old"}])
                if parts == ["histories"] and method == "POST":
                    return self._send(200, {"id": "h1", "name": json.loads(body)["name"]})
                if parts == ["tools", "fetch"]:
                    d = "d%d" % len(g.datasets)
                    g.datasets[d] = {"id": d, "state": "ok", "name": "url", "extension": "h5", "data": b"remote"}
                    return self._send(200, {"outputs": [{"id": d}]})
                if parts == ["tools"] and method == "GET":
                    return self._send(200, ["toolshed/fitlarbed_job/1.0"])
                if parts == ["tools"] and method == "POST":
                    if body.startswith(b"--"):                               # multipart: upload1
                        d = "d%d" % len(g.datasets)
                        data = body.split(b"\r\n\r\n")[-1].rsplit(b"\r\n--", 1)[0]
                        g.datasets[d] = {"id": d, "state": "ok", "name": "up", "extension": "txt", "data": data}
                        return self._send(200, {"outputs": [{"id": d}]})
                    req = json.loads(body)
                    g.last_run = req
                    out = "d%d" % len(g.datasets)
                    g.datasets[out] = {"id": out, "state": "ok", "name": "result", "extension": "txt",
                                       "data": b"fit result"}
                    g.jobs["j1"] = {"id": "j1", "state": "ok", "outputs": [out]}
                    return self._send(200, {"jobs": [{"id": "j1"}], "outputs": [{"id": out}]})
                if len(parts) == 2 and parts[0] == "tools":
                    return self._send(200, {"name": "fitLARBED job", "version": "1.0", "inputs": [
                        {"model_class": "DataToolParameter", "name": "job", "label": "job package"},
                        {"model_class": "IntegerToolParameter", "name": "epochs", "label": "epochs", "value": 10}]})
                if parts[:1] == ["datasets"] and len(parts) == 2:
                    return self._send(200, {k: v for k, v in g.datasets[parts[1]].items() if k != "data"})
                if parts[:1] == ["datasets"] and parts[2:] == ["display"]:
                    return self._send(200, raw=g.datasets[parts[1]]["data"])
                if parts[:1] == ["jobs"] and len(parts) == 2:
                    return self._send(200, g.jobs[parts[1]])
                if parts[:1] == ["jobs"] and parts[2:] == ["outputs"]:
                    return self._send(200, [{"dataset": {"id": i}} for i in g.jobs[parts[1]]["outputs"]])
                return self._send(404, {"err_msg": "nope"})

            def do_GET(self):
                self._route("GET")

            def do_POST(self):
                self._route("POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def test_hpc_galaxy_run_and_results_into_nomad(mock, tmp_path, no_proxy):
    g = MockGalaxy()
    src = source(mock, tmp_path)
    t = ResultTarget(src, app="fitlarbed", default_folder="galaxy_results")
    job = tmp_path / "job.zip"
    job.write_bytes(b"package")
    st = bs.BrowserStore()
    p = hpcmod.HpcPanel(app="fitlarbed", store=st, work_dir=str(tmp_path / "w"), target=t,
                        galaxy_inputs=lambda: [{"name": "job.zip", "path": str(job)}])
    p.w_kind.value = "galaxy"
    assert p.galaxy_run.layout.display == "flex" and p.slurm_settings.layout.display == "none"
    p.w_gurl.value, p.w_gkey.value = g.url, "GKEY"
    p.galaxy_connect()
    assert "signed in" in p.w_gconn.value and "ada" in p.w_gconn.value
    p.w_gq.value = "fitlarbed"
    p._galaxy_search()
    p.w_gtool.value = "toolshed/fitlarbed_job/1.0"
    p._galaxy_tool()
    assert [n for n, _k, _w in p._ginputs] == ["job", "epochs"] and p._ginputs[1][2].value == "10"
    p._ginputs[1][2].value = "25"
    p._galaxy_run()
    assert g.last_run["inputs"]["epochs"] == "25" and g.last_run["inputs"]["job"]["src"] == "hda"
    assert g.datasets[g.last_run["inputs"]["job"]["id"]]["data"] == b"package"      # uploaded from here
    p._galaxy_fetch()
    assert mock.uploads["U1"]["galaxy_results/result.txt"] == b"fit result"
    gm = st.get("galaxy")
    assert gm["url"] == g.url and gm["tools"]["fitlarbed"] == "toolshed/fitlarbed_job/1.0"
    assert "GKEY" not in json.dumps(st.values)
    g.server.shutdown()


def test_fingerprint_box_is_below_the_message():
    """The box to confirm the host key comes right after the message that asks for it, not among the settings."""
    from emingest.hpc import HpcPanel

    p = HpcPanel(app="test")

    def inside(box, w):
        return box is w or any(inside(c, w) for c in getattr(box, "children", ()))
    rows = list(p.slurm_run.children)
    i = next(k for k, r in enumerate(rows) if inside(r, p.w_msg))
    assert inside(rows[i + 1], p.w_trust) and not inside(p.slurm_settings, p.w_trust)
