# EMingest as a NOMAD plugin (dashboard + action + schema)

| entry point | type | what it does |
|---|---|---|
| `emingest_nomad.dashboards:emingest_dashboard` | dashboard | the app inside NOMAD at `{api_base_path}/dashboards/emingest/`, signed in with the user's NOMAD login |
| `emingest_nomad.actions:emingest_nxem_conversion` | action | converts the TEM data files of a folder of an upload to NXem on a NOMAD CPU worker |
| `emingest_nomad.schema_packages:tem_schema` | schema | `ELNTEMExperiment` (ELN of the data set, a `Measurement`; users as `TEMAuthor` = NOMAD `Author` + `orcid` + NOMAD account with `AuthorEditQuantity`) and `TEMConversion` (conversion record) |
| `emingest_nomad.normalizers:nxem_authors` | normalizer | the users of an NXem file (`/ENTRY/userID`) become the authors of its entry |
| `tem` in `pynxtools.reader` | pynxtools reader | `dataconverter --reader tem --nxdl NXem …` |

NOMAD ≥ 2.0 with the new GUI (dashboards and actions), pynxtools and pynxtools-em (part of the NOMAD distribution).

## Installation in nomad-distro-dev

```bash
cd nomad-distro-dev
git submodule add https://github.com/christophys/EMingest.git packages/EMingest
uv add packages/EMingest --extra nomad
uv sync
docker compose up -d          # infrastructure (MongoDB, Elasticsearch, Temporal, …)
uv run poe start              # NOMAD API + GUI
uv run poe cpuworker          # second terminal: the worker that runs the conversion action
```

Several Solara dashboards (EMingest, fit4DSTEM, inlineHolo) can be installed together: each runs its Solara
server in a child process of the NOMAD app behind a small proxy.

Environment variables of the NOMAD app (all optional): `EMINGEST_ELABFTW_URL` (elabFTW server preselected in
tab 3), `EMINGEST_NOMAD_API` (API address the dashboard uses, default: this NOMAD), `EMINGEST_DASHBOARD_URL`
(serve the app elsewhere and only link it from NOMAD), `EMINGEST_TIMEZONE` (time zone of dates without one, e.g. in
OME-TIFF headers; default `Europe/Berlin`). `EMINGEST_NAMING` (`off`: keep the file names instead of the file naming convention, see the README).
`EMINGEST_LLM_URL`, `EMINGEST_LLM_KEY`, `EMINGEST_LLM_MODEL`, `EMINGEST_LLM` (`off`: chatbot without language
model), `EMINGEST_ASSISTANT_KB_DIR` and `EMINGEST_ASSISTANT_KB_UPLOAD` (knowledge base of the chatbot, see the
README). `EMINGEST_ACTION_LIMIT_MIN` (default time limit in minutes for the conversion action, after which the dashboard
stops it and converts here; 0: no limit). `EMINGEST_WAIT_PROCESSING_S` (how long an upload waits while NOMAD still processes the
project and refuses new files with "blocked by another process"; default 1800 s). `EMINGEST_LOCAL_ROOTS` (folders of the NOMAD
server, separated by `:`, from which the dashboard may read `.eln` exports and acquisition folders — none by default;
other computers are reached over SSH), `EMINGEST_PATH_MAP` (default path mapping of acquisition folders,
`old=new;old=new`). See [ELABFTW.md](ELABFTW.md) for the `.eln` import, TEM sessions and batches.

## Using the dashboard

New GUI → *Dashboards* → *TEM data upload* (or `http://localhost:8000/nomad-oasis/dashboards/emingest/`).

1. **Files:** *From your computer* — choose any number of files; they are transferred in chunks (progress bar)
   into a folder of the session. Format, reader (pynxtools-em / rosettasciio / "as is"), kind and shape are
   shown; the kind can be changed for selected files. *metadata from the files* puts the high tension,
   microscope and acquisition time found in the files into empty fields of tab 2.
