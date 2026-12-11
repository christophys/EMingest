# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""OME-TIFF (TRS ImageSP on a Zeiss EM 906): calibration, data bar, metadata for the form and the NXem file."""
import h5py
import numpy as np
import pytest
from conftest import full_meta

from emingest import convert, formats, ome
from emingest import metadata as md

OME_XML = """<?xml version="1.0" encoding="UTF-8"?>
<!-- Warning: this comment is an OME-XML metadata block -->
<OME xmlns="http://www.openmicroscopy.org/Schemas/OME/2016-06" Creator="" UUID="urn:uuid:a97842b4">
 <Experimenter xmlns="" ID="Experimenter:001" UserName="ST"/>
 <Experiment xmlns="" ID="Experiment:01" Type="Other"><Description></Description>
  <ExperimenterRef ID="Experimenter:001"/></Experiment>
 <Instrument xmlns="" ID="Instrument:01"><Microscope Type="Other" Model="ZEISS906"/>
  <Detector ID="Detector:01" Type="CCD" Offset="0" Manufacturer="Troendle Restlicht Verstaerkersysteme"
   Model="TRS USB (2048x2048, v.605.0/474.0)" Voltage="80" VoltageUnit="kV"/>
  <Objective ID="Objective:01" NominalMagnification="10000"/></Instrument>
 <Image xmlns="" ID="Image:001" Name="image02"><ExperimenterRef ID="Experimenter:001"/>
  <Pixels ID="Pixels:01" DimensionOrder="XYZCT" SizeC="1" SizeT="1" SizeX="64" SizeY="48" SizeZ="1"
   PhysicalSizeX="4.18787294620415" PhysicalSizeXUnit="nm" PhysicalSizeY="4.18787294620415"
   PhysicalSizeYUnit="nm" Type="uint8"><Channel ID="Channel:0:0" SamplesPerPixel="1"/></Pixels>
  <AcquisitionDate>2026-11-06T12:05:27</AcquisitionDate><Description>Os80_IIb</Description></Image>
</OME>"""


@pytest.fixture
def ome_tif(tmp_path):
    tifffile = pytest.importorskip("tifffile")
    a = np.random.default_rng(0).integers(0, 200, (48 + 5, 64), dtype=np.uint8)
    a[48:] = 255                                                   # data bar below the image
    p = tmp_path / "Os80_IIb_02.TIF"
    tifffile.imwrite(p, a, description=OME_XML, metadata=None)
    return str(p)


def test_parse_and_hints(ome_tif):
    o = ome.read(ome_tif)
    assert o["image"]["size_y"] == 48 and o["image"]["pixel_x_unit"] == "nm"
    h = ome.hints(o)
    assert h["voltage_kV"] == 80 and h["microscope"] == "ZEISS906" and h["vendor"] == "Zeiss"
    assert h["magnification"] == 10000 and h["operator"] == "ST" and h["specimen"] == "Os80_IIb"
    assert h["date"] == "2026-11-06T12:05:27" and h["instrument_type"] == "tem"
    assert h["detector"] == "Troendle Restlicht Verstaerkersysteme TRS USB (2048x2048, v.605.0/474.0) (CCD)"
    assert ome.parse("<ImageJ/>") is None and ome.read(ome_tif + ".txt") is None


def test_inspect_and_form(ome_tif):
    i = formats.inspect_file(ome_tif)
    assert i["shape"] == [48, 64] and i["kind"] == "image"                  # data bar removed
    assert [(a["name"], a["units"], round(a["scale"], 3)) for a in i["axes"]] == [("y", "nm", 4.188),
                                                                                ("x", "nm", 4.188)]
    assert i["note"] == "OME: 10000x, 80 kV, 4.188 nm/px, data bar removed"
    m = md.merge(md.empty(), md.from_file_hints([i]))
    assert m["instrument"]["model"] == "ZEISS906" and m["instrument"]["vendor"] == "Zeiss"
    assert m["instrument"]["voltage_kV"] == 80 and m["instrument"]["type"] == "tem"
    assert "CCD" in m["instrument"]["detectors"] and m["sample"]["name"] == "Os80_IIb"
    assert m["entry"]["start_time"].startswith("2026-11-06T12:05:27")
    assert m["users"] == [{"name": "ST", "role": "operator", "source_operator": "ST"}]


