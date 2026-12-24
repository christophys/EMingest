# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""Authors of the entries (ELN schema and NXem normalizer), linking users to NOMAD accounts, the file tree of a
NOMAD project in tab 1 (process files already in NOMAD, drop files into a folder) and the layout of the upload
(NXem files in the main folder, originals optional in a subfolder)."""
import contextlib
import io
import json
import os

import pytest
import yaml
from conftest import full_meta
from mocks import TOKEN

from emingest import convert
from emingest import metadata as md
from emingest.app import App
from emingest.nomad import NomadClient
from emingest.nomad_tree import UploadTree, list_tree, tree_rows

USERS = [{"user_id": "uid-ada", "first_name": "Ada", "last_name": "Lovelace", "affiliation": "Analytical Engines"},
         {"user_id": "uid-alan", "first_name": "Alan", "last_name": "Turing", "affiliation": "Bletchley"},
         {"user_id": "uid-al2", "first_name": "Alan", "last_name": "Turing", "affiliation": "elsewhere"}]


def _users_endpoint(mock):
    def users(q, _b):
        pre = (q.get("prefix") or "").lower()
        return 200, {"data": [dict(u, name=f"{u['first_name']} {u['last_name']}") for u in USERS
                              if u["first_name"].lower().startswith(pre) or u["last_name"].lower().startswith(pre)]}
    mock.extra[("GET", "users")] = users


def _search(prefix):
    return [u for u in USERS if u["last_name"].lower().startswith(prefix.lower())]


# ------------------------------------------------------------------------------------------------ authors
def test_people_to_authors():
    pytest.importorskip("nomad.datamodel")
    from emingest_nomad.authors import find_user, people_to_authors, split_name
    assert split_name("Lovelace, Ada") == ("Ada", "Lovelace") and split_name("Ada King Lovelace") == ("Ada King",
                                                                                                      "Lovelace")
    assert find_user("Ada Lovelace", search=_search) == "uid-ada"
    assert find_user("Lovelace, Ada", search=_search) == "uid-ada"
    assert find_user("Alan Turing", search=_search) == ""               # two users of that name: not linked
    out = people_to_authors([{"name": "Ada Lovelace"}, {"name": "Grace Hopper", "affiliation": "Navy"},
                             {"name": "X", "user_id": "uid-x"}, {"name": "Grace  Hopper"}, {"name": "me", "user_id":
                                                                                            "uid-me"}],
                            main_author_id="uid-me", search=_search)
    assert out[0] == "uid-ada" and out[2] == "uid-x" and len(out) == 3
    assert (out[1].first_name, out[1].last_name, out[1].affiliation, out[1].name) == ("Grace", "Hopper", "Navy",
                                                                                      "Grace Hopper")


def test_eln_users_are_entry_authors(tem_files, tmp_path):
    pytest.importorskip("nomad.client")
    from nomad.client import normalize_all, parse

    from emingest import eln
    m = full_meta()
    m["users"] = [{"name": "Ada Lovelace", "orcid": "0000-0002-1825-0097", "affiliation": "Lab",
                   "nomad_user_id": "uid-ada"}, {"name": "Grace Hopper", "affiliation": "Navy"}]
    p = eln.write_eln(str(tmp_path), "s1", m, [], prefix="tem/s1")
    arch = yaml.safe_load(open(p["eln"]))["data"]
    assert arch["users"][0] == {"first_name": "Ada", "last_name": "Lovelace", "affiliation": "Lab",
                                "orcid": "https://orcid.org/0000-0002-1825-0097", "user": "uid-ada"}
    full = yaml.safe_load(open(p["eln"]))
    for x in full["data"]["samples"] + full["data"]["instruments"]:
        x.pop("reference")                       # references to the sample / instrument entries need an upload
    with open(tmp_path / "e.archive.yaml", "w") as f:
        yaml.safe_dump(full, f)
    a = parse(str(tmp_path / "e.archive.yaml"))[0]
    normalize_all(a)
    u = a.data.users
    assert (u[0].name, u[0].orcid, u[0].user_id()) == ("Ada Lovelace", "https://orcid.org/0000-0002-1825-0097",
                                                       "uid-ada")
    assert u[1].name == "Grace Hopper" and u[1].m_def.name == "TEMAuthor"
    assert "Author" in [b.name for b in u[0].m_def.all_base_sections]
    ea = a.metadata.entry_coauthors
    assert ea[0] in ("uid-ada",) or getattr(ea[0], "user_id", None) == "uid-ada"
    assert ea[1].first_name == "Grace" and ea[1].last_name == "Hopper" and ea[1].affiliation == "Navy"
    md_dict = a.metadata.m_to_dict()
    assert md_dict["entry_coauthors"][1] == {"first_name": "Grace", "last_name": "Hopper", "affiliation": "Navy"}
    back = eln.meta_from_archive(yaml.safe_load(open(p["eln"])))           # "reuse metadata" of an ELN entry
    assert back["users"][0]["name"] == "Ada Lovelace" and back["users"][0]["nomad_user_id"] == "uid-ada"


class _Ctx:
    def __init__(self, root):
        self.root = root

    @contextlib.contextmanager
    def raw_file(self, path, mode="rb"):
        with open(os.path.join(self.root, path), mode) as f:
            yield f


def test_nxem_users_without_identifier_entries(tem_files, tmp_path):
    """NXem: ORCID in NXuser/ORCID, NOMAD user in facility_user_id (no identifierNAME, from which NOMAD would make a
    separate entry per user); the normalizer makes them authors of the NXem entry."""
    pytest.importorskip("nomad.datamodel")
    import h5py
    from nomad.datamodel import EntryArchive, EntryMetadata
    from nomad.datamodel.data import User

    from emingest_nomad.normalizers import nxem_authors
    m = full_meta()
    m["users"] = [{"name": "Ada Lovelace", "orcid": "0000-0002-1825-0097", "nomad_user_id": "uid-ada"},
                  {"name": "Grace Hopper", "affiliation": "Navy"}, {"name": "Main Author", "nomad_user_id": "uid-me"}]
    ed = md.write_eln_data(m, str(tmp_path / "s.eln_data.yaml"))
    r = convert.convert_group([os.path.join(tem_files, "si.hspy")], ed, str(tmp_path / "si.nxs"), isolate=False)
    assert r["status"] == "ok" and r["warnings"] == 0, r["log"][-1500:]
    with h5py.File(tmp_path / "si.nxs") as h:
        u1, u2 = h["entry1/user1"], h["entry1/user2"]
        assert u1["ORCID"][()] == b"https://orcid.org/0000-0002-1825-0097"
        assert u1["facility_user_id"][()] == b"nomad:uid-ada" and "facility_user_id" not in u2
        assert not [k for k in list(u1) + list(u2) if k.startswith("identifier")]
    back = md.from_nxem(str(tmp_path / "si.nxs"))
    assert back["users"][0]["orcid"] == "https://orcid.org/0000-0002-1825-0097"
    assert back["users"][0]["nomad_user_id"] == "uid-ada"
    a = EntryArchive(metadata=EntryMetadata(mainfile="si.nxs", main_author=User(user_id="uid-me", first_name="Main",
                                                                                 last_name="Author")),
                     m_context=_Ctx(str(tmp_path)))
    nxem_authors.load().normalize(a)
    ea = a.metadata.entry_coauthors
    assert len(ea) == 2 and (ea[0] == "uid-ada" or ea[0].user_id == "uid-ada")
    assert (ea[1].first_name, ea[1].last_name, ea[1].affiliation) == ("Grace", "Hopper", "Navy")
    # other files are left alone
    b = EntryArchive(metadata=EntryMetadata(mainfile="s.eln_data.yaml"), m_context=_Ctx(str(tmp_path)))
    nxem_authors.load().normalize(b)
    assert not b.metadata.entry_coauthors


def test_link_users_in_tab2(mock, tmp_path):
    _users_endpoint(mock)
    mock.extra[("GET", "users/me")] = lambda q, b: (200, {"user_id": "uid-ada", "name": "Ada Lovelace"})
    app = App(work_dir=str(tmp_path / "w"), nomad_url=mock.url, token=TOKEN)
    assert app.connect()
    rows = app._user_rows
    assert rows[0]["extra"]["nomad_user_id"] == "uid-ada" and "NOMAD user" in rows[0]["link"].value   # = me
    m = app.get_meta()
    m["users"] += [{"name": "Alan Turing"}, {"name": "Grace Hopper"}]
    app.set_meta(m)
    assert app._user_rows[0]["extra"]["nomad_user_id"] == "uid-ada"                  # kept through get/set_meta
    alan = app._user_rows[1]
    app._find_user(alan)                                       # two users of that name: the user chooses
    assert alan["pick"].layout.display == "flex" and len(alan["pick"].options) == 3
    alan["pick"].value = "uid-alan"
    assert alan["extra"]["nomad_user_id"] == "uid-alan" and app._user_rows[1]["w"]["affiliation"].value == \
        "Bletchley"
    app._find_user(app._user_rows[2])
    assert "not a user" in app._user_rows[2]["link"].value
    assert app.get_meta()["users"][1]["nomad_user_id"] == "uid-alan"
    assert md.eln_data(app.get_meta())["user"][1]["nomad_user_id"] == "uid-alan"
    # automatic: exactly one user of that name
    m = app.get_meta()
    m["users"] = [{"name": "Lovelace, Ada"}, {"name": "Alan Turing"}]
    app.set_meta(m)
    assert app.link_users() == 1 and app._user_rows[0]["extra"]["nomad_user_id"] == "uid-ada"
    assert "nomad_user_id" not in app._user_rows[1]["extra"]


# ------------------------------------------------------------------------------------------------ file tree
def _project(mock, tem_files):
    mock.uploads["U1"].update({f"tem/s1/original_data/{n}": open(os.path.join(tem_files, n), "rb").read()
                               for n in ("eels.msa", "si.hspy")})
    mock.uploads["U1"]["tem/s1/notes/readme.txt"] = b"hello"
    mock.uploads["U1"]["top.txt"] = b"x"


def test_tree_listing(mock, tem_files):
    _project(mock, tem_files)
    c = NomadClient(mock.url, TOKEN)
    ent, cut = list_tree(c, "U1")
    assert not cut and ent["tem/s1/original_data/eels.msa"][0] and not ent["tem"][0]
    rows = tree_rows(ent)
    assert [p for p, _l in rows] == ["tem", "tem/s1", "tem/s1/notes", "tem/s1/notes/readme.txt",
                                     "tem/s1/original_data", "tem/s1/original_data/eels.msa",
                                     "tem/s1/original_data/si.hspy", "top.txt"]
    assert rows[1][1].startswith(" " * 8 + "📁 s1/")
    added, folders = [], []
    t = UploadTree(on_add=added.append, on_folder=folders.append)
    t.load(c, "U1")
    t.w_list.value = ("tem/s1",)                               # a folder: the folder of the data set
    assert t.folder == "tem/s1" and folders == ["tem/s1"] and "◀ data set" in dict(
        (v, k) for k, v in t.w_list.options)["tem/s1"]
    t.w_list.value = ("tem/s1/original_data", "top.txt")
    t.add_selected()
    assert added == [["tem/s1/original_data/eels.msa", "tem/s1/original_data/si.hspy", "top.txt"]]
    t.new_folder("session2")
    assert t.folder == "tem/s1/session2" and "tem/s1/session2" in t._all and folders[-1] == "tem/s1/session2"
    t.load(c, None)                                            # new project: empty tree, folders can be created
    assert [v for _l, v in t.w_list.options] == ["", "tem", "tem/s1", "tem/s1/session2"]
    assert "new project" in t.w_info.value


def _app(mock, tmp_path, server_mode=False):
    app = App(work_dir=str(tmp_path / "w"), server_mode=server_mode, nomad_url=mock.url, token=TOKEN)
    assert app.connect()
    app.source.w_proj.value = "U1"
    return app


def test_process_files_already_in_nomad(mock, tem_files, tmp_path):
    """Files of the project are processed without uploading them again; NXem files go into the main folder, the
    originals are not uploaded (option off, conversion here)."""
    _project(mock, tem_files)
    app = _app(mock, tmp_path)
    assert "4 file(s)" in app.tree.w_info.value
    app.tree.w_list.value = ("tem/s1/original_data",)
    app.tree.add_selected()
    import time
    for _ in range(100):
        if len(app.files) == 2:
            break
        time.sleep(0.1)
    assert app.wait_inspected() and set(app.files) == {"eels.msa", "si.hspy"}
    assert app.files["eels.msa"]["nomad_path"] == "tem/s1/original_data/eels.msa"
    assert app.files["si.hspy"]["kind"] == "spectrum image" and "in NOMAD" in app.w_table.value
    assert app.w_folder.value == "tem/s1"                     # the folder above original_data
    app.set_meta(full_meta())
    app.w_conv.value = "local"
    app.w_schema.value = True
    app.w_orig.value = False
    n_bodies = len(mock.bodies)
    before = dict(mock.uploads["U1"])
    app.push()
    assert "✔" in app.w_push_status.value, app.w_push_status.value
    up = mock.uploads["U1"]
    new = sorted(set(up) - set(before))
    assert new == ["tem/s1/STO_session.archive.yaml", "tem/s1/STO_session.eln_data.yaml",
                   "tem/s1/STO_session.instrument.archive.yaml", "tem/s1/STO_session.nxem.archive.yaml",
                   "tem/s1/STO_session.sample.archive.yaml", "tem/s1/STO_session.workflow.archive.yaml",
                   "tem/s1/eels.nxs", "tem/s1/si.nxs"], new
    assert len(mock.bodies) == n_bodies + 1                    # one zip: ELN files + NXem files, no originals
    eln = yaml.safe_load(up["tem/s1/STO_session.archive.yaml"])["data"]
    assert sorted(f["file"] for f in eln["data_files"]) == ["tem/s1/original_data/eels.msa",
                                                            "tem/s1/original_data/si.hspy"]
    conv = yaml.safe_load(up["tem/s1/STO_session.nxem.archive.yaml"])["data"]["conversions"]
    assert {c["nxem_file"] for c in conv} == {"tem/s1/eels.nxs", "tem/s1/si.nxs"}
    # files of another project are refused
    app.source.refresh()
    mock.uploads["U2"] = {}
    app.source.refresh(select="U2")
    app.push()
    assert "another NOMAD project" in app.w_push_status.value


def test_originals_option_and_custom_subfolder(mock, tem_files, tmp_path):
    app = _app(mock, tmp_path)
    app.add_local(os.path.join(tem_files, "eels.msa"))
    app.set_meta(full_meta())
    assert app.w_conv.value == "local" and not app.w_orig.disabled and app.w_orig.value
    app.w_conv.value = "action"
    assert app.w_orig.disabled and app.w_orig.value and "needed" in app.w_orig_note.value
    app.w_conv.value = "local"
    app.w_orig_name.value = "raw"
    app.w_folder.value = "tem/x"
    assert app.tree.folder == "tem/x"
    app.push()
    assert "✔" in app.w_push_status.value, app.w_push_status.value
    assert {"tem/x/raw/eels.msa", "tem/x/eels.nxs"} <= set(mock.uploads["U1"])


def test_drop_files_into_a_folder(mock, tem_files, tmp_path):
    pytest.importorskip("ipyvuetify")
    app = _app(mock, tmp_path, server_mode=True)
    ds = app.source
    assert ds.w_drop is not None and "Drop files here" in ds.w_drop.template
    assert not ds.w_store.value and "until the data set is uploaded" in ds.w_store_note.value
    ds.w_store.value = True
    ds.w_folder.value = "tem/new_session"                     # typed (or clicked in the tree)
    assert app.w_folder.value == "tem/new_session" and "tem/new_session/original_data" in ds.w_store_note.value
    data = open(os.path.join(tem_files, "eels.msa"), "rb").read()
    ds.w_drop.get_files = lambda timeout=0: [{"name": "eels.msa", "size": len(data), "file_obj": io.BytesIO(data)}]
    ds._drop_job([{"name": "eels.msa", "size": len(data)}])
    assert "✔ 1 file(s) stored in NOMAD: tem/new_session/original_data" in ds.w_progress.value, ds.w_progress.value
    assert mock.uploads["U1"]["tem/new_session/original_data/eels.msa"] == data
    assert app.tree.folder == "tem/new_session" and "tem/new_session/original_data/eels.msa" in app.tree.entries
    assert app.wait_inspected() and app.files["eels.msa"]["nomad_path"] == "tem/new_session/original_data/eels.msa"
    m = full_meta()
    m["users"] = [{"name": "Ada Lovelace", "nomad_user_id": "uid-ada"}, {"name": "Me", "nomad_user_id": "u0"},
                  {"name": "Grace Hopper"}]
    app.set_meta(m)
    app.w_conv.value = "action"
    assert app.w_coauthors.value                                # default: users become co-authors of the upload
    edits = []
    mock.extra[("POST", "uploads/U1/edit")] = lambda q, b: (edits.append(json.loads(b)), (200, {}))[1]
    started = []
    mock.extra[("POST", "actions/emingest_nomad.actions:emingest_nxem_conversion/start")] = \
        lambda q, b: (started.append(json.loads(b)), (200, {"action_instance_id": "i1"}))[1]
    mock.extra[("GET", "actions/i1/status")] = lambda q, b: (200, {"status": "COMPLETED"})
    mock.extra[("GET", "actions/i1/result")] = lambda q, b: (200, {"message": "1 of 1"})
    app.push()
    assert "✔" in app.w_push_status.value, app.w_push_status.value
    d = started[0]["data"]
    assert d["files"] == ["tem/new_session/original_data/eels.msa"] and d["output_folder"] == "tem/new_session"
    assert sum(1 for k in mock.uploads["U1"] if k.endswith("eels.msa")) == 1     # not uploaded twice
    assert edits == [{"metadata": {"coauthors": {"add": ["uid-ada"]}}}]          # not the main author (u0)
    assert "co-authors of the project now: Ada Lovelace" in app.w_push_status.value
    edits.clear()                                               # option off: the upload is not changed
    app.w_coauthors.value = False
    app.push()
    assert "✔" in app.w_push_status.value and edits == []


def test_download_when_not_inside_nomad(mock, tmp_path):
    mock.uploads["U1"]["a/b c.txt"] = b"0123456789" * 1000
    c = NomadClient(mock.url, TOKEN)
    seen = []
    p = c.download_to("U1", "a/b c.txt", str(tmp_path / "x" / "b c.txt"), progress=lambda d, t: seen.append(d),
                      chunk=4096)
    assert open(p, "rb").read() == b"0123456789" * 1000 and seen[-1] == 10000 and len(seen) == 3


def test_upload_waits_while_nomad_processes_the_project(mock, tmp_path, monkeypatch):
    """"The upload is currently blocked by another process" (400): NOMAD still processes the project (last upload,
    conversion action, coauthor change). The files are sent once it is idle; a refusal is retried."""
    from emingest import nomad, nomad_project
    monkeypatch.setattr(nomad, "POLL", 0.05)
    monkeypatch.setattr(nomad_project, "POLL", 0.05)
    f = tmp_path / "a.txt"
    f.write_text("x")
    c = NomadClient(mock.url, TOKEN)
    seen = []
    mock.busy["U1"], mock.blocked["U1"] = 3, 1
    r = c.upload([str(f)], upload_id="U1", folder="d", status=seen.append)
    assert r["upload_id"] == "U1" and mock.uploads["U1"]["d/a.txt"] == b"x"
    assert any("still processing" in s for s in seen) and any("trying again" in s for s in seen)
    mock.busy["U1"], mock.blocked["U1"] = 2, 1                  # the same in the shared project picker
    seen.clear()
    nomad_project.put_files(mock.url, TOKEN, [str(f)], "U1", "e", status=seen.append)
    assert mock.uploads["U1"]["e/a.txt"] == b"x" and len(seen) >= 2
    mock.blocked["U1"] = 10 ** 6                                # still blocked after the waiting time: reported
    monkeypatch.setattr(nomad, "WAIT_IDLE", 0.2)
    with pytest.raises(nomad.NomadError, match="blocked by another process"):
        c.upload([str(f)], upload_id="U1", folder="d")


def test_upload_progress_steps(mock, tem_files, tmp_path, monkeypatch):
    """Tab 4 shows each step of "Upload to NOMAD" with state, detail and an overall progress bar."""
    from emingest import nomad
    from emingest.progress import StepProgress
    monkeypatch.setattr(nomad, "POLL", 0.05)
    app = _app(mock, tmp_path)
    app.add_local(os.path.join(tem_files, "eels.msa"))
    app.set_meta(full_meta())
    app.w_conv.value = "local"
    mock.busy["U1"] = 2                                         # NOMAD still busy with the project at first
    frames = []
    orig = StepProgress.render

    def spy(self, force=False):
        orig(self, force=True)
        frames.append([(s["key"], s["state"]) for s in self.steps])
    monkeypatch.setattr(StepProgress, "render", spy)
    app.push()
    assert "✔" in app.w_push_status.value, app.w_push_status.value
    final = dict(frames[-1])
    assert list(final) == ["check", "prepare", "convert", "pack", "wait", "transfer", "process", "coauthors"]
    assert final["convert"] == "done" and final["transfer"] == "done" and final["wait"] == "done"
    assert final["coauthors"] == "skipped"                     # nobody with a NOMAD account in the form
    assert any(dict(f).get("transfer") == "running" for f in frames)
    h = app.w_steps.value
    assert "finished" in h and "100 %" in h and "1 NXem file(s)" in h and "Transfer to NOMAD" in h
    # a failure is shown at its step
    app.files.clear()
    app.push()
    assert "failed" in app.w_steps.value or "no files" in app.w_push_status.value


def test_step_progress_fraction():
    from emingest.progress import StepProgress
    sp = StepProgress()
    sp.start([("a", "A", 1), ("b", "B", 3)])
    sp.begin("a")
    sp.done("a")
    sp.update("b", 0.5, "half")
    assert abs(sp.fraction() - 0.625) < 1e-9 and "step 2 of 2" in sp.html() and "half" in sp.html()
    sp.fail(detail="boom")
    assert "failed" in sp.html() and "boom" in sp.html()


def test_remembered_main_author_is_default():
    """The main author of the last upload (remembered in the browser) is the default author; the signed-in NOMAD
    user only where nothing is remembered; the same person is linked to the account."""
    from emingest.authors import AuthorList
    from emingest.browserstore import BrowserStore
    ada = {"name": "Ada Lovelace", "affiliation": "HU Berlin", "orcid": "0000-0002-1825-0097", "role": "operator"}
    st = BrowserStore()
    st.values["authors"] = [ada, {"name": "Grace Hopper"}]
    al = AuthorList(store=st)                                    # cookies of the page request
    assert al.users() == [ada]
    al.fill_me({"name": "Ada Lovelace", "user_id": "u-ada"})     # signed in as the same person: linked
    assert al.users()[0]["nomad_user_id"] == "u-ada" and al.users()[0]["orcid"] == ada["orcid"]
    al.fill_me({"name": "Somebody Else", "user_id": "u-x"})      # another account: the remembered author stays
    assert al.users()[0]["name"] == "Ada Lovelace"

    st2 = BrowserStore()
    al2 = AuthorList(store=st2)
    al2.fill_me({"name": "Me Myself", "user_id": "u0", "affiliation": "FU"})
    assert al2.users()[0]["name"] == "Me Myself"
    st2._loaded({"new": {"authors": [ada]}})                     # cookies read later in the browser
    assert al2.users()[0]["name"] == "Ada Lovelace" and "nomad_user_id" not in al2.users()[0]

    st3 = BrowserStore()
    al3 = AuthorList(store=st3)
    al3.rows[0]["w"]["name"].value = "Typed By Hand"            # entered by the user: never replaced
    st3._loaded({"new": {"authors": [ada]}})
    assert al3.users()[0]["name"] == "Typed By Hand"
