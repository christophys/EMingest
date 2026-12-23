# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""The assistant of the "Chatbot" tab: a guided dialog that fills in the metadata of a data set, creates the NOMAD
project and uploads the data -- for users who use EMingest for the first time.

* :class:`LLM` -- an OpenAI-compatible chat-completions endpoint (default: the HU LLM,
  ``https://llm3-compute.cms.hu-berlin.de/v1/chat/completions``, model ``llm3``; URL, key and model can be changed
  in the tab or with ``EMINGEST_LLM_URL`` / ``EMINGEST_LLM_KEY`` / ``EMINGEST_LLM_MODEL``).  It turns free answers
  into field values (JSON) and answers questions; without it the dialog still works (answers are taken as typed).
* :class:`KnowledgeBase` -- what the assistant knows besides the files: microscopes, typical specimens, wording of
  questions, explanations, notes (Markdown, retrieved by keyword match for each question: a small RAG).  Built-in
  defaults (``emingest/assistant_kb``) + a folder on the server (``EMINGEST_ASSISTANT_KB_DIR``) + a NOMAD project
  (``EMINGEST_ASSISTANT_KB_UPLOAD``) -- the last two can be extended at any time without reinstalling anything.
* :class:`Assistant` -- the dialog: one step per group of fields (NOMAD base sections: the project, the session =
  Measurement, the specimen = CompositeSystem, the microscope = Instrument, the people), each with a suggestion
  from the context -- time stamps and metadata of the files, the user's NOMAD account, earlier data sets
  (templates, instrument entries in NOMAD), the knowledge base -- that the user confirms with one click.