def test_convert_calibrated(ome_tif, tmp_path):
    ed = md.write_eln_data(full_meta(), str(tmp_path / "s.eln_data.yaml"))
    r = convert.convert_group([ome_tif], ed, str(tmp_path / "o.nxs"), isolate=False)
    assert r["status"] == "ok" and r["warnings"] == 0, r["log"][-1500:]
    with h5py.File(tmp_path / "o.nxs") as f:
        g = f["entry1/measurement/event1/image1/image_2d"]
        assert g["real"].shape == (48, 64) and g["axis_i"].attrs["units"] == "nm"
        assert abs(g["axis_i"][1] - 4.18787) < 1e-4 and g["axis_j"].shape == (48,)
        assert b"OME" in f["entry1/measurement/event1/image1/process/input/context"][()]


def test_each_file_keeps_its_own_metadata(tmp_path):
    """Several OME-TIFFs in one data set: the form holds one start time and sample name for all; each NXem file
    gets those of its own header (and the shared ones where the header has nothing)."""
    tifffile = pytest.importorskip("tifffile")
    paths = []
    for k, (date, spec) in enumerate((("2026-11-06T12:05:27", "Os80_IIb"), ("2026-11-07T09:30:00", "Os81_Ia"))):
        a = np.zeros((53, 64), np.uint8)
        p = tmp_path / f"img{k}.tif"
        tifffile.imwrite(p, a, metadata=None, description=OME_XML.replace("2026-11-06T12:05:27", date)
                         .replace("<Description>Os80_IIb", f"<Description>{spec}"))
        paths.append(str(p))
    m = full_meta()
    m["entry"]["start_time"], m["entry"]["end_time"] = "2026-11-06T08:00:00+01:00", "2026-11-06T18:00:00+01:00"
    ed = md.write_eln_data(m, str(tmp_path / "s.eln_data.yaml"))
    res = convert.convert_all(paths, ed, str(tmp_path / "nx"), isolate=False)
    assert [r["status"] for r in res] == ["ok", "ok"], [r["message"] for r in res]
    got = []
    for r in res:
        with h5py.File(r["output"]) as f:
            e = f["entry1"]
            got.append((e["start_time"][()].decode(), "end_time" in e, e["sample/name"][()].decode(),
                        e["measurement/instrument/fabrication/model"][()].decode(),
                        float(e["measurement/instrument/ebeam_column/electron_source/voltage"][()]),
                        e["sample/identifier_sample"][()].decode()))
    assert got == [("2026-11-06T12:05:27+01:00", True, "Os80_IIb", "ZEISS906", 80.0, "S-12"),
                   ("2026-11-07T09:30:00+01:00", False, "Os81_Ia", "ZEISS906", 80.0, "S-12")], got
    assert open(ed).read() == yaml_text(m)                       # the data set's eln_data.yaml is unchanged
    assert not list(tmp_path.glob("**/file_*.eln_data.yaml"))


def yaml_text(m):
    import yaml
    return yaml.safe_dump(md.eln_data(m), sort_keys=False, allow_unicode=True)


def test_operator_given_in_full_is_not_added_again(ome_tif, tmp_path):
    """The operator 'ST' of the header, completed in the form to 'Sara Timm' with ORCID, stays one user: neither
    re-applying the file hints nor the conversion adds 'ST' again; another operator in a file is added."""
    i = formats.inspect_file(ome_tif)
    m = md.merge(md.empty(), md.from_file_hints([i]))
    assert m["users"] == [{"name": "ST", "role": "operator", "source_operator": "ST"}]
    m["users"][0].update(name="Sara Timm", orcid="0000-0002-1825-0097")        # edited in tab 2
    m2 = md.merge(m, md.from_file_hints([i]))                                 # e.g. after adding more files
    assert [u["name"] for u in m2["users"]] == ["Sara Timm"]
    eln = md.eln_data(m2)
    assert eln["user"][0]["source_operator"] == "ST"
    new, done = md.file_overrides(eln, ome.hints(ome.read(ome_tif)))
    assert [u["name"] for u in new["user"]] == ["Sara Timm"] and "user" not in done
    # typed by hand (no link to the file): recognised by the initials
    assert md.same_person("ST", {"name": "Sara Timm"}) and not md.same_person("ST", {"name": "Stefan Meier"})
    # a file of another operator: added
    new, done = md.file_overrides(eln, dict(ome.hints(ome.read(ome_tif)), operator="KL"))
    assert [u["name"] for u in new["user"]] == ["Sara Timm", "KL"] and "user" in done
    # in the NXem file: one user with full name and ORCID
    full = full_meta()
    full["users"] = [dict(m2["users"][0])]
    ed = md.write_eln_data(full, str(tmp_path / "s.eln_data.yaml"))
    r = convert.convert_group([ome_tif], ed, str(tmp_path / "o.nxs"), isolate=False)
    assert r["status"] == "ok", r["log"][-1500:]
    with h5py.File(tmp_path / "o.nxs") as f:
        users = [k for k in f["entry1"] if k.startswith("user")]
        assert users == ["user1"] and f["entry1/user1/name"][()] == b"Sara Timm"
        assert f["entry1/user1/ORCID"][()] == b"https://orcid.org/0000-0002-1825-0097"


