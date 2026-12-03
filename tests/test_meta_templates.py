"""Metadata templates: on the server (per user / shared), as a file, and the controls of tab 2."""
import base64
import re

import pytest
import yaml
from conftest import full_meta

from emingest import meta_templates as mtpl
from emingest import metadata as md


@pytest.fixture(autouse=True)
def tpl_dir(tmp_path, monkeypatch):
    d = tmp_path / "templates"
    monkeypatch.setenv("EMINGEST_TEMPLATE_DIR", str(d))
    return d


def test_save_list_load_delete(tpl_dir):
    m = full_meta()
    m["source"] = {"elabftw_url": "https://eln.example.org", "elabftw_id": 42}
    p = mtpl.save(m, "Titan, STO / lamellae", "u1", "Ada Lovelace")
    assert p == str(tpl_dir / "u1" / "Titan_STO_lamellae.yaml")
    mtpl.save(full_meta(), "Titan (all)", "u1", "Ada Lovelace", shared=True)
    mtpl.save(full_meta(), "other's", "u2", "Bob")
    items = mtpl.listing("u1")
    assert [(t["name"], t["shared"], t["own"]) for t in items] == [("Titan, STO / lamellae", False, True),
                                                                  ("Titan (all)", True, True)]
    assert [(t["name"], t["own"]) for t in mtpl.listing("u2")] == [("other's", True), ("Titan (all)", False)]
    new, head = mtpl.load(p)
    assert head["name"] == "Titan, STO / lamellae" and head["saved_by"] == "Ada Lovelace"
    assert new["sample"]["name"] == "STO lamella" and new["instrument"]["voltage_kV"] == "300"
    assert new["entry"]["experiment_description"] == "<p>EELS and 4D-STEM of <b>SrTiO3</b></p>"
    assert new["users"][0]["orcid"] == "0000-0002-1825-0097"
    assert not new.get("source")                                    # the eLabFTW link of the data set is not kept
    shared = next(t for t in items if t["shared"])["path"]
    with pytest.raises(PermissionError):
        mtpl.delete(shared, "u2")                                   # shared: only by who saved it
    with pytest.raises(PermissionError):
        mtpl.delete(p, "u2")
    with pytest.raises(ValueError):
        mtpl.delete("/etc/passwd", "u1")
    mtpl.delete(shared, "u1")
    mtpl.delete(p, "u1")
    assert mtpl.listing("u1") == []


def test_dump_parse_and_eln_data():
    text = mtpl.dump(full_meta(), "my template", "Ada", "u1")
    m, head = mtpl.parse(text.encode())
    assert head["name"] == "my template" and m["sample"]["chemical_formula"] == "SrTiO3"
    eln = yaml.safe_dump(md.eln_data(full_meta())) if hasattr(md, "eln_data") else None
    if eln:
        m2, head2 = mtpl.parse(eln)
        assert head2["name"] == "eln_data.yaml" and m2["sample"]["name"] == "STO lamella"
    with pytest.raises(ValueError):
        mtpl.parse("- a list")


def test_tab2_controls(tmp_path, monkeypatch):
    from emingest.app import App
    app = App(work_dir=str(tmp_path / "w"))                        # local mode: user "local"
    app.set_meta(full_meta())
    app.w_tpl_name.value = "Titan STO"
    app._template_save()
    assert "saved" in app.w_tpl_status.value and app.w_tpl_sel.value.endswith("Titan_STO.yaml")
    # a new, empty form: load the template (empty fields are filled)
    app2 = App(work_dir=str(tmp_path / "w2"))
    assert app2.w_tpl_sel.options[0][0].startswith("Titan STO")
    app2.w_tpl_sel.value = app2.w_tpl_sel.options[0][1]
    app2.mw[("sample", "name")].value = "my own sample"
    app2._template_load()
    got = app2.get_meta()
    assert got["sample"]["name"] == "my own sample"                 # filled fields kept
    assert got["instrument"]["model"] == "Titan Themis" and got["users"][0]["name"] == "Ada Lovelace"
    # download link: a data URI with the template
    app2._template_download()
    b64 = re.search(r"base64,([A-Za-z0-9+/=]+)", app2.w_tpl_link.value).group(1)
    m, _head = mtpl.parse(base64.b64decode(b64))
    assert m["instrument"]["model"] == "Titan Themis" and m["sample"]["name"] == "my own sample"
    # load from disk (ipywidgets FileUpload in local mode) into a third form, overwriting
    app3 = App(work_dir=str(tmp_path / "w3"))
    app3.w_meta_overwrite.value = True
    app3._template_upload_ipy([{"name": "t.yaml", "content": base64.b64decode(b64)}])
    assert app3.get_meta()["sample"]["name"] == "my own sample" and "taken from t.yaml" in app3.w_tpl_status.value
    # delete
    app2._template_delete()
    assert "deleted" in app2.w_tpl_status.value and app2.w_tpl_sel.options[0][1] == ""


def test_in_nomad_needs_sign_in(tmp_path):
    from emingest.app import App
    app = App(work_dir=str(tmp_path / "w"), in_nomad=True)
    assert app.w_tpl_sel.options[0][0] == "(sign in to NOMAD for templates)"
    app.w_tpl_name.value = "x"
    app._template_save()
    assert "sign in" in app.w_tpl_status.value
    app._me = {"user_id": "u9", "name": "Ada"}
    app._template_save()
    assert mtpl.listing("u9")[0]["name"] == "x"
