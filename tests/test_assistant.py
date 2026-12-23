import os
"""The chatbot (tab 5): dialog with and without the language model, knowledge base from a NOMAD project."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml
from mocks import _nxem, _wait, TOKEN

from emingest import assistant
from emingest.app import App


class MockLLM:
    """OpenAI-compatible endpoint; ``answers``: list of functions(system, user) -> reply text."""

    def __init__(self):
        self.requests = []
        mock = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(n))
                mock.requests.append((self.headers.get("Authorization"), body))
                system, user = body["messages"][0]["content"], body["messages"][-1]["content"]
                reply = mock.reply(system, user)
                out = json.dumps({"choices": [{"message": {"role": "assistant", "content": reply}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1/chat/completions"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reply(self, system, user):
        if "chemical_formula" in system:
            return ('Sure: {"chemical_formula": null, "atom_types": "Ba, Ti, O, Sr", "components": '
                    '[{"name": "film", "chemical_formula": "BaTiO3"}, {"name": "substrate", '
                    '"chemical_formula": "SrTiO3"}], "physical_form": "lamella"}')
        if "preparation_date" in system:
            return '{"preparation_date": "2026-11-18", "history": "FIB lift-out, 2 kV cleaning.", "thickness_nm": 40}'
        if "emitter_type is one of" in system:
            return '{"vendor": "Thermo Fisher Scientific", "model": "Spectra 300", "type": "tem", "location": "1.07"}'
        if "Answer the user's question" in system:
            return "The physical form says how the specimen is shaped, e.g. a lamella."
        return "{}"


@pytest.fixture
def llm():
    return MockLLM()


def _drive(app, steps):
    """Run the dialog synchronously: steps = list of ('say', text) / ('choose', value)."""
    ch = app.chat
    for kind, v in steps:
        (ch.say if kind == "say" else ch.choose)(v)
    return ch


def test_dialog_fills_metadata_and_uploads(mock, llm, tem_files, tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(App, "push", lambda self: setattr(self, "_pushed", True))
    app = App(work_dir=str(tmp_path / "w"), nomad_url=mock.url, token=TOKEN)
    assert app.connect()
    app.w_llm_url.value, app.w_llm_key.value = llm.url, "secret"
    app.chat.llm = app._llm()
    ch = app.chat
    out = ch.start()
    assert [v for _l, v in out[-1]["choices"]] == ["__ingest__", "__transfer__", "__help__"]
    out = ch.choose("__ingest__")
    assert out[-1]["choices"][0][1] == "__new__" and any(v == "U1" for _l, v in out[-1]["choices"])
    ch.choose("__new__")
    ch.say("BTO on STO interface")                                   # name of the new project
    assert app.source.w_proj_name.value == "BTO on STO interface"
    app.add_local(os.path.join(tem_files, "eels.msa"))
    app.wait_inspected()
    ch.choose(assistant.YES)                                         # files are there
    assert ch.step == "experiment"
    ch.say("BTO/STO interface, EELS")
    assert app.get_meta()["entry"]["experiment_alias"] == "BTO/STO interface, EELS"
    ch.say("2026-11-20 10:00 to 16:30") if ch.step == "times" and "When" in ch.history[-1]["html"] else \
        ch.choose(assistant.YES)
    assert ch.step == "instrument"
    ch.say("Thermo Fisher Spectra 300 in room 1.07")
    assert app.get_meta()["instrument"].get("name") or app.get_meta()["instrument"].get("vendor")
    assert ch.step == "sample_name"
    ch.say("STO lamella 12")
    ch.say("S-12")                                                   # sample ID
    assert ch.step == "composition"
    ch.say("a BaTiO3 film on SrTiO3, FIB lamella")
    m = app.get_meta()
    assert m["sample"]["components"] == [{"name": "film", "chemical_formula": "BaTiO3"},
                                         {"name": "substrate", "chemical_formula": "SrTiO3"}]
    assert ch.step == "physical_form" and ch.history[-1]["choices"][0] == ("✔ lamella", assistant.YES)
    ch.choose(assistant.YES)
    q = ch.say("what is the physical form?")                          # a question in between: answered
    assert "lamella" in q[1]["html"] and ch.step == "preparation"
    ch.say("FIB lift-out on 18 Nov 2026, 2 kV cleaning, about 40 nm")
    m = app.get_meta()
    assert m["sample"]["preparation_date"].startswith("2026-11-18") and m["sample"]["thickness"] == "40.0"
    ch.say("Atomic structure of the interface")
    assert ch.step == "users"
    ch.choose(assistant.YES)                                         # people complete
    while ch.step == "fill":                                         # the required fields still missing
        f = ch.pending["fields"][0]
        ch.say({"preparation_date": "2026-11-18"}.get(f[1], "x"))
    assert ch.step == "summary" and "Upload to NOMAD" in str(ch.history[-1]["choices"]), ch.history[-3:]
    m = app.get_meta()
    assert m["sample"]["name"] == "STO lamella 12" and m["sample"]["identifier_sample"] == "S-12"
    assert m["sample"]["physical_form"] == "lamella" and "Atomic structure" in m["entry"]["experiment_description"]
    ch.choose("__upload__")
    import time
    for _ in range(50):
        if getattr(app, "_pushed", False):
            break
        time.sleep(0.05)
    assert app._pushed
    auth = {a for a, _b in llm.requests}
    assert auth == {"Bearer secret"} and all(b["model"] == "llm3" and b["temperature"] == 0.1
                                              for _a, b in llm.requests)


def test_dialog_without_language_model(mock, tmp_path):
    app = App(work_dir=str(tmp_path / "w"), nomad_url=mock.url, token=TOKEN)
    assert app.connect()
    app.chat.llm = assistant.LLM(url="http://127.0.0.1:9/none", timeout=2)      # not reachable
    ch = app.chat
    ch.start()
    ch.choose("__ingest__")
    ch.choose("U1")
    assert app.source.w_proj.value == "U1" and ch.step == "files"
    ch.step = "composition"
    ch.say("SrTiO3")                                                 # a formula is recognised without the model
    assert app.get_meta()["sample"]["chemical_formula"] == "SrTiO3" and ch.llm_ok is None     # model not even tried
    ch.step = "composition"
    ch.say("resin-embedded lung tissue")                             # knowledge base: biological tissue
    m = app.get_meta()
    assert m["sample"]["physical_form"] == "other"
    ch.step = "users"
    ch.say("Sara Timm 0000-0002-1825-0097")
    assert any(u.get("name") == "Sara Timm" and u.get("orcid", "").endswith("0000-0002-1825-0097")
               for u in app.get_meta()["users"])


def test_knowledge_base_from_a_nomad_project(mock, tmp_path):
    kb_yaml = yaml.safe_dump({"instruments": [{"name": "Talos (HU)", "vendor": "Thermo Fisher", "model": "Talos F200X",
                                               "voltage_kV": 200, "keywords": ["talos"]}],
                              "questions": {"sample_name": "Wie heißt die Probe?"}})
    mock.uploads["KB"] = {"emingest_assistant/microscopes.yaml": kb_yaml.encode(),
                          "emingest_assistant/notes.md": b"# Staining\nUranyl acetate and lead citrate.\n"}
    app = App(work_dir=str(tmp_path / "w"), nomad_url=mock.url, token=TOKEN)
    assert app.connect()
    app.w_kb_upload.value = "KB"
    app._kb_reload()
    kb = app.chat.kb
    assert [i["name"] for i in kb.data["instruments"]] == ["Talos (HU)"] and "2 file" not in app.w_kb_status.value
    assert "Uranyl" in kb.search("how was it stained, uranyl?")
    assert kb.question("sample_name", "x") == "Wie heißt die Probe?"
    ch = app.chat
    ch.step = "instrument"
    out = ch._ask("instrument")
    assert out[0]["choices"][0] == ("🔬 Talos (HU)", "0")
    ch.choose("0")
    assert app.get_meta()["instrument"]["model"] == "Talos F200X" and ch.step == "sample_name"
    assert "Wie heißt die Probe?" in ch.history[-1]["html"]


def test_parse_json_is_forgiving():
    assert assistant.parse_json('Here: {"a": 1, "b": null,}', ["a", "b"]) == {"a": 1}
    assert assistant.parse_json("no json", ["a"]) == {}


def test_dialog_proposes_names_after_the_convention(mock, tem_files, tmp_path):
    import os
    app = App(work_dir=str(tmp_path / "w"), nomad_url=mock.url, token=TOKEN)
    assert app.connect()
    app.w_naming.value = True
    app.chat.kb.add_yaml("naming:\n  projects:\n    A01: CRC 1772 project A01\n", "test")
    app.chat.llm = None
    app.add_local(os.path.join(tem_files, "image.tif"))
    app.wait_inspected()
    m = app.get_meta()
    m["sample"]["name"] = "CNT on graphene"
    m["users"] = [{"name": "Max Mustermann", "role": "operator"}]
    app.set_meta(m)
    ch = app.chat
    ch.start()
    ch.step = "naming"
    out = ch._ask("naming")
    assert "project" in out[-1]["html"] and ("A01 – CRC 1772 project A01", "A01") in out[-1]["choices"]
    ch.choose("A01")
    assert app.w_nc["proj"].value == "A01"
    last = ch.history[-1]
    assert "A01_MM_" in last["html"] and "image.tif" in last["html"]
    ch.choose("__sample__")
    ch.say("CNTonG")
    assert app.w_nc["sample"].value == "CNTonG" and "A01_MM_TEM_CNTonG_Img_" in ch.history[-1]["html"]
    ch.choose(assistant.YES)
    assert ch.step in ("summary", "fill")


def test_nxem_files_fill_the_metadata_and_set_up_a_transfer(mock, tem_files, tmp_path):
    import os
    app = App(work_dir=str(tmp_path / "w"), nomad_url=mock.url, token=TOKEN)
    assert app.connect()
    before = (app.target.w_where.value, app.w_conv.value)
    app.add_local(_nxem(str(tmp_path / "a.nxs")))
    app.wait_inspected()
    assert _wait(lambda: app.target.w_where.value == "other")
    m = app.get_meta()
    assert m["sample"]["name"] == "STO lamella 12" and m["entry"]["experiment_alias"] == "BTO/STO interface, HRSTEM"
    assert any(u.get("name") == "Sara Timm" and u.get("email") == "sara@example.org" for u in m["users"])
    assert app.w_conv.value == "none" and "Transfer" in app.w_transfer_note.value and app.is_transfer
    # raw data added: no longer a transfer, tab 4 as before
    app.add_local(os.path.join(tem_files, "eels.msa"))
    app.wait_inspected()
    assert _wait(lambda: (app.target.w_where.value, app.w_conv.value) == before)
    assert not app.is_transfer and app.w_transfer_note.value == ""


def test_transfer_puts_the_nexus_files_into_the_data_set_folder(tmp_path):
    from emingest import ingest, metadata as md
    f = _nxem(str(tmp_path / "scan 1.nxs"))
    files = [{"name": "scan 1.nxs", "path": f, "size": os.path.getsize(f), "format": "NeXus", "kind": "image"}]
    ds = ingest.build_dataset(files, md.empty(), "ds", "EM/ds", str(tmp_path / "out"), schema="core",
                              conversion="none", originals="")
    assert (f, "scan_1.nxs") in ds["items"] and ds["data_paths"] == ["EM/ds/scan_1.nxs"]


def test_chatbot_transfer_dialog(mock, tmp_path):
    app = App(work_dir=str(tmp_path / "w"), nomad_url=mock.url, token=TOKEN)
    assert app.connect()
    app.chat.llm = None
    app.add_local(_nxem(str(tmp_path / "a.nxs")))
    app.wait_inspected()
    assert _wait(lambda: app.is_transfer and app.target.w_where.value == "other")
    ch = app.chat
    out = ch.start()
    assert "transfer" in out[-1]["html"] and out[-1]["choices"][0][1] == "__transfer__"
    ch.choose("__transfer__")
    assert ch.step == "t_what"
    ch.choose("__files__")
    assert ch.step == "t_files" and "1 NXem file" in ch.history[-1]["html"]
    ch.choose(assistant.YES)
    assert ch.step == "t_oasis"
    ch.say(mock.url)                                                 # the address of the other Oasis
    assert app.target.dest.w_inst.value == "__custom__" and ch.step == "t_token"
    out = ch.choose("__token_help__")
    assert "Settings" in out[1]["html"] and "never paste it into this chat" in out[1]["html"]
    app.target.dest.w_token.value = TOKEN                            # pasted into tab 4
    assert _wait(lambda: app.target.dest.signed_in)
    ch.choose(assistant.YES)
    assert ch.step == "t_project"
    ch.choose("__new__")
    assert ch.step == "summary" and any(lbl.startswith("⇄ Transfer") for lbl, _v in ch.history[-1]["choices"])
    assert app.target.dest.w_proj.value == "__new__"
    assert (app.target.w_where.value, app.w_conv.value) == ("other", "none")


def test_chatbot_help_and_secrets(mock, tmp_path):
    app = App(work_dir=str(tmp_path / "w"), nomad_url=mock.url, token=TOKEN)
    app.chat.llm = None
    ch = app.chat
    ch.start()
    ch.choose("__help__")
    assert ch.step == "help" and {v for _l, v in ch.history[-1]["choices"]} >= {"token", "login", "projects",
                                                                                  "transfer", "__back__"}
    out = ch.choose("token")
    assert "uploads:write" in out[1]["html"]
    ch.choose("__back__")
    assert ch.step == "task"
    secret = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl"
    out = ch.say(secret)
    assert all(secret not in (m.get("html") or "") for m in ch.history) and "hidden" in out[0]["html"]
    assert assistant.looks_like_secret("A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6")
    assert not assistant.looks_like_secret("https://nomad.example.org/backend/api/v1/uploads")
    assert not assistant.looks_like_secret("0000-0002-1825-0097")


def test_conflicting_metadata_of_the_files_is_not_filled_in(mock, tmp_path):
    app = App(work_dir=str(tmp_path / "w"), nomad_url=mock.url, token=TOKEN)
    assert app.connect()
    app.add_local(_nxem(str(tmp_path / "a.nxs"), sample="lamella A"))
    app.add_local(_nxem(str(tmp_path / "b.nxs"), sample="lamella B"))
    app.wait_inspected()
    assert _wait(lambda: app.is_transfer and app.w_conv.value == "none")
    m = app.get_meta()
    assert m["sample"].get("name", "") == ""                         # the files disagree: not filled in
    assert m["sample"]["identifier_sample"] == "S-12"               # they agree: filled in
    assert m["entry"]["experiment_alias"] == "BTO/STO interface, HRSTEM"
    assert "Sample name" in app.conflict_labels() or any("ample" in x for x in app.conflict_labels())
    assert "Conflicting metadata" in app.w_transfer_note.value
    ch = app.chat
    ch.llm = None
    ch.start()
    ch.choose("__transfer__")
    ch.choose("__files__")
    assert "disagree" in ch.history[-1]["html"]


def test_rules_read_answers_without_a_language_model():
    from emingest import rules
    assert rules.composition("a BaTiO3 film on SrTiO3, FIB lamella") == {
        "components": [{"name": "film", "chemical_formula": "BaTiO3"},
                       {"name": "substrate", "chemical_formula": "SrTiO3"}],
        "atom_types": "Ba, Ti, O, Sr", "physical_form": "lamella"}
    assert rules.composition("NaCl crystals, imaged in HAADF")["chemical_formula"] == "NaCl"
    t = rules.times("20.11.2026 10:00-16:30")
    assert t["start_time"].startswith("2026-11-20T10:00") and t["end_time"].startswith("2026-11-20T16:30")
    i = rules.instrument("JEOL ARM200F at 200 kV in room 1.07")
    assert i["vendor"] == "JEOL" and i["model"] == "ARM200F" and i["voltage_kV"] == 200 and i["location"] == "room 1.07"
    assert rules.instrument("Zeiss GeminiSEM 500")["type"] == "sem"
    p = rules.preparation("FIB lift-out on 18 Nov 2026, about 40 nm")
    assert p["preparation_date"] == "2026-11-18" and p["thickness_nm"] == 40
    assert rules.person("Max Mustermann, operator, max@uni.de") == {"email": "max@uni.de", "role": "operator",
                                                                    "name": "Max Mustermann"}


def test_chatbot_answers_help_questions_without_a_language_model(mock, tmp_path):
    app = App(work_dir=str(tmp_path / "w"), nomad_url=mock.url, token=TOKEN)
    ch = app.chat
    ch.llm = assistant.LLM(url="http://127.0.0.1:9/none", timeout=2)          # not reachable
    ch.start()
    out = ch.say("how do I get an API token?")
    assert "uploads:write" in out[1]["html"] and ch.llm_ok is None              # the model was not asked
    out = ch.say("how can I share the project with colleagues?")
    assert "co-authors" in out[1]["html"]


def test_whole_project_transfer_with_the_chatbot(mock, tmp_path):
    from mocks import MockNomad
    mock.uploads["U1"] = {"EM/ds1/a.nxs": b"N" * 1000, "EM/ds1/ds1.archive.yaml": b"data: {}\n",
                          "EM/ds1/original_data/a.dm4": b"D" * 3000, "README.md": b"# project\n"}
    other = MockNomad()
    try:
        app = App(work_dir=str(tmp_path / "w"), nomad_url=mock.url, token=TOKEN)
        assert app.connect()
        ch = app.chat
        ch.llm = None
        ch.start()
        ch.choose("__transfer__")
        ch.choose("__project__")
        assert ch.step == "t_src"
        ch.choose("U1")
        assert app.source.upload_id == "U1" and ch.step == "t_oasis"            # tab 1 follows the chatbot
        ch.say(other.url)
        assert app.target.dest.w_custom.value == other.url                        # tab 4 follows the chatbot
        app.target.dest.w_token.value = TOKEN
        assert _wait(lambda: app.target.dest.signed_in)
        ch.choose(assistant.YES)
        assert ch.step == "t_dest" and ch.history[-1]["choices"][0][1] == "__new__"
        ch.choose("__new__")
        assert ch.step == "t_psummary" and "4 file(s)" in ch.history[-1]["html"]
        app.transfer_project()                                                    # what "⇄ Transfer" starts
        uid = next(u for u in other.uploads if u != "U1")
        assert set(other.uploads[uid]) == set(mock.uploads["U1"])                # same files, same folders
        assert other.uploads[uid]["EM/ds1/original_data/a.dm4"] == b"D" * 3000
        assert "project transferred" in app.w_push_status.value
    finally:
        other.server.shutdown()
