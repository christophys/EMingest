# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""The app (headless), the dashboard page and server, the NOMAD entry points and the conversion action on a real
Temporal server (Temporal CLI dev server; skipped if not available) with a local folder as the upload."""
import asyncio
import json
import os
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
import yaml
from conftest import full_meta
from mocks import ELAB_KEY, TOKEN, MockNomad
from test_core import KINDS, _elab_fixture

from emingest.app import ACTION_ID, App


def _fill(app, m):
    app.set_meta(m)
    assert "all required and recommended" in app.w_check.value, app.w_check.value


def test_app_local_conversion_and_upload(mock, tem_files, tmp_path):
    app = App(work_dir=str(tmp_path / "w"), server_mode=False, nomad_url=mock.url, token=TOKEN)
    assert app.add_local(tem_files) == len(KINDS)
    assert app.wait_inspected()
    assert {n: app.kind(f) for n, f in app.files.items()} == KINDS
    app.w_sel.value = ("notes.pdf",)
    app.w_kind.value = "other"
    app._set_kind()
    assert app.files["notes.pdf"]["kind_user"] == "other"
    assert "missing (required)" in app.w_check.value
    _fill(app, full_meta())
    assert app.get_meta()["sample"]["history"] == "<p>FIB lift-out, 2 kV cleaning</p>"
    assert app.connect() and app.w_banner.value == "" and "signed in to" in app.w_conn_status.value
    assert app.source.box in app.tabs.children[0].children and app.target.box in app.tabs.children[3].children
    app.source.w_proj.value = "U1"
    app.w_conv.value = "local"
    app.push()
    assert "✔" in app.w_push_status.value, app.w_push_status.value
    up = mock.uploads["U1"]
    f = "tem/STO_session"
    assert {f"{f}/original_data/{n}" for n in KINDS} <= set(up)         # originals in their subfolder
    for n in ("STO_session.archive.yaml", "STO_session.eln_data.yaml", "STO_session.nxem.archive.yaml",
              "STO_session.workflow.archive.yaml", "scan4d.nxs", "eels.nxs", "focal.nxs"):
        assert f"{f}/{n}" in up, n                                        # NXem files: main folder
    assert not any("/nxem/" in p for p in up)
    eln = yaml.safe_load(up[f"{f}/STO_session.archive.yaml"])["data"]
    assert eln["m_def"].endswith("ELNMeasurement")                                          # core schema
    smp = yaml.safe_load(up[f"{f}/STO_session.sample.archive.yaml"])["data"]            # base section CompositeSystem
    assert smp["m_def"].endswith("ELNSample") and "FIB lift-out" in smp["description"]
    assert {c["element"] for c in smp["elemental_composition"]} == {"Sr", "Ti", "O"}
    assert eln["samples"][0]["reference"].endswith("STO_session.sample.archive.yaml#/data")
    assert eln["instruments"][0]["reference"].endswith("STO_session.instrument.archive.yaml#/data")
    assert [r["name"] for r in eln["results"]] and all(r["name"].endswith(".nxs") for r in eln["results"])
    assert "<svg" in app.w_result.value and "✔ ok" in app.w_result.value
    assert not [d for d in os.listdir(tmp_path / "w") if d.startswith("out_")]


def test_app_elabftw_import_and_action(mock, elab_server, tem_files, tmp_path):
    _elab_fixture(elab_server, tem_files)
    started = []

    def start(q, b):
        started.append(json.loads(b))
        return 200, {"action_instance_id": "inst-1"}
    mock.extra[("POST", f"actions/{ACTION_ID}/start")] = start
    mock.extra[("GET", "actions/inst-1/status")] = lambda q, b: (200, {"status": "COMPLETED"})
    mock.extra[("GET", "actions/inst-1/result")] = lambda q, b: (200, {"message": "2 of 2 file(s) converted"})
    mock.extra[("GET", "users/me")] = lambda q, b: (200, {"user_id": "u1", "name": "Ada Lovelace"})
    app = App(work_dir=str(tmp_path / "w"), server_mode=True, nomad_url=mock.url, token=TOKEN, in_nomad=True)
    assert app.connect() and app.w_banner.value == "" and "Ada Lovelace" in app.w_conn_status.value
    assert "Drop files here" in app.source.w_drop.template
    from emingest.nomad_project import NEW
    assert app.source.w_proj.value == NEW
    app.source.w_proj_name.value = "STO EELS"
    assert app._user_rows[0]["w"]["name"].value == "Ada Lovelace"
    app.add_local(tem_files)                                    # server mode: not possible
    assert not app.files
    app.w_el_url.value = f"{elab_server.base}/experiments.php?mode=view&id=42"
    app.w_el_key.value = ELAB_KEY
    assert app._elab_fetch() and "STO EELS session" in app.w_el_preview.value
    assert "2 attachment(s)" in app.w_el_status.value
    app.rte[("entry", "experiment_description")].value = "<p>my own notes</p>"
    app._elab_apply()
    m = app.get_meta()
    assert m["entry"]["experiment_description"].startswith("<p>my own notes</p>") and "EELS" in \
        m["entry"]["experiment_description"]
    assert m["sample"]["chemical_formula"] == "SrTiO3" and m["instrument"]["voltage_kV"] == "300.0"
    assert [u["name"] for u in m["users"]] == ["Ada Lovelace"]
    assert m["source"]["elabftw_id"] == 42
    app._elab_download()
    assert app.wait_inspected() and set(app.files) == {"eels.msa", "notes.txt"}
    assert app.files["eels.msa"]["kind"] == "spectrum" and app.files["eels.msa"]["source"] == "elabFTW"
    app.mw[("instrument", "model")].value = "ARM200F"
    app.mw[("sample", "is_simulation")].value = False
    app.w_folder.value = "tem/elab42"
    assert app.w_conv.value == "action" and app.w_schema.value
    app.push()
    assert "✔" in app.w_push_status.value, app.w_push_status.value
    new = [u for u in mock.uploads if u != "U1"][0]
    assert mock.names[new] == "STO EELS" and app.source.w_proj.value == new
    assert {"tem/elab42/original_data/eels.msa", "tem/elab42/original_data/notes.txt",
            "tem/elab42/STO_EELS_session.archive.yaml"} <= set(mock.uploads[new])
    eln = yaml.safe_load(mock.uploads[new]["tem/elab42/STO_EELS_session.archive.yaml"])["data"]
    assert eln["m_def"] == "emingest_nomad.schema_packages.tem.ELNTEMExperiment"
    assert eln["elabftw_entry"].endswith("experiments.php?mode=view&id=42") and eln["samples"][0]["name"] == \
        "STO lamella 12"
    smp = yaml.safe_load(mock.uploads[new]["tem/elab42/STO_EELS_session.sample.archive.yaml"])["data"]
    assert smp["m_def"] == "emingest_nomad.schema_packages.tem.TEMSample" and smp["name"] == "STO lamella 12"
    assert started == [{"data": {"upload_id": new, "folder": "tem/elab42",
                                 "files": ["tem/elab42/original_data/eels.msa", "tem/elab42/original_data/notes.txt"],
                                 "output_folder": "tem/elab42",
                                 "eln_data": "tem/elab42/STO_EELS_session.eln_data.yaml",
                                 "eln_entry": "tem/elab42/STO_EELS_session.archive.yaml", "name": "STO_EELS_session",
                                 "max_file_gb": 20.0}}]
    assert "completed" in app.w_result.value and "2 of 2" in app.w_result.value
    assert not any("nxem/" in p for p in mock.uploads[new])     # converted by the action


def test_required_metadata_block_the_upload(mock, tem_files, tmp_path):
    app = App(work_dir=str(tmp_path / "w"), nomad_url=mock.url, token=TOKEN)
    app.add_local(os.path.join(tem_files, "eels.msa"))
    app.push()
    assert "required metadata missing" in app.w_push_status.value and not mock.bodies
    app.w_force.value = True
    app.w_conv.value = "none"
    app.push()
    assert "✔" in app.w_push_status.value and mock.bodies


def test_dashboard_page_session(mock, tmp_path, monkeypatch):
    pytest.importorskip("solara")
    pytest.importorskip("nomad.config")
    from emingest_nomad.dashboards.page import api_candidates, make_app, nomad_token
    assert nomad_token({"Authorization": "Bearer%20abc"}) == "abc"
    assert "https://oasis.example.org/nomad-oasis/api/v1" in api_candidates(
        {"host": ["oasis.example.org"], "x-forwarded-proto": ["https"]}, "/nomad-oasis/dashboards/emingest")
    mock.extra[("GET", "users/me")] = lambda q, b: (200, {"user_id": "u1", "name": "Ada Lovelace"})
    monkeypatch.setenv("EMINGEST_NOMAD_API", mock.url)
    a = make_app({"Authorization": "Bearer " + TOKEN}, {}, "/nomad-oasis/dashboards/emingest",
                 work_dir=str(tmp_path / "w"))
    from emingest.datasource import THIS
    assert a.w_banner.value == "" and a.source.w_inst.value == THIS and a.source.signed_in
    assert "this NOMAD" in a.source.w_inst.options[0][0] and "Ada Lovelace" in a.source.w_conn.value
    assert a.source.w_drop is not None and a.in_nomad and a.w_conv.value == "action"
    b = make_app({}, {}, "/x/dashboards/emingest", work_dir=str(tmp_path / "w2"))
    assert "Not signed in" in b.w_banner.value


def test_dashboard_internal_api_and_public_links(mock, tmp_path, monkeypatch):
    """Transfers go to the app inside the server (no proxy limits), links use the address of the browser."""
    pytest.importorskip("solara")
    pytest.importorskip("nomad.config")
    from emingest_nomad.dashboards.page import api_candidates, make_app
    headers = {"host": ["oasis.example.org"], "x-forwarded-proto": ["https"]}
    monkeypatch.delenv("EMINGEST_NOMAD_API", raising=False)
    c = api_candidates(headers, "/backend/dashboards/emingest")
    assert c[:2] == ["http://localhost:8000/backend/api/v1", "https://oasis.example.org/backend/api/v1"]
    mock.extra[("GET", "users/me")] = lambda q, b: (200, {"user_id": "u1", "name": "Ada Lovelace"})
    monkeypatch.setenv("EMINGEST_INTERNAL_API", mock.url)          # the mock plays the app inside the server
    a = make_app({"Authorization": "Bearer " + TOKEN}, headers, "/backend/dashboards/emingest",
                 work_dir=str(tmp_path / "w"))
    assert a.client.url == mock.url.rstrip("/")
    assert "oasis.example.org" in a.w_conn_status.value and "127.0.0.1" not in a.w_conn_status.value
    assert a.client.gui_url("U1") == "https://oasis.example.org/backend/gui/user/uploads/upload/id/U1"
    assert a.source.public_url == "https://oasis.example.org/backend/api/v1"


def test_dashboard_server_mounted():
    pytest.importorskip("fastapi")
    pytest.importorskip("solara")
    pytest.importorskip("nomad.config")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from emingest_nomad.dashboards.server import create_app
    outer = FastAPI()
    outer.mount("/nomad-oasis/dashboards/emingest", create_app())
    cl = TestClient(outer)
    for _ in range(240):
        if cl.get("/nomad-oasis/dashboards/emingest/healthz").json()["status"] == "ok":
            break
        time.sleep(0.5)
    assert cl.get("/nomad-oasis/dashboards/emingest/healthz").json()["status"] == "ok"
    r = cl.get("/nomad-oasis/dashboards/emingest/")
    assert r.status_code == 200 and "/nomad-oasis/dashboards/emingest/static" in r.text


def test_entry_points():
    pytest.importorskip("nomad.config")
    from importlib.metadata import entry_points
    eps = {e.name: e for e in entry_points(group="nomad.plugin") if e.value.startswith("emingest")}
    assert set(eps) == {"emingest_dashboard", "emingest_schema", "emingest_nxem_conversion", "emingest_nxem_authors"}
    from nomad.normalizing import Normalizer
    assert isinstance(eps["emingest_nxem_authors"].load().load(), Normalizer)
    act = eps["emingest_nxem_conversion"].load()
    a = act.load()
    assert a.workflow.__name__ == "ConversionWorkflow" and len(a.activities) == 4
    assert eps["emingest_dashboard"].load().id_url_safe == "emingest"
    assert eps["emingest_schema"].load().load().name.startswith("emingest_nomad")
    assert "tem" in [e.name for e in entry_points(group="pynxtools.reader")]


# ------------------------------------------------------------------------------------------------ Temporal
def _cli():
    for c in (os.environ.get("TEMPORAL_CLI"), shutil.which("temporal"), "/home/claude/temporal/temporal"):
        if c and os.path.isfile(c):
            return c
    return None


@pytest.fixture(scope="module")
def temporal():
    pytest.importorskip("temporalio")
    from temporalio.contrib.pydantic import pydantic_data_converter
    from temporalio.testing import WorkflowEnvironment
    try:
        env = asyncio.new_event_loop().run_until_complete(
            WorkflowEnvironment.start_local(data_converter=pydantic_data_converter, dev_server_existing_path=_cli()))
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"no Temporal dev server: {e}")
    yield env
    asyncio.new_event_loop().run_until_complete(env.shutdown())


def _run(temporal, root, inp):
    from temporalio.client import Client
    from temporalio.contrib.pydantic import pydantic_data_converter
    from temporalio.worker import Worker

    from emingest_nomad.workflows import backend
    from emingest_nomad.workflows.activities import (
        cleanup_conversion,
        convert_files,
        publish_conversion,
        stage_conversion,
    )
    from emingest_nomad.workflows.conversion_workflow import ConversionWorkflow
    backend.set_backend(backend.LocalBackend(str(root), writers={"U1": {"me"}}))

    async def go():
        client = await Client.connect(temporal.client.service_client.config.target_host,
                                      data_converter=pydantic_data_converter)
        async with Worker(client, task_queue="cpu-task-queue", workflows=[ConversionWorkflow],
                          activities=[stage_conversion, convert_files, publish_conversion, cleanup_conversion],
                          activity_executor=ThreadPoolExecutor(4)):
            return await client.execute_workflow(ConversionWorkflow.run, inp, id=f"emingest-{uuid.uuid4()}",
                                                 task_queue="cpu-task-queue")
    return asyncio.new_event_loop().run_until_complete(go())


@pytest.fixture
def upload(tem_files, tmp_path):
    """Upload U1 as the dashboard leaves it: ELN + eln_data.yaml in tem/s1, the data files in tem/s1/original_data
    (no conversion)."""
    from emingest import eln, formats
    root = tmp_path / "uploads"
    d = root / "U1" / "tem" / "s1"
    (d / "original_data").mkdir(parents=True)
    for n in KINDS:
        shutil.copy(os.path.join(tem_files, n), d / "original_data" / n)
    infos = [formats.inspect_file(str(d / "original_data" / n)) for n in sorted(KINDS)]
    fl = [dict(path="tem/s1/original_data/" + i["name"], kind=i["kind"], format=i["format"], shape=i["shape"],
               size=i["size"]) for i in infos]
    eln.write_eln(str(d), "s1", full_meta(), fl, prefix="tem/s1")
    return root


def test_action_workflow(temporal, upload):
    from temporalio.client import WorkflowFailureError

    from emingest_nomad.workflows.models import ConversionInput
    res = _run(temporal, upload, ConversionInput(upload_id="U1", user_id="me", folder="tem/s1/original_data",
                                                 max_file_gb=1.0))
    d = upload / "U1" / "tem" / "s1"
    assert res.converted == len(KINDS) - 1 and res.failed == 0, res.message
    assert sorted(n for n in os.listdir(d) if n.endswith(".nxs")) == \
        sorted(n.rsplit(".", 1)[0] + ".nxs" for n in KINDS if n != "notes.pdf")       # main folder
    assert "tem/s1/s1.workflow.archive.yaml" in res.files and "tem/s1/scan4d.nxs" in res.files
    conv = yaml.safe_load((d / "s1.nxem.archive.yaml").read_text())["data"]
    assert conv["eln_entry"] == "../upload/archive/mainfile/tem/s1/s1.archive.yaml#/data"
    assert {c["status"] for c in conv["conversions"]} == {"ok"}
    wf = yaml.safe_load((d / "s1.workflow.archive.yaml").read_text())["workflow2"]
    assert wf["inputs"][0]["name"] == "metadata (ELN)" and any(
        i["section"].endswith("s1.archive.yaml#/data/data_files/0") for i in wf["inputs"])
    import h5py
    with h5py.File(d / "tilt.nxs") as f:
        assert f["entry1/sample/name"][()] == b"STO lamella"
    assert not (upload / "_work").exists() or not os.listdir(upload / "_work")
    # explicit files, other output folder; no access for other users
    res = _run(temporal, upload, ConversionInput(upload_id="U1", user_id="me", files=["tem/s1/original_data/eels.msa"],
                                                 output_folder="nx2", name="eels_only"))
    assert res.converted == 1 and (upload / "U1" / "nx2" / "eels.nxs").exists()
    assert (d / "eels_only.workflow.archive.yaml").exists()
    with pytest.raises(WorkflowFailureError):
        _run(temporal, upload, ConversionInput(upload_id="U1", user_id="intruder", folder="tem/s1"))
    with pytest.raises(WorkflowFailureError):
        _run(temporal, upload, ConversionInput(upload_id="U1", user_id="me", folder="nothing/here"))


def test_session_folders_on_data_disk_and_stale_removed(tmp_path, monkeypatch):
    """Session folders go to DASHBOARD_WORK_DIR / NOMAD's tmp folder (data disk), not /tmp of the container;
    folders of sessions that ended without cleanup are removed after DASHBOARD_SESSION_MAX_AGE_H."""
    import time as _t

    from emingest_nomad.dashboards import page
    monkeypatch.setenv("DASHBOARD_WORK_DIR", str(tmp_path / "work"))
    old = tmp_path / "work" / "emingest_old"
    (old / "files").mkdir(parents=True)
    (old / "files" / "big.dm4").write_bytes(b"x")
    t = _t.time() - 30 * 3600
    for p in (old / "files" / "big.dm4", old / "files", old):
        os.utime(p, (t, t))
    fresh = tmp_path / "work" / "emingest_fresh"
    fresh.mkdir()
    other = tmp_path / "work" / "fit4dstem_x"
    other.mkdir()
    os.utime(other, (t, t))
    d = page.session_dir("emingest_")
    assert os.path.dirname(d) == str(tmp_path / "work")
    assert not old.exists() and fresh.exists() and other.exists()      # only stale folders of this dashboard


def test_connect_accepts_the_nomad_address(mock, tmp_path):
    """The address of the NOMAD (as in the browser) is enough: its API path is found; text that is no address
    gets a clear message instead of an urllib error."""
    from emingest.datasource import CUSTOM, api_url_candidates
    assert api_url_candidates("https://nomad.physik.hu-berlin.de/")[0] == \
        "https://nomad.physik.hu-berlin.de/backend/api/v1"
    assert "http://localhost:8000/nomad-oasis/api/v1" in api_url_candidates("http://localhost:8000/nomad-oasis/gui/v2/")
    assert api_url_candidates("https://x.org/backend/api/v1/uploads") == ["https://x.org/backend/api/v1"]
    assert api_url_candidates("production") == ["production"]
    app = App(work_dir=str(tmp_path / "w"))
    app.source.w_inst.value = CUSTOM
    app.source.w_custom.value = "Not signed in to NOMAD: open the dashboard"
    assert not app.connect() and "not connected" in app.w_banner.value
    root = mock.url.split("/api/v1")[0]
    app.source.w_token.value = TOKEN
    app.source.w_custom.value = root + "/"
    assert app.connect(), app.w_banner.value
    assert app.client.url.endswith("/api/v1")


def test_action_stop_limit_and_retry(mock, tem_files, tmp_path, monkeypatch):
    """A conversion on the NOMAD worker that hangs: stopped by the time limit (then converted here), stopped by
    the user, and retried there or here."""
    starts, stops, status = [], [], {"s": "RUNNING"}

    def start(q, b):
        starts.append(json.loads(b))
        return 200, {"action_instance_id": f"inst-{len(starts)}"}
    mock.extra[("POST", f"actions/{ACTION_ID}/start")] = start
    for i in range(1, 6):
        mock.extra[("GET", f"actions/inst-{i}/status")] = lambda q, b: (200, {"status": status["s"]})
        mock.extra[("GET", f"actions/inst-{i}/result")] = lambda q, b: (200, {"message": "converted"})
        mock.extra[("POST", f"actions/inst-{i}/stop")] = lambda q, b, i=i: (stops.append(i), (200, {}))[1]
    app = App(work_dir=str(tmp_path / "w"), nomad_url=mock.url, token=TOKEN, in_nomad=True)
    assert app.connect()
    app.add_local(os.path.join(tem_files, "eels.msa"))
    app.wait_inspected()
    app.w_force.value = True
    app.w_conv.value = "action"
    app.w_folder.value = "tem/hang"
    app.source.w_proj.value = "U1"
    app.w_action_limit.value = 0
    import emingest.app as ea
    orig = ea.App._poll_action

    def fast(self, iid, every=5, timeout=60, limit=None):                # poll fast; limit 0.5 s
        return orig(self, iid, every=0.1, timeout=timeout, limit=0.5 if limit else None)
    monkeypatch.setattr(ea.App, "_poll_action", fast)
    # 1. the user stops the hanging action -> retry buttons
    import threading
    th = threading.Thread(target=app.push)
    th.start()
    for _ in range(200):
        if starts:
            break
        time.sleep(0.05)
    time.sleep(0.5)
    assert not app.w_stop.disabled
    app.stop_conversion()
    th.join(20)
    assert stops == [1] and app.w_retry_box.layout.display == "" and "stopped" in app.w_result.value
    assert not any(p.endswith(".nxs") for p in mock.uploads["U1"])
    # 2. retry on the worker, which now completes
    status["s"] = "COMPLETED"
    app.retry("action")
    assert len(starts) == 2 and starts[1] == starts[0] and app.steps._get("action")["state"] == "done"
    # 3. retry here: the NXem file is added, the data file is not uploaded again
    n_bodies = len(mock.bodies)
    app.retry("local")
    nx = [p for p in mock.uploads["U1"] if p.startswith("tem/hang/") and p.endswith(".nxs")]
    assert nx and len(mock.bodies) == n_bodies + 1, app.w_push_status.value
    assert "converted here" in app.w_result.value
    # 4. the time limit: stopped after the limit, then converted here automatically
    status["s"] = "RUNNING"
    for p in nx:
        del mock.uploads["U1"][p]
    app.w_action_limit.value = 1
    app.push()
    assert stops[-1] == len(starts) and app.steps._get("action")["state"] == "warning"
    assert any(p.startswith("tem/hang/") and p.endswith(".nxs") for p in mock.uploads["U1"])


def test_local_conversion_can_be_stopped(tmp_path, tem_files):
    from emingest import convert
    slow = tmp_path / "slow.py"
    slow.write_text("import time\ntime.sleep(30)\n")
    t0 = time.time()
    rc, _log, why = convert._run([__import__("sys").executable, str(slow)], dict(os.environ),
                                 stop=lambda: time.time() - t0 > 0.5)
    assert why == "stopped" and time.time() - t0 < 5


def test_app_upload_into_another_nomad(mock, tem_files, tmp_path):
    """Data taken from a project of one NOMAD (tab 1), the data set uploaded into another NOMAD (tab 4): the files
    of the first project are uploaded again (copied); folder, codes and authors are remembered in the browser."""
    other = MockNomad()
    try:
        app = App(work_dir=str(tmp_path / "w"), server_mode=False, nomad_url=mock.url, token=TOKEN)
        assert app.add_local(tem_files) == len(KINDS)
        assert app.wait_inspected()
        _fill(app, full_meta())
        assert app.connect()
        app.source.w_proj.value = "U1"
        with app.lock:                                        # one file came from the project of tab 1
            first = next(iter(app.files))
            app.files[first].update(nomad_path=f"raw/{first}", nomad_upload="U1")
        t = app.target
        t.w_where.value = "other"
        assert t.dest.connect(url=other.url, token=TOKEN)
        t.dest.select_project(None, "copy of the session")
        assert t.differs and app.out is t.dest.client
        app.w_conv.value = "local"
        app.push()
        assert "✔" in app.w_push_status.value, app.w_push_status.value
        uid = next(u for u in other.uploads if u != "U1")
        up = other.uploads[uid]
        assert other.names[uid] == "copy of the session"
        assert f"tem/STO_session/original_data/{first}" in up               # copied from the first NOMAD
        assert "tem/STO_session/STO_session.archive.yaml" in up and not any(p.startswith("tem/") for p in
                                                                            mock.uploads["U1"])
        mem = app.store.get("target_emingest")
        assert mem["where"] == "other" and "tem/STO_session" in mem["folders"]
        assert app.store.get("authors")[0]["name"]
    finally:
        other.server.shutdown()


def test_transfer_of_nxem_files_to_another_nomad(mock, tmp_path):
    """NXem files of one NOMAD (tab 1) moved to another NOMAD without conversion: metadata from the files (updated on
    the way), the files in the data-set folder itself, a new ELN entry, no folder of original data."""
    import h5py

    from mocks import _nxem, _wait

    from emingest import metadata as md
    other = MockNomad()
    try:
        app = App(work_dir=str(tmp_path / "w"), server_mode=False, nomad_url=mock.url, token=TOKEN)
        assert app.connect()
        app.add_local(_nxem(str(tmp_path / "scan1.nxs")))
        assert app.wait_inspected()
        assert _wait(lambda: app.w_conv.value == "none" and app.target.w_where.value == "other")
        m = app.get_meta()
        m["entry"]["experiment_alias"] = "BTO/STO interface, HRSTEM (re-evaluated)"     # updated on the way
        _fill(app, md.merge(full_meta(), m, overwrite=True))
        app.w_naming.value = False
        t = app.target
        assert t.dest.connect(url=other.url, token=TOKEN)
        t.dest.select_project(None, "transferred")
        t.w_folder.value = "EM/transfer"
        app.push()
        assert "✔" in app.w_push_status.value, app.w_push_status.value
        uid = next(u for u in other.uploads if u != "U1")
        up = other.uploads[uid]
        assert "EM/transfer/scan1.nxs" in up and not any("original_data" in p for p in up), sorted(up)
        assert any(p.startswith("EM/transfer/") and p.endswith(".archive.yaml") for p in up)
        eln = next(v for p, v in up.items() if p.startswith("EM/transfer/") and p.endswith("eln_data.yaml"))
        assert b"re-evaluated" in eln
        with h5py.File(str(tmp_path / "scan1.nxs")) as f:                # the NXem file itself is not changed
            assert f["entry1/sample/name"][()] in (b"STO lamella 12", "STO lamella 12")
    finally:
        other.server.shutdown()
