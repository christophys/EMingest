# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""NOMAD schema of the TEM data sets brought in with emingest (dashboard / action).

* ``ELNTEMExperiment`` -- a ``Measurement`` (NOMAD base section; with the NOMADMeasurementsCategory of
  nomad-measurements if installed) with the metadata of the NXem application definition (experiment, project,
  sample with its history as rich text, instrument, users as ``Author`` with ORCID and NOMAD account), the data
  files (format, kind, shape) and the NXem files made from them; the description is a rich-text field.  The users
  become the authors of the entry.
* ``TEMConversion``    -- an ``Analysis``: which data file gave which NXem file (status, validation warnings), with
  a reference to the ELN entry.
"""
import re

from nomad.datamodel.data import ArchiveSection, Author, AuthorReference, EntryData
from nomad.datamodel.metainfo.annotations import ELNAnnotation, ELNComponentEnum
from nomad.datamodel.metainfo.basesections import Analysis, Measurement
from nomad.metainfo import Quantity, SchemaPackage, Section, SubSection

from ..authors import set_entry_authors, split_name

try:  # nomad-measurements (FAIRmat-NFDI/nomad-measurements)
    from nomad_measurements.general import NOMADMeasurementsCategory
    _CATEGORIES = [NOMADMeasurementsCategory]
except Exception:  # noqa: BLE001
    _CATEGORIES = []

m_package = SchemaPackage(name="emingest_nomad")

S = ELNComponentEnum.StringEditQuantity
R = ELNComponentEnum.RichTextEditQuantity
N = ELNComponentEnum.NumberEditQuantity
B = ELNComponentEnum.BoolEditQuantity
D = ELNComponentEnum.DateTimeEditQuantity
F = ELNComponentEnum.FileEditQuantity
U = ELNComponentEnum.URLEditQuantity


class TEMSampleInfo(ArchiveSection):
    """The specimen (NXem /ENTRY/sample)."""
    m_def = Section(label="Sample")
    name = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    identifier_sample = Quantity(type=str, description="ID of the sample", a_eln=ELNAnnotation(component=S))
    identifier_owner = Quantity(type=str, description="the ID given by the owner of the sample",
                                a_eln=ELNAnnotation(component=S))
    identifier_parent = Quantity(type=str, description="ID of the material / wafer the sample comes from",
                                 a_eln=ELNAnnotation(component=S))
    chemical_formula = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    atom_types = Quantity(type=str, description="elements, comma-separated", a_eln=ELNAnnotation(component=S))
    components = Quantity(type=str, description="components of a composite / multilayer sample: name: formula "
                                                "(space group); ...", a_eln=ELNAnnotation(component=S))
    is_simulation = Quantity(type=bool, default=False, a_eln=ELNAnnotation(component=B))
    preparation_date = Quantity(type=str, description="ISO 8601", a_eln=ELNAnnotation(component=S))
    physical_form = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    thickness = Quantity(type=float, a_eln=ELNAnnotation(component=N))
    thickness_unit = Quantity(type=str, default="nm", a_eln=ELNAnnotation(component=S))
    history = Quantity(type=str, description="history and preparation of the sample",
                       a_eln=ELNAnnotation(component=R))


class TEMInstrumentInfo(ArchiveSection):
    """The microscope (NXem /ENTRY/measurement/instrument)."""
    m_def = Section(label="Instrument")
    name = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    location = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    type = Quantity(type=str, description="tem | sem | fib", a_eln=ELNAnnotation(component=S))
    vendor = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    model = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    serial_number = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    identifier = Quantity(type=str, description="persistent ID of the microscope", a_eln=ELNAnnotation(component=S))
    acceleration_voltage = Quantity(type=float, unit="V", a_eln=ELNAnnotation(component=N, defaultDisplayUnit="kV"))
    emitter_type = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    operation_mode = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    detectors = Quantity(type=str, a_eln=ELNAnnotation(component=S))


class TEMAuthor(Author, ArchiveSection):
    """A user of the data set (NXem /ENTRY/userID): NOMAD's ``Author`` with ORCID, role and contact.

    ``name`` is derived from first and last name (as in ``Author``); ``user`` links the person to their account in
    this NOMAD (component ``AuthorEditQuantity``: search the users of this NOMAD, or enter somebody else).  The
    users of the data set become the authors of the entry (``entry_coauthors``, shown under "Authors"), see
    :mod:`emingest_nomad.authors`."""
    m_def = Section(label="Author", label_quantity="name")
    user = Quantity(type=AuthorReference, description="the person in this NOMAD (registered user) or as author "
                                                      "entered by hand",
                    a_eln=ELNAnnotation(component=ELNComponentEnum.AuthorEditQuantity, label="NOMAD user"))
    first_name = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    last_name = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    orcid = Quantity(type=str, description="ORCID iD (https://orcid.org/0000-...)", a_eln=ELNAnnotation(component=U,
                                                                                                         label="ORCID"))
    affiliation = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    email = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    role = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    address = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    telephone_number = Quantity(type=str, a_eln=ELNAnnotation(component=S))

    def user_id(self):
        u = self.user
        if isinstance(u, str):
            return u
        return getattr(u, "user_id", None) or ""

    def normalize(self, archive, logger):
        super().normalize(archive, logger)
        u = self.user
        if u is not None and not isinstance(u, str):          # a NOMAD user or an author entered by hand
            for k in ("first_name", "last_name", "affiliation"):
                if not getattr(self, k) and getattr(u, k, None):
                    setattr(self, k, getattr(u, k))
        if self.last_name and not self.first_name and " " in self.last_name.strip():
            self.first_name, self.last_name = split_name(self.last_name)       # full name typed into one field
        if self.orcid:
            m = re.search(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", self.orcid)
            if m:
                self.orcid = f"https://orcid.org/{m.group(0)}"


TEMUser = TEMAuthor                                    # name before 0.5


class TEMDataFile(ArchiveSection):
    """A data file of the data set."""
    m_def = Section(label_quantity="name")
    name = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    file = Quantity(type=str, a_browser=dict(adaptor="RawFileAdaptor"), a_eln=ELNAnnotation(component=F))
    kind = Quantity(type=str, description="image, diffraction pattern, spectrum, focal series, tilt series, 4D-STEM, "
                                          "spectrum image ...", a_eln=ELNAnnotation(component=S))
    format = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    shape = Quantity(type=int, shape=["*"])
    size_mb = Quantity(type=float, a_eln=ELNAnnotation(component=N))
    note = Quantity(type=str, a_eln=ELNAnnotation(component=S))


class ELNTEMExperiment(Measurement, EntryData):
    """TEM data (images, diffraction, spectra, series, 4D-STEM, spectrum images ...) with their metadata."""
    m_def = Section(categories=_CATEGORIES, label="TEM data set (emingest)",
                    a_eln=ELNAnnotation(lane_width="700px"))
    experiment_alias = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    end_time = Quantity(type=str, description="ISO 8601", a_eln=ELNAnnotation(component=S))
    project_name = Quantity(type=str, a_eln=ELNAnnotation(component=S))
    elabftw_entry = Quantity(type=str, description="the experiment / resource in elabFTW",
                             a_eln=ELNAnnotation(component=U))
    eln_file = Quantity(type=str, description="the elabFTW export (.eln) the metadata were read from",
                        a_eln=ELNAnnotation(component=S))
    acquisition_folder = Quantity(type=str, description="folder of the acquisitions as recorded in the session",
                                  a_eln=ELNAnnotation(component=S))
    eln_data_file = Quantity(type=str, description="metadata for pynxtools (eln_data.yaml)",
                             a_browser=dict(adaptor="RawFileAdaptor"), a_eln=ELNAnnotation(component=F))
    nxem_files = Quantity(type=str, shape=["*"], a_browser=dict(adaptor="RawFileAdaptor"))
    sample_info = SubSection(section_def=TEMSampleInfo)
    instrument_info = SubSection(section_def=TEMInstrumentInfo)
    users = SubSection(section_def=TEMAuthor, repeats=True)
    data_files = SubSection(section_def=TEMDataFile, repeats=True)

    def normalize(self, archive, logger):
        super().normalize(archive, logger)
        if not self.method:
            self.method = "TEM"
        people = []
        for a in self.users or []:
            people.append({"first_name": a.first_name, "last_name": a.last_name,
                           "affiliation": a.affiliation, "user_id": a.user_id()})
        if people:
            set_entry_authors(archive, people, logger=logger)
        try:
            if self.tags:
                archive.metadata.comment = archive.metadata.comment or ", ".join(self.tags)
        except Exception:  # noqa: BLE001
            pass


class TEMConversionRecord(ArchiveSection):
    m_def = Section(label_quantity="name")
    name = Quantity(type=str)
    input_files = Quantity(type=str, shape=["*"], a_browser=dict(adaptor="RawFileAdaptor"))
    nxem_file = Quantity(type=str, a_browser=dict(adaptor="RawFileAdaptor"), a_eln=ELNAnnotation(component=F))
    status = Quantity(type=str)
    message = Quantity(type=str)
    validation_warnings = Quantity(type=int)
    runtime = Quantity(type=float, unit="s")


class TEMConversion(Analysis, EntryData):
    """Conversion of TEM data files to NeXus NXem (pynxtools)."""
    m_def = Section(label="TEM data -> NXem (emingest)")
    eln_entry = Quantity(type=ELNTEMExperiment, a_eln=ELNAnnotation(component=ELNComponentEnum.ReferenceEditQuantity))
    software = Quantity(type=str)
    conversions = SubSection(section_def=TEMConversionRecord, repeats=True)


m_package.__init_metainfo__()
