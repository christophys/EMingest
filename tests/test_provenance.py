"""Findings of the validation report (E. Rotunno, 10 Dec 2026): native reader, units, event metadata, provenance."""
import os

import numpy as np
import pytest

from emingest import provenance as pv

G = "/ENTRY[entry1]/measurement/eventID[event1]"
OM = {"Optics": {"Defocus": "3.00407e-08", "CameraLength": "0.075", "BeamConvergence": "0.00133582",
                 "OperatingMode": "1", "TemOperatingSubMode": "BrightField", "IlluminationMode": "Parallel",
                 "SpotIndex": "7"},
      "Stage": {"AlphaTilt": "-2.017e-05", "BetaTilt": "0", "Position": {"x": "0.000373032", "y": "1.19861e-05",
                                                                          "z": "-1.88748e-05"}},
      "BinaryResult": {"Detector": "BM-Ceta", "DetectorIndex": "0"},
      "Detectors": {"Detector-0": {"DetectorType": "ImagingDetector", "ExposureTime": "1",
                                   "Binning": {"width": "2", "height": "2"}}}}


def _native_template():
    """What pynxtools-em 0.4.6 writes for this Velox image (values scaled as in the report)."""
    return {f"{G}/instrument/optics/defocus": 3.00407e-17, f"{G}/instrument/optics/defocus/@units": "m",
            f"{G}/instrument/optics/camera_length": 7.5e-5,
            f"{G}/instrument/stageID[stage]/position": np.array([3.73032e-10, 1.19861e-11, -1.88748e-11]),
            f"{G}/instrument/stageID[stage]/tilt1": -3.52033e-7,
            f"{G}/instrument/ebeam_column/operation_mode": "1, BrightField",
            f"{G}/imageID[image1]/image_2d/real": np.arange(12, dtype=np.float64).reshape(3, 4),
            f"{G}/imageID[image1]/image_2d/@AXISNAME_indices[axis_i_indices]": np.uint64(0),
            f"{G}/imageID[image1]/image_2d/@AXISNAME_indices[axis_j_indices]": np.uint64(1)}


def test_velox_units_detector_and_dtype(monkeypatch):
    obj = {"data": np.arange(12, dtype=np.int16).reshape(3, 4), "original_metadata": OM,
           "axes": [{"size": 3, "scale": 0.05346970875, "offset": -54.75298176, "units": "nm"},
                    {"size": 4, "scale": 0.05346970875, "offset": -54.75298176, "units": "nm"}],
           "metadata": {"General": {"title": "BM-Ceta", "date": "2026-11-20", "time": "10:15:00",
                                    "time_zone": "Europe/Berlin"}}}
    monkeypatch.setattr(pv, "velox_objects", lambda path: [obj])
    t = _native_template()
    notes = pv.velox_event_metadata(t, "/x/Ceta 290 kx 1142.emd", "abc")
    assert notes and t[f"{G}/instrument/optics/defocus"] == pytest.approx(3.00407e-8)       # P1: SI as stored
    assert t[f"{G}/instrument/optics/camera_length"] == pytest.approx(0.075)
    assert t[f"{G}/instrument/optics/semi_convergence_angle"] == pytest.approx(1.33582e-3)
    assert t[f"{G}/instrument/stageID[stage]/position"] == pytest.approx([3.73032e-4, 1.19861e-5, -1.88748e-5])
    assert t[f"{G}/instrument/stageID[stage]/tilt1"] == pytest.approx(-2.017e-5)
    assert t[f"{G}/instrument/stageID[stage]/tilt1/@units"] == "rad"
    assert t[f"{G}/instrument/ebeam_column/operation_mode"] == "TEM BrightField"           # not the vendor code
    d = f"{G}/instrument/detectorID[detector1]"                                              # P2
    assert t[f"{d}/local_name"] == "BM-Ceta" and t[f"{d}/count_time"] == 1.0 and t[f"{d}/count_time/@units"] == "s"
    assert t[f"{G}/COLLECTION[acquisition_settings]/binning"] == "2 x 2"
    assert t[f"{G}/COLLECTION[acquisition_settings]/illumination_mode"] == "Parallel"
    assert t[f"{G}/COLLECTION[acquisition_settings]/spot_index"] == "7"
    img = f"{G}/imageID[image1]"
    assert t[f"{img}/image_2d/real"].dtype == np.int16                                       # P3: dtype of the file
    assert t[f"{img}/image_2d/@AXISNAME_indices[axis_j_indices]"] == 0
    assert t[f"{img}/image_2d/@AXISNAME_indices[axis_i_indices]"] == 1
    assert t[f"{img}/PROCESS[process]/input/checksum"] == "abc"
    assert t[f"{img}/PROCESS[process]/detector_identifier"] == "detector1"
    assert t[f"{G}/start_time"].startswith("2026-11-20T10:15:00+01:00")


