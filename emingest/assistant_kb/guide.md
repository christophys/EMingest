# EMingest: what the fields mean

## The NOMAD project
A NOMAD project (upload) collects the files and entries of one or more data sets. Create one per study or per
microscope session series; you can add later sessions to the same project. Only you (and the co-authors) see it
until you publish it.

## Experiment (session)
* **Title**: a short name of the session, e.g. "STO/BTO interface, HRSTEM" or "Lung alveolar basement membrane".
* **Description**: the aim of the session in one or two sentences: what was examined and why.
* **Start and end time**: when the data were recorded. EMingest takes them from the time stamps in the files.

## Specimen (sample)
In NOMAD the specimen is a *CompositeSystem* (base section): name, ID, elemental composition, components,
description (history and preparation) and preparation date.
* **Name**: how you call it, e.g. "Os80_IIb" or "STO lamella 12".
* **ID**: a unique identifier (eLabFTW, lab book). All data sets of the specimen in NOMAD are linked by it.
* **Chemical formula or elements**: for crystals the formula (Hill notation, e.g. O3SrTi), for complex or
  biological specimens the elements (resin-embedded tissue: C, H, O, N, P, S).
* **Components**: phases or layers, e.g. "film: BaTiO3; substrate: SrTiO3 (Pm-3m)".
* **Physical form**: bulk, foil, thin_film, powder (NXem), or lamella, nanoparticles, flake, other.
* **History and preparation**: how the specimen was made (FIB lift-out, ultramicrotomy, staining, ...).
* **Thickness**: if known, e.g. 50 nm for an ultramicrotome section.

## Microscope (instrument)
In NOMAD the microscope is an *Instrument* (base section) entry, shared by all its data sets: name, ID, vendor,
model, electron source, nominal high tension, capabilities and detectors. The settings of each acquisition
(mode, high tension, detector, exposure, defocus, stage) are read from the data files, not from this form.

## People
The operator and everybody else involved, with ORCID if possible. Users who have a NOMAD account become
co-authors of the project and can edit its metadata.

## Upload and conversion
The files are uploaded into the project; EMingest converts them to NeXus NXem, either right away or on a NOMAD
worker for large data. The original files are kept next to the NeXus files.

## Transfer to another NOMAD Oasis
EMingest also moves data sets from one Oasis to another without converting them again. Load the NXem (.nxs) files
in tab 1, together with their eln_data.yaml if there is one: their metadata go into tab 2 and the authors into
tab 4, and tab 4 switches to "another NOMAD or another project" and "no conversion". Connect to the other Oasis in
tab 4 with its address and an API token of that Oasis, choose a project, update the metadata if needed, and press
upload: the NXem files are copied into the data-set folder with a new ELN entry and README.

## API token
An API token lets EMingest act in a NOMAD in your name (another Oasis, or a dashboard running outside NOMAD).
Make one in that NOMAD: profile menu (top right) -> Settings -> Tokens, new token with the scopes uploads:read and
uploads:write (and users:read, users:invite for co-authors), Create, copy it and paste it into the token field of
tab 1 (NOMAD of the data) or tab 4 (NOMAD of the results). Tokens are valid for 30 days by default and can be
extended. Treat a token like a password: never paste it into the chat or send it to anybody; delete it in NOMAD if
it may have leaked. Inside NOMAD's own dashboard no token is needed for that NOMAD.

## Logging in to NOMAD
Oases usually use the central NOMAD accounts (nomad-lab.eu): one user name and password for every Oasis. If the
dashboard says you are not signed in, open it from the NOMAD page at the same address you logged in with
(localhost and 127.0.0.1 count as different), or paste an API token in tab 1.

## Projects, co-authors and publishing
A project (an upload in NOMAD) is a folder of files and entries that is shared and published together; until it
is published only its members see it. Authors with a NOMAD account become co-authors of the project. Published
projects are public and can no longer be changed.

## File names and README
EMingest names folders and files after the file naming convention of the CRC 1772 (FU / HU research data
management), which is used for all data:
`{PROJ}_{NAMEABR}_{EXP}_{SAMPLE}_{MEAS}_{YYYYMMDD}_{###}_{version}.{ext}`, e.g.
`A01_MM_TEM_CNTonG_Img_20270101_018.dm4`. PROJ is the project code (e.g. A01), NAMEABR the initials of the data
creator, EXP the technique (TEM, STEM, SEM), SAMPLE a short sample code, MEAS the measurement (Img, Diff, EELS,
EDX, 4D ...), then the date of acquisition, a sequence number and, for processed data, the version or processing
stage (BG, FT ...). Only letters, digits and dashes inside a field, underscores between fields, ideally at most
50 characters. The session folder is `{PROJ}_{NAMEABR}_{EXP}_{SAMPLE}_{YYYYMMDD}` in `EM/`. Every folder gets a
README.md that explains the codes, the contents and the provenance, and lists the original file names; an
existing README is never overwritten -- keep it up to date.
