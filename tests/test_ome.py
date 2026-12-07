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
    assert m["users"] == [{"name": "ST", "role": "operator"}]


def test_convert_calibrated(ome_tif, tmp_path):
    ed = md.write_eln_data(full_meta(), str(tmp_path / "s.eln_data.yaml"))
    r = convert.convert_group([ome_tif], ed, str(tmp_path / "o.nxs"), isolate=False)
    assert r["status"] == "ok" and r["warnings"] == 0, r["log"][-1500:]
    with h5py.File(tmp_path / "o.nxs") as f:
        g = f["entry1/measurement/event1/image1/image_2d"]
        assert g["real"].shape == (48, 64) and g["axis_i"].attrs["units"] == "nm"
        assert abs(g["axis_i"][1] - 4.18787) < 1e-4 and g["axis_j"].shape == (48,)
        assert b"OME" in f["entry1/measurement/event1/image1/process/input/context"][()]