def test_colour_image_with_annotation(tmp_path):
    """A TEM image saved as RGB with a red outline drawn on it (Photoshop): NeXus needs numbers, so the image is
    written grey (luminance) and the coloured outline as a second image (mask)."""
    tifffile = pytest.importorskip("tifffile")
    grey = np.random.default_rng(1).integers(40, 200, (53, 64), dtype=np.uint8)
    rgb = np.repeat(grey[..., None], 3, axis=-1)
    rgb[10:12, 5:60] = (230, 40, 40)                               # red outline
    p = tmp_path / "annotated.tif"
    tifffile.imwrite(p, rgb, photometric="rgb", description=OME_XML, metadata=None)
    i = formats.inspect_file(str(p))
    assert i["kind"] == "image" and i["shape"] == [48, 64] and "annotation (110 px)" in i["note"]
    ed = md.write_eln_data(full_meta(), str(tmp_path / "s.eln_data.yaml"))
    r = convert.convert_group([str(p)], ed, str(tmp_path / "a.nxs"), isolate=False)
    assert r["status"] == "ok" and r["warnings"] == 0, r["log"][-1500:]
    with h5py.File(tmp_path / "a.nxs") as f:
        m = f["entry1/measurement"]
        g1, g2 = m["event1/image1/image_2d/real"], m["event2/image1/image_2d/real"]
        assert g1.dtype == np.uint8 and g1.shape == (48, 64) and m.attrs["default"] == "event1"
        assert abs(int(g1[30, 30]) - int(grey[30, 30])) <= 1          # grey pixels unchanged
        assert int(np.asarray(g2).sum()) == 110 and g2[10, 5] == 1
        assert b"RGB converted to grey" in m["event1/image1/process/input/context"][()]


def test_resaved_tiff_takes_the_pixel_size_of_its_original(tmp_path):
    """An ImageJ TIFF re-saved by Photoshop (72 dpi, ImageJ description kept): pixel size from the original."""
    import numpy as np
    import tifffile

    from emingest import formats
    img = (np.arange(64 * 80) % 251).astype(np.uint8).reshape(64, 80)
    tifffile.imwrite(tmp_path / "slice0031.tif", img, imagej=True, resolution=(1 / 0.007, 1 / 0.007),
                     metadata={"unit": "micron"})
    rgb = np.stack([img] * 3, axis=-1)
    rgb[10, 5:40] = (255, 0, 0)
    tifffile.imwrite(tmp_path / "slice0031_Basalamina.tif", rgb, photometric="rgb", resolution=(72, 72),
                     resolutionunit="INCH", software="Adobe Photoshop 26.9 (Windows)",
                     description="ImageJ=1.54f\nunit=micron\n")
    _, sigs = formats.read_signals(str(tmp_path / "slice0031_Basalamina.tif"), lazy=False)
    assert len(sigs) == 2                                   # grey + annotation mask
    for s in sigs:
        sp = [a for a in s["axes"] if not a.get("navigate")]
        assert all(abs(a["scale"] - 0.007) < 1e-6 for a in sp), sp
        assert "slice0031.tif" in s["calibration"]
    (tmp_path / "slice0031.tif").unlink()                    # no original: uncalibrated, with a note
    _, sigs = formats.read_signals(str(tmp_path / "slice0031_Basalamina.tif"), lazy=False)
    assert all(a["scale"] == 1.0 for a in sigs[0]["axes"]) and "uncalibrated" in sigs[0]["calibration"]
