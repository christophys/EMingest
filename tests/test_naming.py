"""File naming convention (CRC 1772 worksheet V02) and README files."""
import os

import yaml
from mocks import TOKEN

from emingest import naming
from emingest.app import App


def _meta():
    return {"entry": {"start_time": "2026-11-20T10:00:00+01:00", "experiment_alias": "BTO/STO interface"},
            "project": {"name": "Interfaces", "code": "A01"},
            "sample": {"name": "STO lamella 12", "identifier_sample": "S-12",
                       "components": [{"name": "film", "chemical_formula": "BaTiO3"},
                                      {"name": "substrate", "chemical_formula": "SrTiO3"}]},
            "instrument": {"type": "tem", "vendor": "FEI", "model": "Titan 80-300", "voltage_kV": 300},
            "users": [{"name": "Christoph Koch", "role": "operator"}]}


def test_names_follow_the_convention():
    infos = [{"path": "/d/Ceta 290 kx 1142.emd", "name": "Ceta 290 kx 1142.emd", "kind": "image",
              "metadata": {"date": "2026-11-20T11:05:00+01:00"}},
             {"path": "/d/a.dm4", "name": "a.dm4", "kind": "image", "metadata": {"date": "2026-11-20T10:05:00"}},
             {"path": "/d/sp.msa", "name": "sp.msa", "kind": "spectrum", "signal_type": "EELS", "metadata": {}},
             {"path": "/d/scan_1.ser", "name": "scan_1.ser", "kind": "4D-STEM", "metadata": {}},
             {"path": "/d/tilt.mrc", "name": "tilt.mrc", "kind": "tilt series", "metadata": {}},
             {"path": "/d/tilt.mrc.mdoc", "name": "tilt.mrc.mdoc", "kind": "other", "metadata": {}}]
    rows = naming.plan(infos, _meta())
    names = {r["original"]: r["name"] for r in rows}
    assert names["a.dm4"] == "A01_CK_TEM_BaTiO3-SrTiO3_Img_20261120_001.dm4" or \
        names["a.dm4"].startswith("A01_CK_TEM_")
    assert names["Ceta 290 kx 1142.emd"].endswith("_Img_20261120_002.emd")          # sequence by acquisition time
    assert names["sp.msa"].split("_")[4] == "EELS"
    assert names["scan_1.ser"].split("_")[2] == "STEM" and names["scan_1.ser"].split("_")[4] == "4D"
    assert names["tilt.mrc.mdoc"] == names["tilt.mrc"] + ".mdoc"                    # sidecar renamed with its data
    assert names["tilt.mrc"].split("_")[4] == "TS"
    for n in names.values():
        stem_fields = n.split(".")[0].split("_")
        assert all(f and all(ch.isalnum() or ch == "-" for ch in f) for f in stem_fields), n
    assert naming.folder_name(_meta()) == "A01_CK_TEM_" + naming.sample_code(_meta()) + "_20261120"


def test_sample_code_and_defaults():
    m = _meta()
    m["sample"]["components"] = [{"name": "film", "chemical_formula": "MoS2"}, {"name": "s", "chemical_formula": "G"}]
    assert naming.sample_code(m) == "MoS2onG"
    m["sample"]["short_name"] = "CNT on G!"
    assert naming.sample_code(m) == "CNT-on-G"
    c = naming.default_codes({"entry": {}, "project": {}, "sample": {"name": "lung tissue"}, "instrument":
                              {"model": "GeminiSEM 300"}, "users": [{"name": "Sara Timm"}]})
    assert c["exp"] == "SEM" and c["nameabr"] == "ST" and c["sample"] == "LungTissue" and c["proj"] == "PRJ"


def test_readme_contents():
    infos = [{"path": "/d/a.dm4", "name": "a.dm4", "kind": "image", "format": "Gatan", "metadata": {}}]
    rows = naming.plan(infos, _meta())
    t = naming.readme(_meta(), rows, "EM/A01_CK_TEM_x_20261120", originals="original_data",
                      kb_naming={"projects": {"A01": "CRC 1772 project A01"}})
    for s in ("# README", "Version ", "Author: Christoph Koch", "## File naming convention", naming.PATTERN,
              "A01 = CRC 1772 project A01", "CK = Christoph Koch", "TEM = Transmission Electron Microscopy",
              "Img = Image", ".nxs = NeXus", "## Dataset contents", "## Experiment summary and provenance",
              "Model: FEI Titan 80-300", "Acceleration voltage: 300 kV", "| a.dm4 |", "END README"):
        assert s in t, s


def test_upload_with_convention_and_readmes(mock, tem_files, tmp_path):
    app = App(work_dir=str(tmp_path / "w"), nomad_url=mock.url, token=TOKEN)
    assert app.connect()
    app.w_naming.value = True
    for n in ("eels.msa", "image.tif"):
        app.add_local(os.path.join(tem_files, n))
    app.wait_inspected()
    m = app.get_meta()
    m["entry"].update(experiment_alias="STO session", start_time="2026-11-20T10:00:00+01:00")
    m["sample"].update(name="STO lamella 12", chemical_formula="SrTiO3", atom_types="Sr, Ti, O")
    m["instrument"].update(type="tem", vendor="FEI", model="Titan")
    m["users"] = [{"name": "Christoph Koch", "role": "operator"}]
    app.set_meta(m)
    app.w_nc["proj"].value = "A01"
    app.w_conv.value = "local"
    app.w_schema.value = True
    app.w_force.value = True
    app.project.w_sel.value = "U1"
    mock.uploads["U1"]["EM/A01_CK_TEM_SrTiO3_20261120/original_data/README.md"] = b"mine"   # exists: kept
    app.push()
    up = mock.uploads["U1"]
    f = "EM/A01_CK_TEM_SrTiO3_20261120"
    names = sorted(k[len(f) + 1:] for k in up if k.startswith(f + "/"))
    data = [n for n in names if n.startswith("original_data/A01_CK_")]
    assert data and all(n.split("/")[1].startswith("A01_CK_TEM_SrTiO3_") for n in data), names
    nxs = [n for n in names if n.endswith(".nxs")]
    assert {os.path.splitext(n)[0] for n in nxs} <= {os.path.splitext(n.split("/")[1])[0] for n in data}
    assert "README.md" in names and up[f"{f}/original_data/README.md"] == b"mine"
    readme = up[f"{f}/README.md"].decode()
    assert "| A01_CK_TEM_SrTiO3_" in readme and "| eels.msa |" in readme and "A01 = Interfaces" not in readme
    eln = yaml.safe_load(up[f"{f}/A01_CK_TEM_SrTiO3_20261120.archive.yaml"])["data"]
    assert any("original name: eels.msa" in (d.get("note") or "") for d in eln["data_files"])