"""
from __future__ import annotations

import datetime as dt
import glob
import html
import json
import math
import os
import re
import urllib.error
import urllib.request

import yaml

from . import metadata as md
from . import rules
from . import richtext

DEFAULT_LLM_URL = "https://llm3-compute.cms.hu-berlin.de/v1/chat/completions"
DEFAULT_LLM_KEY = "required-but-not-used"
DEFAULT_LLM_MODEL = "llm3"
KB_FOLDER = "emingest_assistant"            # folder of the knowledge base in a NOMAD project
YES, NO, SKIP, EDIT = "__yes__", "__no__", "__skip__", "__edit__"
PHYSICAL_FORMS = ["lamella", "thin_film", "foil", "bulk", "powder", "nanoparticles", "flake", "other"]


# ================================================================================================ LLM
def looks_like_secret(text):
    """A token or password rather than an answer: a JWT, or one long word of letters, digits and symbols."""
    t = str(text).strip()
    if re.fullmatch(r"eyJ[\w-]+\.[\w-]+\.[\w-]*", t):
        return True
    return " " not in t and len(t) >= 32 and bool(re.search(r"\d", t)) and bool(re.search(r"[A-Za-z]", t)) \
        and not re.match(r"^(https?://|www\.)", t) and not re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", t)


class LLMError(Exception):
    pass


class LLM:
    """OpenAI-compatible chat completions (``POST <url>`` with model, messages, temperature, max_tokens)."""

    def __init__(self, url=None, key=None, model=None, temperature=0.1, max_tokens=400, timeout=60):
        self.url = url or os.environ.get("EMINGEST_LLM_URL") or DEFAULT_LLM_URL
        self.key = key if key is not None else os.environ.get("EMINGEST_LLM_KEY", DEFAULT_LLM_KEY)
        self.model = model or os.environ.get("EMINGEST_LLM_MODEL") or DEFAULT_LLM_MODEL
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens)
        self.timeout = timeout

    def _auth(self):
        k = str(self.key or "").strip()
        if not k or k == DEFAULT_LLM_KEY or k.lower().startswith("bearer "):
            return k or DEFAULT_LLM_KEY
        return "Bearer " + k

    def chat(self, system, user, max_tokens=None, history=()):
        msgs = [{"role": "system", "content": system}] + list(history) + [{"role": "user", "content": user}]
        body = {"model": self.model, "messages": msgs, "temperature": self.temperature,
                "max_tokens": int(max_tokens or self.max_tokens)}
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": self._auth()})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            raise LLMError(f"the language model refused the request ({e.code})") from None
        except Exception as e:  # noqa: BLE001
            raise LLMError(f"the language model is not reachable ({e})") from None
        try:
            return str(d["choices"][0]["message"]["content"]).strip()
        except (KeyError, IndexError, TypeError):
            raise LLMError("unexpected answer of the language model") from None

    def extract(self, instruction, text, keys, context=""):
        """Field values from a free answer: a JSON object with ``keys`` (null if unknown)."""
        system = ("You help a user describe electron-microscopy data for the research data repository NOMAD. "
                  "Extract values from the user's answer. Reply with ONE JSON object and nothing else, with exactly "
                  f"these keys: {', '.join(keys)}. Use null for anything the answer does not say; never invent "
                  f"values. {instruction}" + (f"\n\nBackground:\n{context}" if context else ""))
        out = self.chat(system, text)
        return parse_json(out, keys)


def parse_json(text, keys):
    """The first JSON object in ``text`` restricted to ``keys`` ({} if none)."""
    m = re.search(r"\{.*\}", str(text or ""), re.DOTALL)
    if not m:
        return {}
    raw = m.group(0)
    for cand in (raw, re.sub(r",\s*([}\]])", r"\1", raw)):
        try:
            d = json.loads(cand)
            break
        except ValueError:
            d = None
    if not isinstance(d, dict):
        return {}
    return {k: d[k] for k in keys if k in d and d[k] not in (None, "", [], "null")}


# ================================================================================================ knowledge base
def _builtin_dir():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "assistant_kb")


def server_kb_dir():
    env = os.environ.get("EMINGEST_ASSISTANT_KB_DIR")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    from .meta_templates import template_dir
    return os.path.join(os.path.dirname(template_dir()), "assistant")


class KnowledgeBase:
    """Merged knowledge of all sources (see module docstring)."""

    def __init__(self):
        self.data = {"instruments": [], "sample_types": [], "questions": {}, "glossary": {}, "naming": {}}
        self.chunks = []            # (source, heading, text)
        self.sources = []

    # --------------------------------------------------------------- loading
    def add_yaml(self, text, source):
        d = yaml.safe_load(text) or {}
        if not isinstance(d, dict):
            return
        for k in ("instruments", "sample_types"):
            new = [x for x in d.get(k) or [] if isinstance(x, dict) and x.get("name")]
            names = {x["name"] for x in new}
            self.data[k] = [x for x in self.data[k] if x.get("name") not in names] + new
        for k in ("questions", "glossary"):
            if isinstance(d.get(k), dict):
                self.data[k].update({str(a): str(b) for a, b in d[k].items() if b})
        for k, v in (d.get("naming") or {}).items():       # codes of the file naming convention
            if isinstance(v, dict):
                self.data["naming"].setdefault(k, {}).update({str(a): str(b) for a, b in v.items()})
        for term, expl in (d.get("glossary") or {}).items():
            self.chunks.append((source, str(term), f"{term}: {expl}"))
        self.sources.append(source)

    def add_markdown(self, text, source):
        head, buf = "", []
        for line in str(text).splitlines() + ["# "]:
            if re.match(r"^#{1,4} ", line):
                if "".join(buf).strip():
                    self.chunks.append((source, head, (head + "\n" if head else "") + "\n".join(buf).strip()))
                head, buf = line.lstrip("#").strip(), []
            else:
                buf.append(line)
        self.sources.append(source)

    def add_folder(self, folder, label=None):
        if not folder or not os.path.isdir(folder):
            return 0
        n = 0
        for p in sorted(glob.glob(os.path.join(folder, "**", "*"), recursive=True)):
            try:
                if p.lower().endswith((".yaml", ".yml")):
                    with open(p, encoding="utf-8") as f:
                        self.add_yaml(f.read(), f"{label or folder}/{os.path.relpath(p, folder)}")
                    n += 1
                elif p.lower().endswith((".md", ".txt")):
                    with open(p, encoding="utf-8") as f:
                        self.add_markdown(f.read(), f"{label or folder}/{os.path.relpath(p, folder)}")
                    n += 1
            except (OSError, yaml.YAMLError):
                continue
        return n

    def add_nomad(self, client, upload_id, folder=KB_FOLDER):
        """The *.yaml / *.md files of ``folder`` (or the whole project if it has no such folder) of a NOMAD project.
        Returns the number of files read."""
        if not client or not upload_id:
            return 0

        def listing(path):
            q = {"page_size": 200, "include_entry_info": "false"}
            r = client._req("GET", f"/uploads/{upload_id}/rawdir/{client._qp(path)}" if path else
                            f"/uploads/{upload_id}/rawdir/", q)
            return ((r.get("directory_metadata") or {}).get("content") or [])

        n = 0
        stack = [folder]
        try:
            listing(folder)
        except Exception:  # noqa: BLE001
            stack = [""]
        seen = 0
        while stack and seen < 200:
            path = stack.pop()
            try:
                items = listing(path)
            except Exception:  # noqa: BLE001
                continue
            for it in items:
                p = f"{path}/{it['name']}".strip("/")
                seen += 1
                if not it.get("is_file"):
                    stack.append(p)
                elif p.lower().endswith((".yaml", ".yml", ".md", ".txt")) and not p.lower().endswith(
                        ".archive.yaml") and (it.get("size") or 0) < 2_000_000:
                    try:
                        raw = client._req("GET", f"/uploads/{upload_id}/raw/{client._qp(p)}", raw=True)
                    except Exception:  # noqa: BLE001
                        continue
                    txt = raw.decode("utf-8", "replace")
                    (self.add_yaml if p.lower().endswith((".yaml", ".yml")) else self.add_markdown)(
                        txt, f"NOMAD {upload_id}/{p}")
                    n += 1
        return n

    @classmethod
    def load(cls, client=None, upload_id=None, folder=None, log=None):
        kb = cls()
        kb.add_folder(_builtin_dir(), "built-in")
        try:
            kb.add_folder(folder or server_kb_dir(), "server")
        except Exception as e:  # noqa: BLE001
            if log:
                log(f"knowledge base on the server: {e}")
        uid = upload_id or os.environ.get("EMINGEST_ASSISTANT_KB_UPLOAD", "")
        if uid and client:
            try:
                kb.add_nomad(client, uid)
            except Exception as e:  # noqa: BLE001
                if log:
                    log(f"knowledge base in NOMAD ({uid}): {e}")
        return kb

    # --------------------------------------------------------------- use
    def search(self, query, k=3, max_chars=1800):
        """The chunks that share most words with the query (a small keyword RAG)."""
        words = {w for w in re.findall(r"[a-zäöüß0-9]{3,}", str(query).lower())}
        if not words or not self.chunks:
            return ""
        scored = []
        n_docs = len(self.chunks)
        df = {}
        for _s, _h, t in self.chunks:
            for w in set(re.findall(r"[a-zäöüß0-9]{3,}", t.lower())):
                df[w] = df.get(w, 0) + 1
        for i, (_s, h, t) in enumerate(self.chunks):
            tw = re.findall(r"[a-zäöüß0-9]{3,}", t.lower())
            score = sum(math.log(1 + n_docs / df.get(w, 1)) for w in set(tw) & words)
            score += sum(1.0 for w in words if w in h.lower())
            if score > 0:
                scored.append((score, i))
        out, size = [], 0
        for _sc, i in sorted(scored, reverse=True)[:k]:
            t = self.chunks[i][2]
            if size + len(t) > max_chars:
                t = t[: max(0, max_chars - size)]
            out.append(t)
            size += len(t)
            if size >= max_chars:
                break
        return "\n\n".join(out)

    def question(self, step, default):
        return self.data["questions"].get(step) or default

    def sample_type_for(self, text):
        t = str(text or "").lower()
        best, score = None, 0
        for st in self.data["sample_types"]:
            s = sum(1 for kw in st.get("keywords") or [] if re.search(r"\b" + re.escape(str(kw).lower()), t))
            if s > score:
                best, score = st, s
        return best


# ================================================================================================ dialog
def _esc(s):
    return html.escape(str(s))


def _fmt_time(iso):
    t = md.to_iso(iso)
    if not t:
        return str(iso)
    try:
        d = dt.datetime.fromisoformat(t)
        return d.strftime("%d %b %Y, %H:%M")
    except ValueError:
        return t


def instrument_label(ins):
    return ins.get("name") or " ".join(x for x in (ins.get("vendor"), ins.get("model")) if x) or "microscope"


class Context:
    """What the assistant may use and do -- implemented by the dashboard (:class:`emingest.app.App`)."""

    def get_meta(self):                         # pragma: no cover - interface
        raise NotImplementedError

    def set_meta(self, meta):                   # pragma: no cover
        raise NotImplementedError

    def files(self):                            # [inspect_file infos] of tab 1
        return []

    def projects(self):                         # [(upload_id, name)]
        return []

    def me(self):                               # NOMAD user: {name, user_id, ...}
        return {}

    def known_instruments(self):                # instruments of earlier data sets (templates, NOMAD entries)
        return []

    def select_project(self, upload_id, new_name=""):
        pass

    def apply_file_hints(self):                 # metadata of the files into the empty fields
        pass

    def naming_codes(self):                     # codes of the file naming convention (emingest.naming)
        return {}

    def set_naming(self, key=None, value=None, enabled=None):
        pass

    def naming_preview(self):                   # ([rows of naming.plan], folder) -- [] if the convention is off
        return [], ""

    def upload(self):                           # start the upload (tab 4); returns a status text
        return ""

    # transfer of data sets to another NOMAD (Oasis): tab 4 with another NOMAD and no conversion
    def is_transfer(self):                      # tab 1 holds only NXem files (and their ELN / README files)
        return False

    def set_transfer(self, on=True):            # tab 4: another NOMAD, no conversion (or back)
        pass

    def target_instances(self):                 # [(label, value)] of the NOMAD installations to choose from
        return []

    def set_target(self, value, url=""):        # choose the NOMAD of the results (value from target_instances)
        pass

    def target_status(self):                    # (signed in?, text) of the NOMAD of the results
        return False, ""

    def target_projects(self):                  # [(upload_id, name)] there
        return []

    def select_target_project(self, upload_id, new_name=""):
        pass

    def conflicts(self):                        # labels of fields on which the files to transfer disagree
        return []

    def project_summary(self, upload_id):       # (number of files, bytes) of a project of tab 1's NOMAD
        return None

    def project_name(self, upload_id):
        return upload_id

    def source_label(self):                     # the NOMAD of tab 1
        return ""

    def transfer_project(self):                 # start the transfer of the whole project of tab 1; status text
        return ""


HELP = {
    "token": (
        "🔑 API token",
        "An <b>API token</b> lets EMingest act in a NOMAD in your name, for example to store data in another Oasis "
        "or to read a project when the dashboard runs elsewhere. To make one:<ol style='margin:4px 0'>"
        "<li>log in to that NOMAD and open the profile menu (top right);</li>"
        "<li>choose <b>Settings</b>, then <b>Tokens</b>;</li>"
        "<li>make a new token with the scopes <code>uploads:read</code> and <code>uploads:write</code>, plus "
        "<code>users:read</code> and <code>users:invite</code> to find co-authors and add them;</li>"
        "<li>press <b>Create</b>, copy the token and paste it into the token field: tab 1 for the NOMAD of your "
        "data, tab 4 for the NOMAD of the results.</li></ol>"
        "Tokens are valid for 30 days by default and can be extended. Treat a token like a password: "
        "<b>never paste it into this chat</b>, do not send it to anybody, and delete it in NOMAD if it may have "
        "leaked. Inside NOMAD's own dashboard you need no token for that NOMAD."),
    "login": (
        "👤 Logging in",
        "NOMAD Oases usually use the central NOMAD accounts (nomad-lab.eu): the same user name and password work on "
        "every Oasis. Opened from NOMAD, the dashboard uses your NOMAD login. If it says you are not signed in, "
        "open it from the NOMAD page at the same address you logged in with (localhost and 127.0.0.1 count as "
        "different), or paste an API token in tab 1."),
    "projects": (
        "📁 Projects and sharing",
        "A <b>project</b> (an <i>upload</i> in NOMAD) is a folder of files and entries that you share and publish "
        "together. Until it is published, only its members see it. EMingest makes the authors who have a NOMAD "
        "account co-authors of the project, so that they can add and edit metadata; more people can be added in "
        "NOMAD under the project's members. Publishing makes it public and fixed: published files cannot be "
        "changed any more."),
    "transfer": (
        "⇄ Transfer to another Oasis",
        "EMingest can move data sets from one NOMAD Oasis to another without converting them again: load the NXem "
        "files (with their eln_data.yaml, if there is one) in tab 1. Their metadata fill tabs 2 and 4, and tab 4 "
        "switches to <b>another NOMAD</b> and <b>no conversion</b>. Connect to the other Oasis in tab 4 (address and "
        "an API token of that Oasis), choose a project, check or update the metadata, and upload: the NXem files "
        "are copied with a new ELN entry and README."),
}


class Assistant:
    """The dialog.  :meth:`start`, :meth:`say` (free text) and :meth:`choose` (a quick reply) return the new
    messages: dicts ``{"role": "bot" | "user", "html": ..., "choices": [(label, value)]}``."""

    STEPS = ("project", "files", "experiment", "times", "instrument", "sample_name", "sample_id", "composition",
             "physical_form", "preparation", "description", "users", "naming", "summary")

    def __init__(self, ctx, llm=None, kb=None, log=None):
        self.ctx = ctx
        self.llm = llm
        self.kb = kb or KnowledgeBase()
        self.log = log or (lambda m: None)
        self.step = None
        self.history = []
        self.pending = {}           # suggestion of the current step
        self.llm_ok = None          # None: not tried yet

    # --------------------------------------------------------------- helpers
    def _bot(self, text, choices=()):
        m = {"role": "bot", "html": text, "choices": list(choices)}
        self.history.append(m)
        return m

    def _user(self, text):
        m = {"role": "user", "html": _esc(text), "choices": []}
        self.history.append(m)
        return m

    def _meta(self):
        return self.ctx.get_meta()

    def _update(self, sec, values, overwrite=True):
        m = self._meta()
        if sec == "users":
            m["users"] = values
        else:
            for k, v in values.items():
                if v in (None, ""):
                    continue
                if overwrite or not md._filled(m[sec].get(k)):
                    m[sec][k] = v
        self.ctx.set_meta(m)

    def _llm_extract(self, instruction, text, keys, context=""):
        if not self.llm or self.llm_ok is False:
            return None
        try:
            d = self.llm.extract(instruction, text, keys, context=context)
            self.llm_ok = True
            return d
        except LLMError as e:
            self.llm_ok = False
            self.log(f"assistant: {e} -- continuing without it")
            return None

    def _is_question(self, text):
        t = text.strip().lower()
        return t.endswith("?") and len(t) > 3 or bool(re.match(
            r"^(what|why|how|which|where|who|when|do i|should|can i|is it|was|wie|warum|welche|wo|soll)\b", t))

    PRECISE = {"start_time", "end_time", "preparation_date", "thickness_nm", "voltage_kV", "orcid", "email",
               "chemical_formula", "components", "atom_types"}

    def _read(self, kind, text, instruction, keys, wanted, context=""):
        """Fields of a free answer: the rules of :mod:`emingest.rules` first; the language model only for long answers
        or what the rules left open (its values fill the gaps; dates, numbers, ORCID and formulas from the rules
        win).  Returns {} if nothing could be read."""
        r = {k: v for k, v in (getattr(rules, kind)(text) or {}).items() if v not in (None, "", [])}
        if rules.is_simple(text, r, wanted) or not self.llm or self.llm_ok is False:
            self.used_llm = False
            return r
        d = self._llm_extract(instruction, text, keys, context=context) or {}
        self.used_llm = bool(d)
        for k, v in r.items():
            if k in self.PRECISE or d.get(k) in (None, "", []):
                d[k] = v
        return d

    def help_topic(self, text):
        """The help text that answers a question about tokens, logging in, projects or transfers (no model needed)."""
        t = str(text).lower()
        for key, pat in (("token", r"\btoken|api[- ]key|schlüssel"), ("transfer", r"transfer|übertrag|move .* oasis|copy .* oasis"),
                         ("login", r"log ?in|sign(ed)? in|anmeld|password|passwort|account"),
                         ("projects", r"\bproject|\bupload\b|share|sharing|publish|co-?author|member|teilen")):
            if re.search(pat, t):
                return key
        return None

    def answer(self, question):
        topic = self.help_topic(question)
        if topic:
            return HELP[topic][1]
        ctx = self.kb.search(question + " " + (self.step or ""))
        if self.llm and self.llm_ok is not False:
            try:
                a = self.llm.chat("You are the assistant of EMingest, a tool that uploads electron-microscopy data "
                                  "with their metadata to the research data repository NOMAD. Answer the user's "
                                  "question briefly (at most 4 sentences), in the user's language, using the notes "
                                  "below where they apply. If you do not know, say so.\n\nNotes:\n" + ctx,
                                  question, max_tokens=max(self.llm.max_tokens, 300))
                self.llm_ok = True
                return _esc(a).replace("\n", "<br>")
            except LLMError as e:
                self.llm_ok = False
                self.log(f"assistant: {e}")
        if ctx:
            return "From the EMingest notes:<br><i>" + _esc(ctx[:700]).replace("\n", "<br>") + "</i>"
        return "I cannot answer that here, sorry. The fields are explained in tab 2 (hover over a field)."

    # --------------------------------------------------------------- entry points
    def start(self):
        self.history = []
        self._missing_asked = False
        self._return_to = None
        hello = self._bot("Hello! I will help you put your microscope data into NOMAD, with the information that "
                          "makes them findable and understandable later. Most answers are one click; you can type "
                          "a question at any time.")
        return [hello] + self._goto("task")

    def say(self, text):
        text = str(text or "").strip()
        if not text:
            return []
        if looks_like_secret(text):              # never kept in the chat or sent to the language model
            return [self._user("•••• (hidden)"),
                    self._bot("That looks like a token or password, so I have not kept it. Please paste tokens only "
                              "into the token fields of tab 1 or tab 4, never into the chat. If it was a real token, "
                              "delete it in NOMAD (Settings → Tokens) and make a new one.")] + \
                (self._ask(self.step, repeat=True) if self.step else [])
        out = [self._user(text)]
        if self.step is None:
            return out + self.start()
        if self._is_question(text) and self.step not in ("project_name",):
            out.append(self._bot(self.answer(text)))
            out += self._ask(self.step, repeat=True)
            return out
        return out + self._handle(self.step, text, typed=True)

    def choose(self, value, label=None):
        out = [self._user(label or str(value))]
        return out + self._handle(self.step, value, typed=False)

    # --------------------------------------------------------------- steps
    def _next(self, step):
        i = self.STEPS.index(step) if step in self.STEPS else -1
        return self.STEPS[i + 1] if i + 1 < len(self.STEPS) else "summary"

    def _goto(self, step):
        back = getattr(self, "_return_to", None)
        if back and step != back:                   # a change from the summary: back to the summary
            self._return_to = None
            step = "summary"
        self.step = step
        return self._ask(step)

    def _confirm(self, step, text, value, extra=()):
        self.pending = {"value": value}
        return [self._bot(text, [("✔ Yes", YES), ("✎ Change", EDIT)] + list(extra))]

    def _ask(self, step, repeat=False):
        m = self._meta()
        q = lambda default: self.kb.question(step, default)
        if step == "task":
            ch = [("⬆ New microscope data into NOMAD", "__ingest__"),
                  ("⇄ Transfer data sets to another Oasis", "__transfer__"),
                  ("❓ Help: token, login, projects", "__help__")]
            if self.ctx.is_transfer():
                ch = [ch[1], ch[0], ch[2]]
                return [self._bot(q("Tab 1 holds NXem files, so this looks like a <b>transfer</b> of data sets to "
                                    "another NOMAD Oasis. What would you like to do?"), ch)]
            return [self._bot(q("What would you like to do?"), ch)]
        if step == "help":
            return [self._bot("What can I help you with?", [(lbl, k) for k, (lbl, _t) in HELP.items()] +
                              [("↩ Back", "__back__")])]
        if step == "t_what":
            ch = [("📄 NXem files of a data set", "__files__"), ("📦 A whole project", "__project__")]
            return [self._bot("What do you want to transfer? <b>NXem files</b> are copied with a new ELN entry and "
                              "README (you can update the metadata on the way); a <b>whole project</b> is copied "
                              "with all its files and folders exactly as it is.", ch)]
        if step == "t_src":
            ch = [(f"📁 {n or uid}", uid) for uid, n in self.ctx.projects()[:8]]
            src = self.ctx.source_label()
            return [self._bot(f"Which project{' of ' + _esc(src) if src else ''} do you want to transfer?"
                              + ("" if ch else " (connect to that NOMAD in tab 1 first)"), ch)]
        if step == "t_dest":
            name = self.ctx.project_name(getattr(self, "src_project", "")) or "the project"
            ch = [(f"➕ New project “{name}”", "__new__")] + \
                 [(f"📁 {n or uid}", uid) for uid, n in self.ctx.target_projects()[:7]]
            return [self._bot("Into which project of that Oasis? Usually a new one with the same name.", ch)]
        if step == "t_psummary":
            uid = getattr(self, "src_project", "")
            info = self.ctx.project_summary(uid)
            size = (f"{info[0]} file(s), {info[1] / 1e6:.1f} MB" if info else "all its files")
            ok, dest = self.ctx.target_status()
            return [self._bot(f"Ready: project <b>{_esc(self.ctx.project_name(uid))}</b> ({size}) from "
                              f"{_esc(self.ctx.source_label())} to {_esc(dest)}. Files and folders are copied as "
                              "they are, ELN entries and README files included; nothing is converted and no metadata "
                              "are changed.", [("⇄ Transfer the project", "__go__"), ("✎ Change", "__change__")])]
        if step == "t_files":
            if self.ctx.is_transfer():
                n = sum(1 for f in self.ctx.files() if f.get("format") == "NeXus")
                cf = self.ctx.conflicts()
                note = (f" They disagree on <b>{_esc(', '.join(cf))}</b>: I have left these fields empty, so that "
                        f"every file keeps its own value." if cf else "")
                return self._confirm(step, f"I see {n} NXem file(s) in tab 1. I have put their metadata into tab 2 "
                                           f"and the authors into tab 4.{note} Transfer these?", True)
            return [self._bot("Load the NXem files of the data sets in tab 1: choose them in the NOMAD project they "
                              "are in (with their eln_data.yaml, if there is one), or drop them from your computer. "
                              "Tell me when they are there.", [("✔ The files are added", YES)])]
        if step == "t_oasis":
            ch = [(f"🌐 {lbl}", v) for lbl, v in self.ctx.target_instances()]
            return [self._bot("To which NOMAD Oasis? Choose it, or type its address (e.g. "
                              "https://nomad.example.org).", ch)]
        if step == "t_token":
            ok, txt = self.ctx.target_status()
            if ok:
                return self._confirm(step, f"Connected to {_esc(txt)}. Continue?", True)
            return [self._bot("Now paste an <b>API token of that Oasis</b> into the token field of tab 4 (not into "
                              "this chat) and press connect. Tell me when it is connected.",
                              [("✔ Connected", YES), (HELP["token"][0] + ": how do I get one?", "__token_help__")])]
        if step == "t_project":
            ch = [(f"📁 {n or uid}", uid) for uid, n in self.ctx.target_projects()[:8]]
            return [self._bot("Into which project of that Oasis?", [("➕ New project", "__new__")] + ch)]
        if step == "project":
            ch = [(f"📁 {n or uid}", uid) for uid, n in self.ctx.projects()[:8]]
            return [self._bot(q("Where should the data go? Choose one of your NOMAD projects or start a new one."),
                              [("➕ New project", "__new__")] + ch)]
        if step == "project_name":
            sug = m["project"].get("name") or m["entry"].get("experiment_alias") or m["sample"].get("name") or ""
            self.pending = {"value": sug}
            return [self._bot(q("How should the new project be called?") +
                              (f" Suggestion: <b>{_esc(sug)}</b>" if sug else ""),
                              [("✔ Use the suggestion", YES)] if sug else [])]
        if step == "files":
            fl = self.ctx.files()
            if not fl:
                return [self._bot(q("Now add your data files: drop them into tab 1 (Files), or choose files in "
                                    "your NOMAD project there. Tell me when they are there."),
                                  [("✔ The files are added", YES)])]
            kinds = {}
            for f in fl:
                kinds[f.get("kind_user") or f.get("kind") or "other"] = kinds.get(
                    f.get("kind_user") or f.get("kind") or "other", 0) + 1
            summary = ", ".join(f"{n} {k}" for k, n in sorted(kinds.items()))
            return [self._bot(f"I see {len(fl)} file(s): {_esc(summary)}. I have read their metadata (time stamps, "
                              f"microscope, high tension) where they have them.",
                              [("✔ Continue", YES), ("➕ I will add more files", "__more__")])]
        if step == "experiment":
            sug = m["entry"].get("experiment_alias") or ""
            if not sug:
                from .eln import method_of
                meth = method_of([f.get("kind") for f in self.ctx.files()])
                sn = m["sample"].get("name") or ""
                t0 = md.to_iso(m["entry"].get("start_time"))
                day = dt.datetime.fromisoformat(t0).strftime("%d %b %Y") if t0 else ""
                sug = ", ".join(x for x in ((f"{sn}: {meth}" if sn else meth), day) if x)
            if sug and not repeat:
                return self._confirm(step, q(f"A short title for this session? I suggest <b>{_esc(sug)}</b>."), sug)
            return [self._bot(q("Please give the session a short title, e.g. 'STO/BTO interface, HRSTEM'."))]
        if step == "times":
            t0, t1 = m["entry"].get("start_time"), m["entry"].get("end_time")
            if t0:
                span = f"{_fmt_time(t0)}" + (f" to {_fmt_time(t1)}" if t1 else "")
                return self._confirm(step, f"According to the files, the data were recorded {span}. Is that the "
                                           f"session?", (t0, t1))
            return [self._bot("When were the data recorded? (e.g. 2026-11-20 10:00 to 16:30)", [("– skip", SKIP)])]
        if step == "instrument":
            opts = self._instrument_options()
            self.pending = {"options": {str(i): o for i, o in enumerate(opts)}}
            ch = [(f"🔬 {instrument_label(o)}", str(i)) for i, o in enumerate(opts[:6])]
            hint = ""
            if m["instrument"].get("vendor") or m["instrument"].get("model"):
                hint = (f" The files say: <b>{_esc(' '.join(x for x in (m['instrument'].get('vendor'), m['instrument'].get('model')) if x))}</b>"
                        + (f", {m['instrument']['voltage_kV']} kV" if m["instrument"].get("voltage_kV") else "") + ".")
            return [self._bot(q("Which microscope did you use?") + hint +
                              (" Choose it, or describe it (vendor, model, where it is)." if ch else
                               " Please describe it: vendor, model, where it is."),
                              ch + ([("✔ As in the files", "__files__")] if hint else []))]
        if step == "sample_name":
            sug = m["sample"].get("name") or ""
            if sug and not repeat:
                return self._confirm(step, q(f"Is the specimen called <b>{_esc(sug)}</b>?"), sug)
            return [self._bot(q("How do you call the specimen (as in your lab book)?"))]
        if step == "sample_id":
            sug = m["sample"].get("identifier_sample") or ""
            if sug and not repeat:
                return self._confirm(step, f"Its ID is <b>{_esc(sug)}</b>, right?", sug)
            return [self._bot(q("Does the specimen have an ID (e.g. from eLabFTW or your lab book)? With it, all "
                                "data sets of this specimen are linked in NOMAD."), [("– it has none", SKIP)])]
        if step == "composition":
            s = m["sample"]
            known = s.get("chemical_formula") or s.get("atom_types")
            if known and not repeat:
                return self._confirm(step, f"The specimen consists of <b>{_esc(known)}</b>, correct?", known)
            return [self._bot(q("What is the specimen made of? A formula (e.g. SrTiO3), layers (e.g. 'BaTiO3 film "
                                "on SrTiO3'), or a description (e.g. 'resin-embedded lung tissue')."))]
        if step == "physical_form":
            sug = m["sample"].get("physical_form") or ""
            self.pending = {"value": sug}
            ch = [(f, f) for f in PHYSICAL_FORMS if f != sug]
            return [self._bot(q("What is its physical form?") + (f" (I would say: <b>{_esc(sug)}</b>)" if sug else ""),
                              ([("✔ " + sug, YES)] if sug else []) + ch)]
        if step == "preparation":
            if (m["sample"].get("history") and richtext.to_text(m["sample"]["history"]).strip()) and not repeat:
                return self._confirm(step, "The preparation of the specimen is already described (tab 2). Keep "
                                           "it?", None)
            return [self._bot(q("How was the specimen prepared, and when? (e.g. 'FIB lift-out on 18 Nov, 2 kV "
                                "cleaning' or 'ultramicrotome sections, 70 nm, OsO4 and uranyl acetate')"),
                              [("– skip", SKIP)])]
        if step == "description":
            d = richtext.to_text(m["entry"].get("experiment_description") or "").strip()
            if d and not repeat:
                return self._confirm(step, f"The aim of the session is described as: <i>{_esc(d[:300])}</i>. Keep "
                                           f"it?", None)
            return [self._bot(q("In one or two sentences: what did you want to find out in this session?"),
                              [("– skip", SKIP)])]
        if step == "users":
            me = self.ctx.me() or {}
            names = [u.get("name") for u in m.get("users") or [] if u.get("name")]
            if names and not repeat:
                return self._confirm(step, f"People involved: <b>{_esc(', '.join(names))}</b>. Complete?", None,
                                     [("➕ add someone", "__add__")])
            if me.get("name"):
                self.pending = {"value": me}
                return [self._bot(f"Who operated the microscope? Was it you, <b>{_esc(me['name'])}</b>?",
                                  [("✔ It was me", YES), ("Someone else", EDIT)])]
            return [self._bot(q("Who operated the microscope? (name, and ORCID if you know it)"))]
        if step == "naming":
            codes = self.ctx.naming_codes()
            if not codes:
                return self._goto("summary")
            projects = (self.kb.data.get("naming") or {}).get("projects") or {}
            if codes.get("proj") in ("", "PRJ") and not self.pending.get("proj_asked"):
                self.pending = {"proj_asked": True, "ask": "proj"}
                ch = [(f"{c} – {n}"[:40], c) for c, n in list(projects.items())[:8]]
                return [self._bot("Your files will get names after the file naming convention "
                                  "<code>PROJ_NAMEABR_EXP_SAMPLE_MEAS_YYYYMMDD_###</code>, so that everybody can "
                                  "read and sort them. What is the code of your project (e.g. A01 in the CRC 1772, "
                                  "or a short code of your group)?", ch + [("– no project code", SKIP)])]
            rows, folder = self.ctx.naming_preview()
            ex = "".join(f"<br><code>{_esc(r['original'])}</code> → <code>{_esc(r['name'])}</code>"
                         for r in [r for r in rows if r["primary"]][:3])
            self.pending = {"proj_asked": True}
            return [self._bot(f"Your data will go into the folder <code>{_esc(folder)}</code>, and the files will be "
                              f"named like this:{ex}<br>(the NeXus files get the same names; a README.md describes "
                              f"the codes and lists the original names). OK?",
                              [("✔ Yes", YES), (f"✎ Project {codes.get('proj')}", "__proj__"),
                               (f"✎ Initials {codes.get('nameabr')}", "__nameabr__"),
                               (f"✎ Sample {codes.get('sample')}", "__sample__"),
                               ("Keep the original names", "__off__")])]
        if step == "summary":
            req = self._missing()
            if req and not repeat and not getattr(self, "_missing_asked", False):
                self._missing_asked = True
                self.pending = {"fields": req}
                self.step = "fill"
                return [self._bot(f"Almost done. NOMAD still needs {len(req)} piece(s) of information.")] + \
                    self._ask("fill")
            return [self._summary()]
        if step == "fill":
            fields = self.pending.get("fields") or []
            if not fields:
                self.step = "summary"
                return [self._summary()]
            sec, key, label, typ, hlp = fields[0]
            ch = [(o, o) for o in typ[7:].split("|") if o][:10] if typ.startswith("choice:") else []
            ex = {"datetime": " (e.g. 2026-11-18 or 2026-11-18 14:00)", "float": " (a number)"}.get(typ, "")
            return [self._bot(f"<b>{_esc(label)}</b>{ex}?" + (f" <small>{_esc(hlp)}</small>" if hlp else ""),
                              ch + [("– skip", SKIP)])]
        return []

    def _missing(self):
        """Required fields that are still empty: [(section, key, label, type, help)]."""
        m = self._meta()
        req, _rec = md.check(m)
        out = []
        for sec, key, label, level, typ, hlp in md.FIELDS:
            if level != md.REQUIRED or typ == "bool" or key == "atom_types":
                continue
            if key == "chemical_formula":
                if "chemical formula or elements" in req:
                    out.append((sec, "atom_types", "Elements of the specimen", "str",
                                "comma-separated, e.g. Sr, Ti, O -- or a formula"))
                continue
            if label in req:
                out.append((sec, key, label, typ, hlp))
        return out

    def _summary(self):
        m = self._meta()
        req, rec = md.check(m)
        if getattr(self, "transfer", False):                # conflicting fields stay as they are in the files
            cf = self.ctx.conflicts()
            req, rec = [r for r in req if r not in cf], [r for r in rec if r not in cf]
        rows = [("Session", m["entry"].get("experiment_alias")),
                ("Recorded", " – ".join(_fmt_time(x) for x in (m["entry"].get("start_time"),
                                                               m["entry"].get("end_time")) if x)),
                ("Specimen", " · ".join(str(x) for x in (m["sample"].get("name"), m["sample"].get("identifier_sample"),
                                                         m["sample"].get("chemical_formula") or
                                                         m["sample"].get("atom_types"),
                                                         m["sample"].get("physical_form")) if x)),
                ("Microscope", " · ".join(str(x) for x in (instrument_label(m["instrument"]),
                                                           m["instrument"].get("voltage_kV") and
                                                           f"{m['instrument']['voltage_kV']} kV") if x)),
                ("People", ", ".join(u.get("name", "") for u in m.get("users") or [] if u.get("name"))),
                ("Files", str(len(self.ctx.files()))),
                ("Transfer to", self.ctx.target_status()[1] if getattr(self, "transfer", False) else ""),
                ("Kept as in the files", ", ".join(self.ctx.conflicts()) if getattr(self, "transfer", False) else ""),
                ("Folder", (self.ctx.naming_preview() or ([], ""))[1])]
        rows = [r for r in rows if r[0] not in ("Transfer to", "Kept as in the files") or r[1]]
        t = "".join(f"<tr><td style='padding:1px 8px 1px 0;color:#555'>{_esc(a)}</td><td>{_esc(b or '–')}</td></tr>"
                    for a, b in rows)
        msg = f"Here is what I have:<table style='font-size:13px'>{t}</table>"
        up = "⇄ Transfer" if getattr(self, "transfer", False) else "⬆ Upload to NOMAD"
        ch = [(up, "__upload__"), ("✎ Change something", "__change__")]
        if req:
            msg += (f"<span style='color:#c62828'>Still missing (required): {_esc(', '.join(req))}</span> — "
                    f"fill them in tab 2 or tell me.")
            ch = [("✎ Change something", "__change__"), (up + " anyway", "__upload__")]
        elif rec:
            msg += f"<small style='color:#ef6c00'>Recommended, but optional: {_esc(', '.join(rec))}</small>"
        return self._bot(msg, ch)

    def _instrument_options(self):
        m = self._meta()
        seen, out = set(), []
        hint = " ".join(str(x) for x in (m["instrument"].get("vendor"), m["instrument"].get("model"),
                                         " ".join(f.get("name", "") for f in self.ctx.files()))).lower()

        def score(o):
            kws = [str(k).lower() for k in o.get("keywords") or []] + [str(o.get("model") or "").lower()]
            return -sum(1 for k in kws if k and k in hint)
        for o in sorted(list(self.kb.data["instruments"]) + list(self.ctx.known_instruments()), key=score):
            key = (instrument_label(o).lower(), str(o.get("identifier") or o.get("serial_number") or ""))
            if key in seen:
                continue
            seen.add(key)
            out.append(o)
        return out

    # --------------------------------------------------------------- answers
    def _handle(self, step, value, typed):
        m = self._meta()
        val = value
        if val == "__help__" or (typed and step != "help" and re.search(r"\b(api[- ]?)?token\b", str(val), re.I)
                                 and not self._is_question(str(val)) and step not in ("t_oasis",)):
            self._help_return = step if step != "help" else getattr(self, "_help_return", "task")
            self.step = "help"
            return self._ask("help")
        if step == "help":
            if val == "__back__":
                return self._goto(getattr(self, "_help_return", None) or "task")
            key = val if val in HELP else next((k for k in HELP if k in str(val).lower()), None)
            if key:
                return [self._bot(HELP[key][1])] + self._ask("help")
            return [self._bot(self.answer(str(val)))] + self._ask("help")
        if step == "task":
            if val == "__transfer__" or (typed and re.search(r"transfer|übertrag|another oasis|other oasis", str(val),
                                                             re.I)):
                self.ctx.set_transfer(True)
                return self._goto("t_what")
            self.transfer = False
            if self.ctx.is_transfer():
                self.ctx.set_transfer(False)
            return self._goto("project")
        if step == "t_what":
            if val == "__project__" or (typed and re.search(r"project|projekt|whole|all", str(val), re.I)):
                self.transfer = "project"
                return self._goto("t_src")
            self.transfer = True
            return [self._bot("A transfer of NXem files: they are copied as they are (no conversion) to another "
                              "Oasis, with an updated ELN entry and README.")] + self._goto("t_files")
        if step == "t_src":
            if val not in {u for u, _n in self.ctx.projects()}:
                return [self._bot("Please choose one of the projects.")] + self._ask(step)
            self.src_project = val
            self.ctx.select_project(val)
            return self._goto("t_oasis")
        if step == "t_dest":
            if val == "__new__":
                self.ctx.select_target_project("__new__", new_name=self.ctx.project_name(self.src_project))
            elif val in {u for u, _n in self.ctx.target_projects()}:
                self.ctx.select_target_project(val)
            else:
                return self._ask(step)
            return self._goto("t_psummary")
        if step == "t_psummary":
            if val == "__go__":
                return [self._bot(self.ctx.transfer_project() or "The transfer has started.")]
            if val == "__change__":
                return self._goto("t_src")
            return self._ask(step)
        if step == "t_files":
            if val in (YES, True) or typed:
                if not self.ctx.files():
                    return [self._bot("I do not see any files yet. Add them in tab 1, then click again.",
                                      [("✔ The files are added", YES)])]
                self.ctx.set_transfer(True)
                return self._goto("t_oasis")
            return self._ask(step)
        if step == "t_oasis":
            vals = {v for _l, v in self.ctx.target_instances()}
            if val in vals:
                self.ctx.set_target(val)
            elif typed and re.match(r"^(https?://\S+|[\w-]+(\.[\w-]+)*\.[a-z]{2,}(/\S*)?)$", str(val).strip(), re.I):
                url = str(val).strip()
                self.ctx.set_target("__custom__", url if url.startswith("http") else "https://" + url)
            else:
                return [self._bot("Please choose an Oasis or type its address.")] + self._ask(step)
            return self._goto("t_token")
        if step == "t_token":
            if val == "__token_help__":
                return [self._bot(HELP["token"][1])] + self._ask(step)
            ok, _txt = self.ctx.target_status()
            if not ok:
                return [self._bot("I am not connected to that Oasis yet. Check the address and the token in tab 4 "
                                  "and press connect.")] + self._ask(step)
            return self._goto("t_dest" if getattr(self, "transfer", None) == "project" else "t_project")
        if step == "t_project":
            if val == "__new__" or (typed and val not in {u for u, _n in self.ctx.target_projects()}):
                name = "" if val == "__new__" else str(val)
                name = name or m["project"].get("name") or m["entry"].get("experiment_alias") or "Transferred data"
                self.ctx.select_target_project("__new__", new_name=name)
                msg = f"OK, a new project <b>{_esc(name)}</b> will be created there."
            else:
                self.ctx.select_target_project(val)
                msg = "OK, the data sets go into that project."
            self.step = "summary"
            return [self._bot(msg + " Check the metadata in tab 2 (taken from the files) and change what is out of "
                                    "date; the new ELN entry uses it.")] + [self._summary()]
        if step == "project":
            if val == "__new__" or (typed and val not in {u for u, _n in self.ctx.projects()}):
                if typed and val != "__new__":
                    self._update("project", {"name": val})
                    self.ctx.select_project("__new__", new_name=val)
                    return [self._bot(f"OK, a new project <b>{_esc(val)}</b> will be created.")] + \
                        self._goto("files")
                return self._goto("project_name")
            self.ctx.select_project(val)
            return [self._bot("OK, the data go into that project.")] + self._goto("files")
        if step == "project_name":
            name = self.pending.get("value") if val == YES else val
            if not name or val == YES and not name:
                return self._ask(step, repeat=True)
            self._update("project", {"name": name})
            self.ctx.select_project("__new__", new_name=name)
            return [self._bot(f"Fine: new project <b>{_esc(name)}</b>.")] + self._goto("files")
        if step == "files":
            if val == "__more__":
                return [self._bot("Add them in tab 1 and click “Continue” here when you are done.",
                                  [("✔ Continue", YES)])]
            if not self.ctx.files():
                return [self._bot("I do not see any files yet. Add them in tab 1, then click again.",
                                  [("✔ The files are added", YES)])]
            if val == YES or typed:
                self.ctx.apply_file_hints()
                return self._goto("experiment")
            return self._ask(step)
        if val == EDIT:
            self.pending = {}
            return self._ask(step, repeat=True)
        if val == SKIP and step not in ("fill", "naming"):
            return self._goto(self._next(step))
        handler = getattr(self, f"_h_{step}", None)
        if handler:
            return handler(val, typed, m)
        return self._goto(self._next(step))

    def _h_experiment(self, val, typed, m):
        title = self.pending.get("value") if val == YES else val
        if not title:
            return self._ask("experiment", repeat=True)
        self._update("entry", {"experiment_alias": str(title)})
        return self._goto("times")

    def _h_times(self, val, typed, m):
        if val == YES:
            return self._goto("instrument")
        d = self._read("times", val, "Times as ISO 8601 (YYYY-MM-DDTHH:MM) in local time; today is "
                       f"{dt.datetime.now().astimezone().date().isoformat()}.", ["start_time", "end_time"],
                       ["start_time"])
        if not d:
            parts = re.split(r"\s+(?:to|bis|-|–)\s+", str(val), maxsplit=1)
            d = {"start_time": md.to_iso(parts[0])}
            if len(parts) > 1:
                d["end_time"] = md.to_iso(parts[1]) or md.to_iso(parts[0].split(" ")[0] + " " + parts[1])
        d = {k: md.to_iso(v) for k, v in d.items() if md.to_iso(v)}
        if not d.get("start_time"):
            return [self._bot("I could not read a date from that. Please write it like 2026-11-20 10:00.")]
        self._update("entry", d)
        return [self._bot(f"Recorded from {_esc(_fmt_time(d['start_time']))}" +
                          (f" to {_esc(_fmt_time(d['end_time']))}" if d.get("end_time") else "") + ".")] + \
            self._goto("instrument")

    def _h_instrument(self, val, typed, m):
        opts = self.pending.get("options") or {}
        if val == "__files__":
            return [self._bot("OK, as in the files.")] + self._goto("sample_name")
        if not typed and val in opts:
            o = opts[val]
            ins = {k: o.get(k) for k in ("name", "vendor", "model", "type", "emitter_type", "capabilities",
                                         "detectors", "identifier", "serial_number", "location") if o.get(k)}
            if o.get("voltage_kV") and not m["instrument"].get("voltage_kV"):
                ins["voltage_kV"] = o["voltage_kV"]
            self._update("instrument", ins)
            return [self._bot(f"Microscope: <b>{_esc(instrument_label(o))}</b>.")] + self._goto("sample_name")
        keys = ["name", "vendor", "model", "type", "emitter_type", "voltage_kV", "location"]
        d = self._read("instrument", val, "type is one of tem, sem, fib. emitter_type is one of 'cold field emitter', "
                       "'Schottky field emitter', 'thermionic (LaB6)', 'thermionic (W)'. voltage_kV is a "
                       "number in kV.", keys, ["vendor", "model"], context=self.kb.search(val))
        if not d:
            d = {"name": val}
        if d.get("voltage_kV") is not None:
            try:
                d["voltage_kV"] = float(re.sub(r"[^\d.]", "", str(d["voltage_kV"])))
            except ValueError:
                d.pop("voltage_kV")
        if not d:
            d = {"name": val}
        self._update("instrument", d)
        return [self._bot("Noted: " + _esc(", ".join(f"{k} = {v}" for k, v in d.items())) + ".")] + \
            self._goto("sample_name")

    def _h_sample_name(self, val, typed, m):
        name = self.pending.get("value") if val == YES else val
        if not name:
            return self._ask("sample_name", repeat=True)
        self._update("sample", {"name": str(name)})
        return self._goto("sample_id")

    def _h_sample_id(self, val, typed, m):
        sid = self.pending.get("value") if val == YES else val
        if sid:
            self._update("sample", {"identifier_sample": str(sid).strip()})
        return self._goto("composition")

    def _h_composition(self, val, typed, m):
        if val == YES:
            return self._goto("physical_form")
        text = str(val)
        st = self.kb.sample_type_for(text)
        keys = ["chemical_formula", "atom_types", "components", "physical_form"]
        d = self._read("composition", text,
            "chemical_formula: one formula in Hill-like notation (e.g. SrTiO3) only if the specimen is a single "
            "compound; atom_types: comma-separated element symbols of everything in it; components: a list of "
            "{name, chemical_formula} for layers / phases (e.g. film and substrate); physical_form: one of "
            + ", ".join(PHYSICAL_FORMS) + ".", keys, ["atom_types"], context=self.kb.search(text))
        if not d:
            d = {}
            if re.fullmatch(r"\s*([A-Z][a-z]?\d*(\.\d+)?)+\s*", text):
                d["chemical_formula"] = text.strip()
            elif re.fullmatch(r"\s*[A-Z][a-z]?(\s*,\s*[A-Z][a-z]?)*\s*", text):
                d["atom_types"] = ", ".join(x.strip() for x in text.split(","))
        if st:
            if st.get("atom_types") and not d.get("atom_types") and not d.get("chemical_formula"):
                d["atom_types"] = st["atom_types"]
            if st.get("physical_form") and not d.get("physical_form"):
                d["physical_form"] = st["physical_form"]
        comps = d.pop("components", None)
        if isinstance(comps, list):
            comps = [{"name": str(c.get("name")), "chemical_formula": str(c.get("chemical_formula") or "")}
                     for c in comps if isinstance(c, dict) and c.get("name")]
        if isinstance(d.get("atom_types"), list):
            d["atom_types"] = ", ".join(map(str, d["atom_types"]))
        if d.get("physical_form") not in PHYSICAL_FORMS:
            d.pop("physical_form", None)
        sample_update = {k: v for k, v in d.items() if k in ("chemical_formula", "atom_types", "physical_form")}
        if comps:
            sample_update["components"] = comps
        hist = richtext.to_text(m["sample"].get("history") or "").strip()
        if not sample_update:
            return [self._bot("I could not make out the composition. Give a formula (SrTiO3) or the elements "
                              "(C, H, O, N).")]
        self._update("sample", sample_update)
        mm = self._meta()
        els = md.atom_types_of(mm)
        if els and not mm["sample"].get("atom_types"):
            self._update("sample", {"atom_types": ", ".join(els)})
        if not hist and not d.get("chemical_formula"):
            self._update("sample", {"history": richtext.from_text(text)})
        note = f" ({_esc(st['note'])})" if st and st.get("note") else ""
        shown = sample_update.get("chemical_formula") or ", ".join(els) or sample_update.get("atom_types")
        return [self._bot(f"Composition: <b>{_esc(shown)}</b>{note}." +
                          (f" Components: {_esc('; '.join(c['name'] + (': ' + c['chemical_formula'] if c['chemical_formula'] else '') for c in comps))}."
                           if comps else ""))] + self._goto("physical_form")

    def _h_physical_form(self, val, typed, m):
        pf = self.pending.get("value") if val == YES else val
        if typed:
            low = str(val).lower().replace(" ", "_")
            pf = next((p for p in PHYSICAL_FORMS if p in low or low in p), str(val))
        if pf:
            self._update("sample", {"physical_form": pf})
        return self._goto("preparation")

    def _h_preparation(self, val, typed, m):
        if val == YES:
            return self._goto("description")
        d = self._read("preparation", val, "preparation_date: ISO date (YYYY-MM-DD) if the answer gives one, today is "
                       f"{dt.datetime.now().astimezone().date().isoformat()}; history: the preparation in one or two "
                       "clear sentences; thickness_nm: the thickness in nm if given.",
                       ["preparation_date", "history", "thickness_nm"], ["history", "preparation_date"],
                       context=self.kb.search(val))
        d = d or {"history": val}
        upd = {"history": richtext.from_text(str(d.get("history") or val))}
        if d.get("preparation_date") and md.to_iso(d["preparation_date"]):
            upd["preparation_date"] = md.to_iso(d["preparation_date"])
        try:
            if d.get("thickness_nm") is not None:
                upd["thickness"] = float(re.sub(r"[^\d.]", "", str(d["thickness_nm"])))
                upd["thickness_unit"] = "nm"
        except ValueError:
            pass
        self._update("sample", upd)
        return self._goto("description")

    def _h_description(self, val, typed, m):
        if val == YES:
            return self._goto("users")
        self._update("entry", {"experiment_description": richtext.from_text(str(val))})
        return self._goto("users")

    def _h_users(self, val, typed, m):
        users = [u for u in m.get("users") or [] if u.get("name")]
        if val == YES and self.pending.get("value"):
            me = self.pending["value"]
            u = {"name": me["name"], "role": "operator"}
            if me.get("user_id"):
                u["nomad_user_id"] = me["user_id"]
            if not any(md.same_person(u["name"], x) for x in users):
                users.append(u)
            self._update("users", users)
            self.pending = {}
            return self._ask("users")
        if val == YES:
            return self._goto(self._next("users"))
        if val == "__add__":
            return [self._bot("Who else? (name, and ORCID if you know it)")]
        d = self._read("person", val, "name: full name of the person; orcid: the ORCID iD if given; email: the e-mail "
                       "address if given; role: e.g. operator, sample preparation, principal investigator.",
                       ["name", "orcid", "email", "role"], ["name"])
        if not d:
            orcid = re.search(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", str(val))
            d = {"name": re.sub(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", "", str(val)).strip(" ,;"),
                 "orcid": orcid.group(0) if orcid else None}
        if not d.get("name"):
            return [self._bot("Please give the person's name.")]
        u = {k: v for k, v in d.items() if v}
        if u.get("orcid"):
            u["orcid"] = md.norm_orcid(u["orcid"]) or u["orcid"]
        users = [x for x in users if not md.same_person(u["name"], x)] + [u]
        self._update("users", users)
        return self._ask("users")

    def _h_naming(self, val, typed, m):
        ask = self.pending.get("ask")
        if ask and typed:
            from .naming import clean
            v = clean(val, 12 if ask == "sample" else 20)
            if v:
                self.ctx.set_naming(ask, v)
            self.pending = {"proj_asked": True}
            return self._ask("naming")
        if ask == "proj" and not typed and val not in (SKIP, YES):
            self.ctx.set_naming("proj", str(val))
            self.pending = {"proj_asked": True}
            return self._ask("naming")
        if val == SKIP and ask == "proj":
            self.pending = {"proj_asked": True}
            return self._ask("naming")
        if val == "__off__":
            self.ctx.set_naming(enabled=False)
            return [self._bot("OK, the files keep their names.")] + self._goto("summary")
        q = {"__proj__": ("proj", "The project code (letters, digits, dashes; e.g. A01)?"),
             "__nameabr__": ("nameabr", "Your initials (or those of the data creator)?"),
             "__sample__": ("sample", "A short code for the sample (at most 12 letters, digits or dashes, e.g. "
                                      "BTOonSTO, CNT-G, Os80)?")}.get(val)
        if q:
            self.pending = {"proj_asked": True, "ask": q[0]}
            return [self._bot(q[1])]
        if val == YES:
            return self._goto("summary")
        return self._ask("naming")

    def _h_summary(self, val, typed, m):
        if val == "__upload__":
            msg = self.ctx.upload()
            return [self._bot(msg or "The upload has started: its progress is shown below and in tab 4.")]
        if val == "__change__":
            ch = [("Title", "experiment"), ("Time", "times"), ("Microscope", "instrument"), ("Specimen", "sample_name"),
                  ("Composition", "composition"), ("Form", "physical_form"), ("Preparation", "preparation"),
                  ("Aim", "description"), ("People", "users"), ("File names", "naming"), ("Project", "project")]
            self.step = "change"
            return [self._bot("What do you want to change?", ch)]
        if typed:
            return [self._bot(self.answer(val))] + self._ask("summary")
        return self._ask("summary")

    def _h_fill(self, val, typed, m):
        fields = list(self.pending.get("fields") or [])
        if not fields:
            self.step = "summary"
            return [self._summary()]
        sec, key, label, typ, _h = fields.pop(0)
        if val != SKIP:
            v = str(val).strip()
            if key == "atom_types" and re.fullmatch(r"\s*([A-Z][a-z]?\d*(\.\d+)?)+\s*", v) and "," not in v:
                key, v = "chemical_formula", v
            if typ == "datetime":
                v = md.to_iso(v)
                if not v:
                    fields.insert(0, (sec, key, label, typ, _h))
                    self.pending = {"fields": fields}
                    return [self._bot("I could not read that date; please write it like 2026-11-18.")] + \
                        self._ask("fill")
            elif typ == "float":
                try:
                    v = float(re.sub(r"[^\d.eE+-]", "", v))
                except ValueError:
                    v = None
            if v not in (None, ""):
                self._update(sec, {key: v})
        self.pending = {"fields": fields}
        return self._ask("fill")

    def _h_change(self, val, typed, m):
        if val in self.STEPS:
            self.pending = {}
            self._return_to = val
            return self._goto(val)
        self.step = "summary"
        return self._ask("summary")