def test_event_sample_attribution():
    eln = {"sample": {"identifier_sample": "S-12"},
           "entry": {"start_time": "2026-11-20T09:00:00+01:00", "end_time": "2026-11-20T18:00:00+01:00"}}
    t = {f"{G}/start_time": "2026-11-20T10:15:00+01:00",
         "/ENTRY[entry1]/measurement/eventID[event2]/start_time": "2026-11-21T10:15:00+01:00",
         "/ENTRY[entry1]/measurement/eventID[event3]/image": 1}
    note = pv.attribute_sample(t, eln)
    assert t[f"{G}/identifier_sample"] == "S-12"
    assert "/ENTRY[entry1]/measurement/eventID[event2]/identifier_sample" not in t                # outside
    assert "/ENTRY[entry1]/measurement/eventID[event3]/identifier_sample" not in t                # no time
    assert "1 event(s) linked" in note and "outside" in note and "without acquisition time" in note
    t2 = {f"{G}/start_time": "2026-11-20T10:15:00+01:00"}
    assert "no start and end time" in pv.attribute_sample(t2, {"sample": {"identifier_sample": "S"}, "entry": {}})
    assert f"{G}/identifier_sample" not in t2


def test_file_values_win_over_the_data_set():
    from emingest.nx_reader import add_extra_metadata
    b = "/ENTRY[entry1]/measurement/instrument"
    t = {f"{b}/fabrication/vendor": "FEI Company", f"{b}/fabrication/model": "Titan"}
    conf = add_extra_metadata(t, {"instrument": {"vendor": "Zeiss", "model": "Titan", "serial_number": "42",
                                                 "voltage": {"value": 300, "unit": "kV"}}})
    assert t[f"{b}/fabrication/vendor"] == "FEI Company" and t[f"{b}/fabrication/serial_number"] == "42"
    assert conf == [("instrument vendor", "Zeiss", "FEI Company")]
    note = [k for k in t if k.endswith("/data") and "noteID" in k]
    assert note and b"Zeiss" in bytes(t[note[0]])


def test_pynxtools_template_is_not_taken_for_empty():
    """pynxtools' Template has len() == 0 even when filled: the native result must not be dropped (E1)."""
    from pynxtools.dataconverter.template import Template

    from emingest.nx_reader import has_data
    t = Template()
    t[f"{G}/imageID[image1]/image_2d/real"] = np.zeros((2, 2))
    assert len(t) == 0 and has_data(t)


def test_capability_is_not_the_acquisition_mode():
    from emingest import tem_session
    src = open(tem_session.__file__).read()
    assert 'ins["capabilities"]' in src and 'ins["operation_mode"] = ", ".join(cap)' not in src


def test_output_names_without_spaces():
    from emingest.convert import output_names
    assert output_names([["/d/Ceta 290 kx 1142.emd"], ["/d/a b.dm4"], ["/d/a_b.dm4"]]) == \
        ["Ceta_290_kx_1142.nxs", "a_b.nxs", "a_b_2.nxs"]


def test_nexus_files_never_have_spaces(tmp_path):
    from emingest import convert, formats
    assert formats.nexus_safe_name("Ceta 290 kx 1142.nxs") == "Ceta_290_kx_1142.nxs"
    assert formats.nexus_safe_name("a  b\tc #1.NXS") == "a_b_c_1.NXS"
    assert formats.nexus_safe_name("sub folder/x y.nxs") == "sub folder/x_y.nxs"
    assert formats.nexus_safe_name("x y.dm4") == "x y.dm4"                 # only NeXus files
    assert formats.safe_folder(" my data / session 1/") == "my_data/session_1"
    r = convert.convert_group([str(tmp_path / "missing.dm4")], None, str(tmp_path / "my file.nxs"))
    assert os.path.basename(r["output"]) == "my_file.nxs"                  # a name given by the user
    assert convert.output_names([["/d/a+b c.dm4"]]) == ["a_b_c.nxs"]


def test_existing_nxs_uploaded_without_spaces(tmp_path):
    from emingest import ingest
    f = tmp_path / "old run 3.nxs"
    f.write_bytes(b"x")
    ds = ingest.build_dataset([{"path": str(f), "name": f.name, "kind": "other"}], {"entry": {}, "project": {},
                              "sample": {}, "instrument": {}, "users": []}, "s", "tem/s", str(tmp_path / "out"))
    # without conversion a NeXus file is already the final data: into the data-set folder (no spaces), not into
    # the folder of original data
    assert [rel for _l, rel in ds["items"] if rel.endswith(".nxs")] == ["old_run_3.nxs"]
