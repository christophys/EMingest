"""The data source panel shared by the dashboards (emingest.datasource)."""
import os

from emingest import datasource as ds
from mocks import TOKEN


def panel(mock, tmp_path, **kw):
    got = {}
    p = ds.DataSource(work_dir=str(tmp_path), on_nomad=lambda s: got.setdefault("nomad", s),
                      on_local=lambda paths, stored: got.update(local=(paths, stored)), **kw)
    p.synchronous = True
    return p, got


def test_this_nomad_projects_tree_and_open(mock, tmp_path):
    mock.uploads["U1"] = {"raw/a.dm3": b"1234", "raw/b.dm3": b"56"}
    p, got = panel(mock, tmp_path)
    assert p.use_this_nomad(TOKEN, ["http://127.0.0.1:1/api/v1", mock.url], public_url="https://x.org/api/v1")
    assert p.w_inst.value == ds.THIS and "this NOMAD (x.org)" == p.w_inst.options[0][0]
    assert "Test User" in p.w_conn.value and p.signed_in
    assert p.upload_id == "U1" and "raw/a.dm3" in p.tree.entries        # newest writable project chosen
    p.tree.w_list.value = ("raw",)
    p.tree.add_selected()
    sel = got["nomad"]
    assert sel.upload_id == "U1" and sel.paths == ["raw/a.dm3", "raw/b.dm3"]
    local = p.fetch(sel)
    assert open(local[0], "rb").read() == b"1234"
    assert "project <b>focal series project</b>" in p.summary().value


def test_local_files_stored_in_typed_or_clicked_folder(mock, tmp_path):
    p, got = panel(mock, tmp_path, default_project="new")
    p.use_this_nomad(TOKEN, [mock.url])
    assert p.w_proj.value == ds.NEW
    p.w_proj_name.value = "my series"
    p.w_folder.value = " series/ 2026 /"
    assert p.folder == "series/2026" and "series/2026" in p.w_store_note.value
    f = tmp_path / "x.tif"
    f.write_bytes(b"abc")
    stored = p.add_files([str(f)])
    uid = stored[str(f)]["upload_id"]
    assert mock.uploads[uid] == {"series/2026/x.tif": b"abc"} and mock.names[uid] == "my series"
    assert got["local"][0] == [str(f)] and p.upload_id == uid
    p.tree.w_list.value = ("series",)                     # clicking a folder chooses it
    assert p.folder == "series"
    p.w_store.value = False
    p.add_files([str(f)])
    assert len(mock.uploads[uid]) == 1 and got["local"][1] == {}


def test_other_instance_with_token_and_other_project(mock, tmp_path, monkeypatch):
    mock.uploads["U7"] = {"d.nxs": b"0"}
    mock.published.add("U7")
    p, _got = panel(mock, tmp_path)
    p.w_custom.value = mock.url.replace("/api/v1", "")     # address without /api/v1
    p.w_token.value = TOKEN
    p.w_inst.value = ds.CUSTOM
    assert p.connected and p.url == mock.url
    labels = dict((v, l) for l, v in p.w_proj.options)
    assert "published (read only)" in labels["U7"]
    p.select_project("U7")
    assert not p.writable and "cannot write" in p.w_store_note.value
    p.w_proj.value = ds.OTHER
    p.w_proj_id.value = "U1"
    assert p.upload_id == "U1" and p.writable
    r = p.upload_results([str(tmp_path / "r.txt")] if (tmp_path / "r.txt").write_text("r") else [], folder="res")
    assert r["upload_id"] == "U1" and mock.uploads["U1"]["res/r.txt"] == b"r"


def test_helpers():
    assert ds.nomad_token({"Authorization": "Bearer%20abc"}) == "abc"
    assert "https://nomad.example.org/api/v1" in ds.api_url_candidates("nomad.example.org/")
    assert ds.api_url_candidates("https://a/nomad-oasis/api") == ["https://a/nomad-oasis/api/v1"]
    h = {"host": "n.org", "x-forwarded-proto": "https"}
    assert ds.public_api_url(h, "/nomad-oasis/dashboards/x") == "https://n.org/nomad-oasis/api/v1"
    try:
        ds.clean_folder("a/../b")
        raise AssertionError
    except ValueError:
        pass