2. **Metadata:** `*` required, `°` recommended by NXem; the line at the top lists what is missing. Two rich-text
   editors: description of the experiment, history and preparation of the sample. *Templates* save the metadata
   for later data sets (per NOMAD user, or for all users; stored in `EMINGEST_TEMPLATE_DIR`, by default
   `.volumes/fs/emingest/metadata-templates` next to the NOMAD files), and download / load it as a file.
   *Reuse metadata* fills the form
   from an `*.eln_data.yaml` or `*.archive.yaml` of an earlier data set (add it in tab 1).
3. **elabFTW:** paste the address of the experiment or resource as shown in the browser
   (`…/experiments.php?mode=view&id=42`, `…/database.php?mode=view&id=7`) or the server address plus type and ID,
   and an API key (elabFTW: *User panel → API keys*, read access). *read entry* shows what was found; *use
   metadata* puts it into tab 2 (only empty fields, unless *overwrite* is ticked; the elabFTW text is appended to a
   description that is already there); *add selected attachments* downloads the attachments into tab 1. The key is
   kept only in memory for the session and is never passed to the action or written to NOMAD.

   Mapping: title → title, date → start, main text → description, tags → tags, author → user (with ORCID), extra
   fields by name (*Sample*, *Sample ID*, *Chemical formula* / *Composition*, *Elements*, *Preparation date*,
   *Thickness*, *Microscope* / *Instrument*, *Vendor*, *Model*, *High tension* / *Voltage*, *Mode*, *Detector*,
   *Location*, *Project* …), linked resource of category *Sample* (or the only linked resource) → sample name, ID
   (`elabftw:items/<id>`), its extra fields and its main text → sample history. A link to the elabFTW entry is kept
   in the ELN entry.
4. **To NOMAD:** new upload (name) or one of your unpublished uploads, folder (default `tem/<title>`), base name.
   NXem conversion *with the NOMAD action* (on a worker, for large data; the dashboard shows its progress),
   *here, before uploading*, or none. Files larger than the limit are not converted. The upload is refused while
   required fields are missing unless the box is ticked.

What ends up in the folder of the upload:

```
tem/<title>/
  <file>.nxs                         one NXem file per data file (+ sidecars), processed by NOMAD as NXem entries;
                                     default view: the first data set of the file
  <name>.archive.yaml                ELN entry (ELNTEMExperiment): description, sample, instrument, users,
                                     data files with kind / format / shape, link to elabFTW
  <name>.eln_data.yaml               metadata for pynxtools (NXem)
  <name>.nxem.archive.yaml           conversion record (TEMConversion): input files → NXem file, status, warnings
  <name>.workflow.archive.yaml       workflow: metadata + data files → one conversion task per file → NXem files
  original_data/<data files …>       as uploaded (optional when converting in the dashboard; name can be changed)
```

Files chosen in the file tree of tab 1 (already in the project) stay where they are and are not uploaded again;
inside NOMAD the dashboard reads them in place.

### Authors

NOMAD's *Authors* of an entry are its main author, the coauthors of the upload and the entry's `entry_coauthors`.
EMingest puts the users of the data set into `entry_coauthors` — of the ELN entry (schema) and of every NXem entry
(normalizer `nxem_authors`, which reads `/ENTRY/userID`): a user with a NOMAD account (linked in tab 2, or the only
user of this NOMAD with exactly that name) as that user, everybody else as an `Author` with name and affiliation.
Users with a NOMAD account are also made coauthors of the upload (`POST /uploads/{id}/edit`, coauthors add; option
in tab 4, on by default), so they can add and edit metadata while the upload is not published. In the NXem files the
ORCID is the NXuser field `ORCID` and the account `facility_user_id = nomad:<user ID>`; EMingest no longer writes
`identifierNAME` for users, because pynxtools makes a separate "identifier" entry (`…userID_identifier…`) from
each of them. (Sample identifiers are still written as `identifierNAME`, so all files of a sample point to one
identifier entry.)

