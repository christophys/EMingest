# EMingest

**User manual:** [EMingest manual (PDF)](docs/EMingest_manual.pdf) · [PowerPoint](docs/EMingest_manual.pptx) — step by step with screenshots, including local installation and NOMAD API tokens.

**Bring electron microscopy data of any kind and format into [NOMAD](https://nomad-lab.eu) — with the metadata
that makes it findable and reusable.**

EMingest is a NOMAD plugin (dashboard + action + ELN schema) and a small Python package. In one browser page you

1. **upload** any number of files of any size — images, diffraction patterns, EELS/EDS spectra, focal series,
   tilt series, 4D-STEM data sets, spectrum images … — in every format that
   [rosettasciio](https://hyperspy.org/rosettasciio/) or [pynxtools-em](https://github.com/FAIRmat-NFDI/pynxtools-em)
   can read, **Nion Swift exports** (`.npy` + `.json`, or both in a `.zip`) and **OME-TIFFs** (e.g. TRS ImageSP on
   a Zeiss EM 906: calibrated, data bar removed, header metadata into the form);
2. **describe** them in a form that follows the NeXus **NXem** application definition, with rich-text fields for
   the experiment and the history of the sample — or **import** all of that from **elabFTW**: from a running
   server or from its `.eln` export (also on another computer, over SSH), including **TEM sessions** that link
   sample, microscope and acquisition folder, one at a time or in **batches**;
3. **store** everything in a NOMAD project, built on NOMAD's **base sections** (the session as `Measurement`, the
   specimen as `CompositeSystem`, the microscope as `Instrument`, shared by all its data sets), plus the data
   **converted to NXem**, either right away or by a NOMAD **action** on a worker;
4. **name** folders and files after the **file naming convention** of the CRC 1772 research data management
   (`{PROJ}_{NAMEABR}_{EXP}_{SAMPLE}_{MEAS}_{YYYYMMDD}_{###}_{version}.{ext}`) and write a **README.md** for each
   folder that explains the codes, the contents and the provenance;
5. or let the **chatbot** (tab 5) guide a first-time user through all of it: it asks the right questions,
   suggests answers from the files, earlier data sets and a knowledge base that you can extend, and uploads.

The dashboard runs inside NOMAD and uses your NOMAD login; the same app also runs in Jupyter, Voilà or as a
stand-alone web app.

> The screenshots below were taken with the dashboard running inside a NOMAD app, using the synthetic test data of
> this repository and a test elabFTW server.

---

## 1 · Add files

![Tab 1: files](docs/screenshots/01_files.png)

The top of tab 1 is the **data source panel**, the same in all NOMAD dashboards of this distribution (EMingest,
inlineHolo, fit4DSTEM, fitLARBED; module `emingest/datasource.py`, see [below](#the-shared-data-source-panel)):

* **From NOMAD:** by default the NOMAD the dashboard runs in (your NOMAD login is used, no token needed). Any
  other NOMAD can be chosen (HU Oasis, central NOMAD, test server, or an address). The **API token** entered here
  is used for that NOMAD — for reading its projects and for uploading — and replaces the login of the GUI once it
  has expired. It is kept for this session only.
* **Project:** one of your projects, a **new project** (offered as long as you have fewer open projects than your
  NOMAD allows), or **another project** by its upload ID. Its files are shown as a tree: select files or folders
  and click *process the selected files* — they become files of the data set without being uploaded again (inside
  NOMAD they are read where they are). Clicking a folder makes it the **folder of the data set** (where the NXem
  files and the ELN entry go; clicking an `original_data` folder chooses the folder above it).
* **From your computer:** drop files on the drop zone (or click it). Any number of files of any size is
  transferred in chunks with a progress bar. With *also store them in the NOMAD project* they go straight into the
  folder of the data set (its `original_data` subfolder if the originals are kept, see tab 4) — type the folder or
  click one in the tree; otherwise they are kept here until the data set is uploaded in tab 4.
* *How does this work?* opens the explanations.
* Every file is opened lazily and classified: **format**, which library **reads** it, the **kind** of data
  (image, diffraction pattern, spectrum, spectrum image, focal series, tilt series, 4D-STEM, …) and its **shape**.
  The kind can be corrected for selected files. Files that no reader understands (notes, PDFs, …) are kept and
  uploaded as they are.
* *metadata from the files* copies high tension, microscope and acquisition time found in the files into the form.

## 2 · Describe the data

![Tab 2: metadata](docs/screenshots/02_metadata.png)

* The form contains the fields that **NXem** and pynxtools ask for: `*` **required**, `°` **recommended**. The bar
  at the top lists what is still missing and turns green when everything is filled in.
* **Description of the experiment** — a rich-text editor (bold, italic, headings, lists, links, sub/superscript,
  pasted tables and images). It becomes the description of the NOMAD ELN entry and, as plain text, of the NXem
  files.
* Experiment, project, tags, **users** (name, affiliation, e-mail, **ORCID**, role), sample, instrument (vendor,
  model, type, high tension, electron source, mode, detectors).
* **Users are the authors** of the data in NOMAD: they appear under *Authors* of the ELN entry and of every NXem
  entry. The button with the person icon links a user to their **account on this NOMAD** (search by name; with
  several matches you choose); you are linked automatically when you connect, and on upload every user whose
  name matches exactly one account is linked. Users without an account are listed with name and affiliation.
* *Reuse metadata* fills the form from an earlier data set (`*.eln_data.yaml` or `*.archive.yaml`).
* *Templates* keep the metadata of the form for later data sets: *save* stores it under a name, for your NOMAD
  account or — *for all users* — for everyone on this NOMAD (e.g. the settings of an instrument); *load* fills
  the form (empty fields, or all with *overwrite filled fields*); *delete* removes your templates. *download*
  saves the metadata as a `.emingest-metadata.yaml` file on your computer, *Load from disk* reads such a file
  (or an `eln_data.yaml` / ELN archive). The eLabFTW link of a data set is not kept in templates.

![Tab 2: users linked to their NOMAD accounts](docs/screenshots/02_authors.png)

![Tab 2: metadata templates](docs/screenshots/02_templates.png)

![Tab 2: sample and its history](docs/screenshots/02_sample.png)

The **sample** section with its own rich-text field for the **history and preparation** of the specimen.

## 3 · Import from elabFTW

![Tab 3: elabFTW import](docs/screenshots/03_elabftw.png)

Paste the address of an elabFTW experiment or resource (as shown in your browser) and an API key with read access:

* title, date, main text, tags and author (with ORCID) of the entry;
* **extra fields** recognised by their names — sample, sample ID, chemical formula, elements, preparation date,
  thickness, microscope, vendor, model, high tension, mode, detector, location, project, …;
* the **linked sample** resource: its name, ID, extra fields and main text (→ sample history);
* the **attachments**, which can be added to the files of tab 1.

*use metadata* fills only empty fields (unless *overwrite* is ticked) and appends the elabFTW text to a description
you have already written. The API key stays in the memory of your session; it is never stored or passed on.

### Without a running elabFTW: the `.eln` export

elabFTW exports a team with `bin/console export:eln <team ID>` (or from the export tab of the profile page) into one
`.eln` file — an RO-Crate with all experiments, resources, their extra fields, links and attachments. Choose
**.eln export file** as source and give

* a file added in tab 1, an `.eln` file **already in the NOMAD project** (in any folder, e.g. `original ELN/`;
  listed as *in NOMAD: …*, read in place), a path on the machine running EMingest, or
* a location on another computer, written like for `scp`: `user@host:/var/elabftw/exports/team1.eln`, or a folder
  (`sftp://user@host:2222/exports/` — the newest `.eln` is taken). EMingest connects over SSH (key, agent or
  password, under *SSH access*) and reads the archive in place, transferring only its index, the metadata and
  the attachments you choose. An unknown host key is shown with its fingerprint to compare and accept.

The entries are listed (TEM sessions, experiments, resources) and imported exactly as from the server.

![Tab 3: a TEM session from an .eln export](docs/screenshots/06_eln_session.png)

### TEM sessions (tem-provenance templates)

EMingest understands the eLabFTW workflow of [tem-provenance](https://github.com/erotunno/tem-provenance): a
**Sample** resource registered on arrival, a **TEM Microscope** resource, and a **TEM Session** experiment that links
both and records start and end (facility-local time) and the `Path` of the acquisition folder. Reading a session
follows those links, like tem-provenance's exporter:

* the session's elabid as experiment identifier, start and end converted to UTC (ambiguous local times are refused),
  objective, notes and session record as description, with a provenance note;
* the sample: name, **persistent eLabFTW ID** (`identifier_sample`) and the **owner's sample ID**
  (`identifier_owner`) side by side, the parent sample's elabid, formula, elements from all formulas, **components**
  of multilayer samples (`<name>_formula` / `<name>_space_group` in the *Materials* group), thickness, form,
  preparation date and the reception and preparation record as sample history;
* the microscope: name, vendor, model, identifier, electron source, high tension, and its **capabilities** (what it
  can do, e.g. "STEM, EELS") -- kept as capabilities of the instrument, *not* as the mode of an acquisition, which
  comes from each data file.

*add the files of the acquisition folder* copies all files of the session's folder into tab 1 — from this computer
or over SSH; a **path mapping** translates the path recorded in eLabFTW (e.g. `/mnt/storage=user@nas:/data`).
Files whose acquisition time lies outside the session are marked (specimen attribution unverified).

![Tab 1: the files of a session's acquisition folder](docs/screenshots/07_session_files.png)

### Batch ingestion

![Batch: several TEM sessions to NOMAD](docs/screenshots/08_batch.png)

*Batch* turns any number of sessions (`12, 15-18`, or all sessions of an `.eln` file) into one folder each in the
NOMAD project: ELN entry, all acquisition files and — as chosen in tab 4 — the NXem conversion. *check* runs
everything except the upload and lists what is missing. The same is available on the command line, e.g. on the
workstation next to the lab storage:

```bash
emingest-ingest --eln elab@eln.lab.org:/var/elabftw/exports/ --all \
                --map /mnt/storage=/data/tem --nomad-url https://oasis.lab.org/nomad-oasis/api/v1 \
                --new-project "TEM sessions 2026"
emingest-ingest --config ../tem-provenance/config.yml 12 15-18        # its eLabFTW / NOMAD settings
emingest-ingest --nxs session-12.nxs --upload-id <id>                 # NXem files written by tem-provenance
```

Keys come from `ELABFTW_API_KEY` / `NOMAD_API_KEY` (as in tem-provenance) or a prompt. Details:
[docs/ELABFTW.md](docs/ELABFTW.md).

## 4 · Upload to NOMAD and convert to NXem

![Tab 4: upload with conversion in the dashboard](docs/screenshots/04_nomad_local_conversion.png)

Choose the project and folder and how the data are converted to **NeXus NXem**:

* **with the NOMAD action, on a worker** — recommended for large data; the dashboard follows its progress;
* **here, before uploading** — as above: every file is converted and validated, and the result is shown together
  with the **workflow** that is stored in NOMAD (metadata + data files → one conversion task per file → NXem
  files);
* **no conversion**.

**Progress:** *Upload to NOMAD* shows every step with its state, details and duration, and an overall progress
bar: check of the metadata, ELN entry, NXem conversion (file by file), packing, waiting while NOMAD still processes
the project, transfer (MB, MB/s, time left), NOMAD's processing (its status message and the entries processed),
co-authors and the conversion action on a NOMAD worker.

![Tab 4: progress of the upload](docs/screenshots/04_progress.png)

**Original data:** *also upload the original data, into the subfolder* `original_data` (the name can be
changed). Optional when converting here — leave it off to keep only the NXem files; always on for the NOMAD
action (it converts them there) and without conversion. Files that are already in NOMAD are never uploaded again.

![Tab 4: conversion by the NOMAD action](docs/screenshots/05_nomad_action.png)

With the action, the files are uploaded first and converted on a NOMAD worker afterwards.

**Stopping and retrying the conversion:** *Stop conversion* (next to *Upload to NOMAD*) ends a running conversion —
here (the converter process is ended; nothing is uploaded) or on the NOMAD worker (the action is stopped; the files
stay in the project). After a stopped or failed action two buttons appear: *Convert here instead* converts the data
set in the dashboard and adds the NXem files, the updated ELN entry and the conversion workflow to the same folder
of the project (the data files are not uploaded again), and *Retry on a NOMAD worker* starts the action again.
If the worker needs longer than the time limit (default 30 min, `EMINGEST_ACTION_LIMIT_MIN`; 0: wait), the action
is stopped and the data set is converted here automatically. A conversion that never starts usually means that no
worker runs the actions: on a development installation start one with `uv run poe cpuworker`.

What ends up in the NOMAD project:

```
tem/<session>/
  <file>.nxs                       one NXem file per data file (the main data) — NOMAD shows them as
                                   electron-microscopy entries, opening on the first image / diffraction
                                   pattern / spectrum / 4D-STEM data set
  <name>.archive.yaml              the session: a Measurement (description, samples and instruments as
                                   references, results = the NXem files, users as authors, data files with
                                   kind / format / shape, link to elabFTW)
  <name>.sample.archive.yaml       the specimen: a CompositeSystem (ID as lab_id, elemental composition,
                                   components, history, preparation date) -- not written if NOMAD already has
                                   an entry with the specimen's ID: the session refers to that one
  <name>.instrument.archive.yaml   the microscope: an Instrument (inventory ID / serial number as lab_id) --
                                   likewise shared by all data sets of the microscope
  <name>.eln_data.yaml             the metadata for pynxtools
  <name>.nxem.archive.yaml         conversion record: which file gave which NXem file, status, warnings
  <name>.workflow.archive.yaml     the workflow shown above
  original_data/<data files …>     as uploaded (optional, see above)
```

The users of the data set are the **authors** of these entries (NOMAD's *Authors*: the uploader plus the users —
linked to their NOMAD accounts where possible). With *also make the users with a NOMAD account co-authors of the
project* (tab 4, on by default) those users also become **co-authors of the upload**, so they can add and edit
metadata of their data while it is not published; untick it to list them as authors only.

### File names and README files

EMingest follows the *File Naming Convention* worksheet of the CRC 1772 (V02; FU / HU research data management,
after [K. Briney, doi:10.7907/894q-zr22](https://doi.org/10.7907/894q-zr22)) for all data, not only those of the
CRC (tab 4, *file names*; on by default, `EMINGEST_NAMING=off` to switch it off):

```
EM/A01_MM_TEM_CNTonG_20171130/                                 {PROJ}_{NAMEABR}_{EXP}_{SAMPLE}_{YYYYMMDD}
  README.md
  A01_MM_TEM_CNTonG_Img_20171130_001.nxs                       NXem file: same name as its data file
  A01_MM_STEM_CNTonG_EDX-SI_20170321_001.nxs
  original_data/README.md
  original_data/A01_MM_TEM_CNTonG_Img_20171130_001.emd         was "1532 Camera Ceta.emd"
  original_data/A01_MM_STEM_CNTonG_EDX-SI_20170321_001.emd     was "fei_SI_SuperX-HAADF_10frames_10x50.emd"
```

* **PROJ** project code (tab 4, or asked by the chatbot; known codes from the knowledge base), **NAMEABR** initials
  of the operator, **EXP** TEM / STEM (4D-STEM, spectrum images, STEM mode) / SEM / FIB, **SAMPLE** a short sample
  code (given, or made from the name with known abbreviations -- carbon nanotubes on graphene → `CNTonG` --, the
  formula, the components or the sample ID; at most 12 characters), **MEAS** from the kind of data (Img, Diff,
  EELS, EDX, Sp, 4D, SI, EELS-SI, EDX-SI, FS, TS, ...), the **date of acquisition** from the file, a **sequence
  number** in the order of acquisition, an optional **version** (processing stage, e.g. BG);
* only letters, digits and dashes within a field; names longer than 50 characters are flagged in the preview
  (*Preview names* in tab 4); sidecar files (`.mdoc`, Nion `.json`) are renamed with their data file, files in
  subfolders keep their subfolder; the original names are kept in the ELN entry and in the README;
* **README.md** in the data-set folder and in `original_data/`, after the worksheet's template: version, author,
  overview, the naming convention with every code used and its meaning, dataset contents, experiment summary and
  provenance (instrument, high tension, acquisition times, owner / location, sample, people with ORCID), and a
  measurement table with the original file names. An existing README is never overwritten -- it is yours to
  extend and keep up to date;
* the codes and their meanings (projects, experiments, measurements, versions, sample abbreviations) can be
  extended in the knowledge base (`naming:` in a YAML file, see `emingest/assistant_kb/knowledge.yaml`), e.g. the
  project codes of your CRC; batch ingestion of TEM sessions (tab 3) uses the same convention (folder template
  `EM/{convention}`).

![Tab 4: names after the file naming convention](docs/screenshots/09_file_names.png)

---

## 5 · Chatbot

The **Chatbot** tab first asks what the user wants to do: put new microscope data into NOMAD, **transfer** data
sets to another NOMAD Oasis, or get **help with NOMAD** (API tokens, logging in, projects and sharing). For new
data it asks one thing at a time -- the NOMAD project (or a new one), the
files, a title for the session, when it took place, the microscope, the specimen (name, ID, composition, form,
preparation), the aim, the people -- and fills in tabs 1–4. Every question comes with a suggestion where there is
one, confirmed with one click -- including the project code and the file names after the naming convention
(it shows how the files will be named and lets you change project code, initials and sample code): time stamps and
metadata of the files, the user's NOMAD account, microscopes of
earlier data sets (metadata templates, instrument entries in NOMAD), the knowledge base. Free answers ("a BaTiO3
film on SrTiO3, FIB lamella", "ultramicrotome sections, 70 nm, OsO4 and uranyl acetate on 18 Nov") are turned into
field values by a language model; questions ("what is the physical form?") are answered in between. At the end it
lists what is still missing, asks for the required fields and starts the upload, whose progress it shows.

![Tab 5: the chatbot](docs/screenshots/08_chatbot.png)

For a **transfer** it asks for the NXem files (tab 1), the other Oasis (one of the list or an address), checks the
connection made with an API token of that Oasis in tab 4, and the project there, then shows the summary with the
metadata taken from the files. A token typed into the chat is recognised, hidden and not kept (it is never sent to
the language model); the help explains where tokens belong.

**Without a language model** the chatbot does most of its work: the questions with one-click suggestions, and the
free answers that `emingest/rules.py` reads (dates and times, microscope with vendor / model / kV / room,
formulas and "film on substrate" with the physical form, preparation date and thickness, people with ORCID, e-mail
and role), typical specimens from the knowledge base, the help on tokens, logging in, projects and transfers, and
both kinds of transfer. A language model, if one is set, is asked only for long answers or what the rules left
open (materials named in words, long lab-book text, open questions, unusual wording); the rules' dates, numbers,
ORCID and formulas take precedence. The manual has a table of both.

### Transferring data sets between Oases

When tab 1 holds only NXem files (with their `eln_data.yaml`, ELN archive or README, if any), EMingest takes
their metadata into tab 2 and the authors into tab 4 (empty fields only; the `eln_data.yaml` / ELN archive of the
data set first, then the NXem files), and sets tab 4 to **another NOMAD** and **no conversion**. The NXem files are
copied as they are into the data-set folder of the other Oasis (no `original_data` folder), with a new ELN entry
(and README) from the metadata as they are now, so they can be updated on the way. Adding other data files undoes
the transfer setting, unless it was changed by hand.

If the files (or their data sets) **disagree** on a field, for example two different samples, the field is not
filled in, not required and not written into the new ELN entry: each file keeps its own value. Tab 4 and the
chatbot name these fields.

A **whole project** is transferred with *Transfer the project* in tab 4 (or the chatbot): every file of the project
of tab 1, with its folder, byte for byte (NeXus files, ELN entries, eln_data.yaml, README files), into a new or
existing project of the other Oasis, which processes them again (`emingest/transfer.py`; in parts of at most 5 GB).
References of ELN entries to entries of other projects still point to the first Oasis.

**Language model:** any OpenAI-compatible chat-completions endpoint; by default the HU LLM
(`https://llm3-compute.cms.hu-berlin.de/v1/chat/completions`, model `llm3`, temperature 0.1). Endpoint, API key,
model and the maximum number of tokens can be changed in the tab's settings (or `EMINGEST_LLM_URL`,
`EMINGEST_LLM_KEY`, `EMINGEST_LLM_MODEL`; `EMINGEST_LLM=off` to start without). Without a reachable model the
dialog still works: answers are taken as typed (formulas and element lists are recognised).

**Knowledge base -- extend it without reinstalling:** the assistant reads YAML files (microscopes with keywords,
typical specimens with their elements and form, better wording of questions, a glossary) and Markdown notes, which
it searches for every question (a small keyword RAG), from

* the built-in defaults (`emingest/assistant_kb/`: `knowledge.yaml` shows the format),
* a folder on the server: `EMINGEST_ASSISTANT_KB_DIR`, by default `.volumes/fs/emingest/assistant` next to the
  NOMAD files,
* a **NOMAD project**: put the files into its folder `emingest_assistant/` and give its upload ID in the tab's
  settings or in `EMINGEST_ASSISTANT_KB_UPLOAD`. Give your group access (co-authors / reviewers), so that the
  facility staff can keep it up to date; *Reload knowledge* takes changes at once.

---

## How the NXem conversion works

EMingest registers a pynxtools reader called `tem`:

1. **pynxtools-em** handles every file it has a vendor parser for and keeps the vendor metadata (Thermo Fisher
   Velox, Gatan, Nion, Bruker, EDAX, Oxford, JEOL, Hitachi, Tescan, Zeiss, MRC + mdoc …). For **Velox EMD** files
   EMingest corrects and completes the event metadata of pynxtools-em 0.4.6: optics, stage and scan values in
   the SI units Velox stores (m, rad, s -- the parser assumed nm, mm, mrad, µm and degrees), the operating mode in
   words (`TEM BrightField`), the active detector with exposure time and binning, illumination mode and spot
   size, the data type of the file and the NXdata axis indices (a pull request with the same fixes is prepared
   for pynxtools-em). Up to 0.5.11 a bug in EMingest made it fall back to step 2 for *every* file, losing these
   metadata (validation report, December 2026);
2. for everything else that **rosettasciio** reads (TIA .ser/.emi, Bruker .bcf, Merlin .mib, blockfile, TVIPS,
   DENS, HyperSpy .hspy/.zspy, generic TIFF/PNG …) each signal is written as an NXem event: `image_2d`,
   `image_3d` (focal / tilt / time series), `image_4d` (4D-STEM), `spectrum_0d` … `spectrum_3d` (spectra, line
   scans, spectrum images) — with axes, units and the checksum of the source file;
3. **Nion Swift exports** take the same path (see below);
4. the instrument, sample and user metadata of the form are added: the ORCID in the `ORCID` field of NXuser and
   the NOMAD account in `facility_user_id` (`nomad:<user ID>`) — not as `identifierNAME`, from which NOMAD would
   make a separate "identifier" entry for every user;
5. the default view (`@default` from the file root down to the NXdata group) points to the first data set: the
   image, diffraction pattern, spectrum, series, spectrum image or 4D-STEM data of the first event.

**Provenance in every NXem file:** the reader used and, for the generic path, why
(`process/input/context`; also in the conversion record and the result table); the source file with its SHA-256;
the **complete vendor metadata** as JSON in `/entry/noteID[note1]` (linked to the source by its checksum: nothing
the mapping leaves out is lost); **file values win** over those of the form or eLabFTW -- where they differ (e.g.
vendor, electron source) the file's value is kept and the difference is listed in a note; the session's nominal
values never go into the events; the specimen is linked to an event (`eventID/identifier_sample`) only if its
acquisition time lies within the session. **NeXus file names never contain spaces** (NOMAD cannot open such
files): EMingest replaces blanks -- and characters that break URLs -- by `_`, whether the name comes from a data file
(`Ceta 290 kx 1142.emd` → `Ceta_290_kx_1142.nxs`), from you (an output name, an existing `.nxs` file you add) or
from the batch import; folders in the upload get no spaces either.

With the required and recommended fields filled in, the NXem files validate without warnings. Each file is
converted in its own process, with limits on size and time, so one broken file does not stop the others.

### Nion Swift exports

Nion Swift exports a data item as `<name>.npy` (data) and `<name>.json` (calibrations and metadata). EMingest takes
both files of the same name together, or a `<name>.zip` that contains them (reading as in `nion2nxs` of
[fit4DSTEM](https://github.com/christophys/fit4DSTEM)):

* the **kind** comes from the dimension counts in the JSON (`collection_dimension_count`,
  `datum_dimension_count`, `is_sequence`), else from the shape: 4D → 4D-STEM, 3D with an energy axis → spectrum
  image, 2D → image …; the scan axes keep their calibration (nm), the camera axes of 4D-STEM are in pixels;
* "metadata from the files" in tab 1 fills the high tension, vendor (Nion), detector and acquisition time;
* the NXem file gets the data with axes and units, the high tension, and for the event the start time,
  semi-convergence angle, field of view and scan rotation (`/ENTRY/measurement/event1/instrument`);
* values are stored **losslessly** in the smallest type: integer counts (also when exported as floats) as
  uint16 / uint32, everything else in the original type; gzip-compressed;
* data larger than 256 MB (`EMINGEST_NION_MAX_MEMORY_MB`) are not loaded: they are streamed into the NXem file row
  by row, also out of a zip, so multi-GB 4D-STEM scans convert with little memory. The `.json` itself is uploaded
  next to the data.

### OME-TIFF (e.g. TRS ImageSP, Zeiss EM 906)

TIFFs with an OME-XML header (`ImageDescription`) are read with rosettasciio and completed from the header:

* **calibration** from `PhysicalSizeX/Y` (with unit) — the NXem image has its axes in nm instead of pixels;
* the **data bar** that ImageSP appends below the image (operator, date, specimen, magnification, HV, scale bar)
  is cut off (`SizeX` x `SizeY` of the header);
* the **form** (tab 2) is pre-filled: start time (`AcquisitionDate`, local time, see `EMINGEST_TIMEZONE`), vendor
  and model (`Microscope`), high tension (`Detector Voltage`) and instrument type, detector (manufacturer, model,
  type), sample name (`Image/Description`, the specimen) and the operator (`Experimenter`) as user with role
  *operator*; the file table shows magnification, HV and pixel size;
* **per file**: the form holds one set of metadata for all files of the data set, but each NXem file gets the
  values of its own header — start time, sample name, microscope (vendor, model, type, HV, detector) and the
  operator — so a series of images from different days or specimens keeps them apart. Everything the header
  does not contain (project, sample IDs, formula, description …) comes from the form;
* **the operator** of the header (often only initials, e.g. `ST`) can be completed in the form (e.g. *Sara Timm*
  with ORCID): the user stays linked to the operator of the file and is neither replaced nor added a second time
  (also when a user with these initials is typed in by hand); an image of another operator adds that operator.

**Colour images** (e.g. a TEM image saved as RGB after drawing a coloured outline on it in Photoshop): NeXus
stores numbers, not RGB triples, so the image is written as grey image (luminance) and the coloured pixels
(channels differing by more than 30 of 255) as a second image, a mask of the annotation (1 = annotated).
An image editor that re-saves an ImageJ TIFF replaces its pixel size (e.g. by 72 dpi); EMingest notices this and
takes the pixel size of the original next to it (`x0031.tif` for `x0031_Basalamina.tif`, same image size), or
writes the image uncalibrated (in pixels) with a note.

Dates without a time zone (most microscopes) are taken as local time of `EMINGEST_TIMEZONE` (default
`Europe/Berlin`; the server's containers run in UTC).

## Install

**In NOMAD (nomad-distro-dev):**

```bash
cd nomad-distro-dev
git submodule add https://github.com/christophys/EMingest.git packages/EMingest
uv add packages/EMingest --extra nomad
uv sync
uv run poe start          # NOMAD;   second terminal:  uv run poe cpuworker   (runs the conversion action)
```

Then open *Dashboards → TEM data upload* in the NOMAD GUI. Details (environment variables, the action's API,
what the schema contains): [docs/NOMAD_PLUGIN.md](docs/NOMAD_PLUGIN.md).

**Without NOMAD:**

```bash
pip install "emingest[formats,remote] @ git+https://github.com/christophys/EMingest"
```

* Jupyter / Voilà: [`notebooks/emingest_app.ipynb`](notebooks/emingest_app.ipynb)
  (`from emingest.app import show; show()`) — uploads to any NOMAD with an API token;
* stand-alone web app: `solara run webapp/solara_app.py` (needs the `web` extra);
* Python / command line:

  ```python
  from emingest import convert, formats, metadata

  formats.inspect_file("scan.mib")["kind"]          # '4D-STEM'
  m = metadata.empty()
  m["entry"]["start_time"] = "2026-11-20 10:00"
  m["sample"].update(name="STO lamella", chemical_formula="SrTiO3", preparation_date="2026-11-01")
  m["instrument"].update(vendor="JEOL", model="ARM200F", voltage_kV=200)
  metadata.write_eln_data(m, "s1.eln_data.yaml")
  convert.convert_all(["a.dm4", "b.emd", "c.hspy"], "s1.eln_data.yaml", "out/")
  ```

  ```bash
  dataconverter --reader tem --nxdl NXem a.dm4 s1.eln_data.yaml --output a.nxs
  ```

## Repository

| | |
|---|---|
| `emingest/formats.py` | format and kind of a file, grouping of sidecar files (`.mdoc`, `.hdr`, `.json` …) |
| `emingest/nion.py` | Nion Swift exports (`.npy` + `.json`, `.zip`): metadata, lossless types, streaming |
| `emingest/ome.py` | OME-XML header of TIFFs: calibration, data bar, acquisition metadata |
| `emingest/metadata.py` | the form's fields (NXem required / recommended), checks, `eln_data.yaml` |
| `emingest/richtext.py` | rich-text editor widget, HTML sanitising, HTML → text |
| `emingest/elabftw.py` | elabFTW API v2 client and mapping to the form |
| `emingest/eln_archive.py` | elabFTW `.eln` exports (RO-Crate) with the interface of the API client |
| `emingest/remote.py` | files and folders on other computers over SSH / SFTP |
| `emingest/tem_session.py` | TEM sessions of the tem-provenance templates |
| `emingest/ingest.py`, `cli.py` | headless pipeline, batch ingestion, `emingest-ingest` |
| `emingest/nx_reader.py` | the pynxtools reader `tem` |
| `emingest/convert.py` | NXem conversion (one process per file, size and time limits) |
| `emingest/eln.py` | NOMAD ELN entry, conversion record and workflow |
| `emingest/nomad.py`, `nomad_project.py` | NOMAD API client, project choice, streamed uploads |
| `emingest/app.py` | the app (ipywidgets) |
| `emingest_nomad/` | NOMAD plugin: dashboard, action (Temporal workflow), schema |
| `tests/` | synthetic data of every kind, mock NOMAD and elabFTW servers, `.eln` exports, an SSH server, the action on a Temporal dev server |

Run the tests with `pytest tests`.

## Related

[inlineHolo](https://github.com/christophys/inlineHolo) (inline electron holography) and
[fit4DSTEM](https://github.com/christophys/fit4DSTEM) (4D-STEM CBED fitting) are NOMAD dashboards of the same
kind and can be installed in the same NOMAD.
[NOMAD_DataAssistant](https://github.com/christophys/NOMAD_DataAssistant) extends EMingest to every technique of
pynxtools and its plugins (XPS, ARPES, XAS, Raman, ellipsometry, XRD, STM/AFM, atom probe ...), with ELN functions.

### Extending the app

The app finds the modules of the kind of data through attributes that a subclass can replace (also per instance):
`App.md` (metadata: fields, checks, eln_data.yaml), `App.formats` (inspection), `App.cv` (conversion),
`App.elnm` (ELN archives), the properties `App.ingest` and `App.naming`, `App.SECTIONS`, `App.ACTION_ID`,
`App.NEXUS_DEFINITIONS` (NeXus files that make tab 1 a transfer), `App.ALLOW_NO_FILES` (ELN entries without data)
and `App.ASSISTANT` / `App._chat_context()` (the chatbot).

## License

BSD 3-Clause, see [LICENSE](LICENSE).

## The shared data source panel

`emingest/datasource.py` is the top of tab 1 of all four dashboards (EMingest, inlineHolo, fit4DSTEM,
fitLARBED), so that users find the same NOMAD connection, project choice, file tree and upload from their
computer everywhere. It needs only ipywidgets (and ipyvuetify for the chunked transfer); an app uses it like

```python
from emingest.datasource import DataSource

src = DataSource(what="a focal series", accept=(".dm3", ".nxs"), server_mode=True, work_dir=session_dir,
                 default_folder="focal_series", open_label="load the selected files",
                 on_nomad=lambda sel: ...,             # Selection(client, upload_id, paths): read lazily or src.fetch(sel)
                 on_local=lambda paths, stored: ...,   # transferred files; stored = {path: NOMAD location}
                 help_html="<p>app-specific notes</p>")
src.add_action("open as reference", lambda sel: ...)  # more buttons next to the tree
tab1 = W.VBox([src.box, ...])                          # src.summary(): a status line for other tabs
# results: src.client, src.url, src.token, src.upload_id, src.ensure_project(), src.upload_results(files, folder)
```

Inside NOMAD the dashboard page calls `src.use_this_nomad(nomad_token(cookies), api_candidates(headers,
root_path), public_api_url(headers, root_path))` (functions of the same module).

## The shared results and HPC blocks

Two more blocks of `emingest` are shared by the dashboards:

* **`emingest/target.py` — where the results go** (EMingest tab 4, inlineHolo tab 6, fit4DSTEM tab 4, fitLARBED
  tab 4). *Results go to* (•) the same NOMAD and project as the data (tab 1), or ( ) another NOMAD or project —
  then the same NOMAD dialog as in tab 1 appears (address or instance, API token, project, file tree). Below:
  folder, base name, file names after the file naming convention (PROJ, NAMEABR, EXP, SAMPLE, MEAS, version), a
  README.md describing the conversion / reconstruction (only where the folder has none), and the **authors**
  (name, affiliation, e-mail, ORCID, role; linked to NOMAD users; in EMingest they used to be in tab 2).
  EMingest uploads the whole data set there; files that came from the project of tab 1 are copied when the
  results go elsewhere. The NOMAD worker (conversion action) is available only in the NOMAD of the dashboard.
* **`emingest/hpc.py` — where a job runs** (fit4DSTEM, fitLARBED): a SLURM cluster over SSH (`hpc_ssh.py`:
  login node, user, password and one-time code for this login only, host-key check, SLURM settings of the server;
  start, queue, cancel, delete data) or a **Galaxy server** (`galaxy.py`; usegalaxy.eu by default): API key,
  history, tool (search, its inputs), the data sent (files in NOMAD are fetched by Galaxy with a short-lived
  signed link), status, and the outputs fetched into the folder of the results. The tool must be installed on
  that Galaxy server.
* **`emingest/browserstore.py` — remembered settings**: both blocks remember what was entered (results NOMAD,
  folders, base names, naming codes, README choice, authors, cluster servers and their SLURM settings, Galaxy
  server, history and tool) in cookies of the browser (`emd_*`, one year, shared by the dashboards of the same
  NOMAD) and offer it as default or suggestion the next time. Tokens, API keys, passwords and one-time codes are
  never stored.