## The action

New GUI → *Actions* → *emingest: convert TEM data to NXem*, started by the dashboard, or via the API:

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     http://localhost:8000/nomad-oasis/api/v1/actions/emingest_nomad.actions:emingest_nxem_conversion/start \
     -d '{"data": {"upload_id": "<upload id>", "folder": "tem/session_01"}}'
```

Input: `upload_id`, `folder` (default: upload root) or a list of `files`, `eln_data` (default: the
`*eln_data.yaml` of the folder, or of the folder above an `original_data` folder), `eln_entry` (default: the
`.archive.yaml` next to it), `output_folder` (default: the folder, or the folder above `original_data`), `name`, `max_file_gb`, `timeout_minutes_per_file`, `timeout_hours`.

Steps (Temporal workflow `ConversionWorkflow`, CPU queue): `stage_conversion` (access check: only authors and
co-authors of an unpublished upload; data files of the folder that rosettasciio or pynxtools-em can read, grouped
with sidecar files such as `.mdoc`; read in place where the worker sees the upload's files) → `convert_files`
(one pynxtools conversion per file in a child process with a time limit; heartbeats; cancellation within seconds;
a file that fails is reported, the others continue) → `publish_conversion` (NXem files, conversion record and
workflow added to the upload). The result lists converted, failed and skipped files.

## The NXem conversion (reader `tem`)

1. pynxtools-em (`em` reader) for the ELN file and every data file it knows — vendor metadata (Velox, Gatan,
   Nion, Bruker, EDAX, Oxford, JEOL, Hitachi, Tescan, Zeiss, Point Electronic, MRC + mdoc …);
2. if it wrote no data (formats it does not know: TIA, .bcf, .mib, blockfile, .hspy, DENS, TVIPS, generic TIFF /
   PNG …) every rosettasciio signal of the file becomes an NXem event: `image_2d`, `image_3d` (focal / tilt / time
   series), `image_4d` (4D-STEM), `spectrum_0d` … `spectrum_3d` (spectra, line scans, spectrum images), other
   dimensionalities as `NXdata`, with axes, units and the checksum of the source file. Nion Swift exports
   (`.npy` + `.json`, or a `.zip` with both; `emingest/nion.py`) take this path too: high tension, acquisition
   time, semi-convergence angle, field of view and scan rotation from the JSON, lossless uint16 / uint32 for
   counts, and data above 256 MB streamed into the file row by row;
   TIFFs whose calibration EMingest works out itself (OME-TIFF, colour, re-saved by an image editor, ImageJ) take
   this path even though pynxtools-em accepts the suffix. The route and its reason are printed
   (`tem reader: route=native|fallback ... reason=...`), recorded in `process/input/context`, the conversion
   record (`reader`, `fallback_reason`) and the result table. NB: pynxtools' `Template` has `len() == 0` even when
   filled -- never test it with `not template` (that dropped every native read up to 0.5.11);
3. Velox EMD: event metadata in SI, operating mode in words, active detector (`detectorID[detector1]`:
   `local_name`, `type`, `count_time`, `operation_mode`), binning / illumination / spot size
   (`COLLECTION[acquisition_settings]`), data type of the file, NXdata axis indices (`emingest/provenance.py`);
   the vendor metadata of every file as JSON in `/ENTRY/noteID[noteN]` with the source checksum;
4. static instrument fields (`/ENTRY/measurement/instrument`: name, location, type, fabrication, electron source,
   nominal high tension, operation mode) from the form only where the file gives none -- differences go into a
   note; sample identifiers, physical form and description; users with `ORCID` and `facility_user_id` (NOMAD
   account); `eventID/identifier_sample` for the events acquired within the session;
5. `@default` from the root down to the NXdata of the first data set (first event; images before spectra), so
   NOMAD and H5Web open the image, diffraction pattern, spectrum, spectrum image or 4D-STEM data first.

With complete metadata in tab 2 the files validate against NXem without warnings.
