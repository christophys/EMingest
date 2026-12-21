# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""The HPC block shared by the NOMAD dashboards (fit4DSTEM, fitLARBED): run a job on a SLURM cluster (SSH login
from the dashboard, or a start command for a terminal) or on a Galaxy server (https://usegalaxy.eu and others).

::

    Run on       (•) SLURM cluster (SSH)   ( ) Galaxy (usegalaxy.eu …)
    ── SLURM ──  server [▾ remembered: user@login-node]
                 login node [hpc.example.org]  user [ab123]  password [•••]  one-time code [•••]
                 partition [gpu]  GPUs (gres) [gpu:1]  account []  modules [cuda/12]  Python env [~/venvs/…]  e-mail []
                 [log in and submit] [queue and log] [cancel the job] [delete data of the job] [log out]
                 or from your computer (ssh key, VPN): [start command …]
    ── Galaxy ── server [usegalaxy.eu ▾]  API key [•••]  [connect]   ✔ signed in as …
                 history [▾ / new]  tool [search …] [▾ tool id]  inputs of the tool: data → files of the job, values
                 [send the data and run] [status] [fetch the results → NOMAD]

The servers (login node, user name, SLURM settings; Galaxy server, history, tool) are remembered in the browser
(:mod:`emingest.browserstore`, keys ``hpc_servers`` and ``galaxy``) and offered again; **passwords, one-time codes
and API keys never**.

The app keeps its job-specific settings (epochs, nodes …) and gives callbacks:
``job_name()``; ``on_submit(cluster, panel)`` starts the job (``panel.line`` shows output lines);
``galaxy_inputs()`` -> [dict(name, nomad=(client, upload_id, path)) or dict(name, path=local file)];
``on_galaxy_results(paths)`` (default: into the results block, :mod:`emingest.target`).
A Galaxy tool that does the work must be installed on that Galaxy server; any tool or workflow can be chosen.
"""
from __future__ import annotations

import html
import json
import os
import threading
import time
import urllib.parse

import ipywidgets as W

from .browserstore import remember_list
from .galaxy import SERVERS, GalaxyClient, GalaxyError
from .hpc_ssh import Cluster, SubmitError, UnknownHost, has_ssh, install_ssh

LABEL_W = "150px"
SLURM_FIELDS = [("partition", "partition", "e.g. gpu"), ("gres", "GPUs (gres)", "e.g. gpu:a100:1"),
                ("account", "account", "(none)"), ("modules", "modules", "e.g. python/3.12 cuda/12.4"),
                ("venv", "Python env.", "~/venvs/…"), ("email", "e-mail (SLURM)", "for messages of SLURM")]


def _ok(msg, ok=True):
    c = "#1b5e20" if ok is True else ("#b26a00" if ok is None else "crimson")
    return f"<small style='color:{c}'>{msg}</small>"


def _lab(t):
    return W.HTML(f"<b>{t}</b>" if t else "", layout=W.Layout(width=LABEL_W, min_width=LABEL_W))


def _txt(value, label, ph="", width="300px"):
    return W.Text(value=value, description=label, placeholder=ph, style={"description_width": "120px"},
                  layout=W.Layout(width=width))


class HpcPanel:
    """See module docstring."""

    synchronous = False

    def __init__(self, app="app", store=None, cluster_cls=Cluster, slurm_defaults=None, ssh_host_env=None,
                 server_mode=True, secure=True, allowed_hosts=(), work_dir=None, runner=None, log=None,
                 job_name=None, on_submit=None, galaxy_inputs=None, galaxy_tool="", on_galaxy_results=None,
                 target=None, show_slurm=("partition", "gres", "account", "modules", "venv", "email"),
                 labels=None, trusted=None, actions=None, lib=None):
        self.app, self.store, self.cluster_cls = app, store, cluster_cls
        self.server_mode, self.secure, self.allowed_hosts = server_mode, secure, tuple(allowed_hosts or ())
        self.work_dir = os.path.abspath(work_dir or os.getcwd())
        self.runner = runner
        self.log = log or (lambda t: None)
        self.job_name = job_name or (lambda: "job")
        self.on_submit = on_submit
        self.galaxy_inputs = galaxy_inputs or (lambda: [])
        self.on_galaxy_results = on_galaxy_results
        self.target = target
        self.cluster = None
        self.trusted = trusted if trusted is not None else {}     # {"host:port": fingerprint} confirmed
        self._pending = None
        self.galaxy = None
        self._gjobs = []                      # Galaxy jobs of this session
        lb = dict(submit="log in and submit", status="queue and log", cancel="cancel the job",
                  clean="delete data of the job")
        lb.update(labels or {})
        # ---- where
        kinds = self._mem("hpc_kind") if isinstance(self._mem("hpc_kind"), dict) else {}
        self.w_kind = W.ToggleButtons(options=[("SLURM cluster (SSH)", "slurm"), ("Galaxy (usegalaxy.eu …)", "galaxy")],
                                      value=kinds.get(app) if kinds.get(app) in ("slurm", "galaxy") else "slurm",
                                      style={"button_width": "200px"})
        self.w_kind.observe(lambda _c: self._kind(), names="value")
        # ---- SLURM
        servers = self._servers()
        last = servers[0] if servers else {}
        d = dict(slurm_defaults or {})
        self.w_server = W.Dropdown(options=self._server_options(servers), value=0 if servers else -1,
                                   layout=W.Layout(width="420px"))
        self.w_server.observe(lambda ch: self._pick_server(ch["new"]), names="value")
        self.w_host = _txt(last.get("host") or os.environ.get(ssh_host_env or "", ""), "login node",
                           "hpc.example.org", "420px")
        self.w_user = _txt(last.get("user", ""), "user name", "", "300px")
        self.w_pass = W.Password(description="password", style={"description_width": "120px"},
                                 layout=W.Layout(width="300px"))
        self.w_code = W.Password(description="one-time code", placeholder="only if asked for",
                                 style={"description_width": "120px"}, layout=W.Layout(width="300px"))
        self.w_trust = W.Checkbox(value=False, description="the fingerprint is correct", indent=False,
                                  layout=W.Layout(display="none"))
        self.w_slurm = {}
        for k, lbl, ph in SLURM_FIELDS:
            v = last.get(k) if last.get(k) is not None else d.get(k, "")
            self.w_slurm[k] = _txt(str(v or ""), lbl, ph, "420px" if k in ("modules", "email") else "300px")
            if k not in show_slurm:
                self.w_slurm[k].layout.display = "none"
        self.w_msg = W.HTML()
        self.w_out = W.Textarea(layout=W.Layout(width="98%", height="170px"), disabled=True)
        self.w_alias = _txt("hpc", "ssh host", "name in ~/.ssh/config", "300px")
        self.w_cmd = W.Textarea(layout=W.Layout(width="98%", height="80px"), placeholder="the start command appears "
                                "here once the job is prepared")
        btn = []
        acts = dict(actions or {})               # the app's own functions for the buttons, if it has them
        for key, fn, icon, style, width in (("submit", self._submit, "paper-plane", "primary", "200px"),
                                            ("status", self._status, "refresh", "", "150px"),
                                            ("cancel", self._cancel, "ban", "", "150px"),
                                            ("clean", self._clean, "trash", "", "200px")):
            b = W.Button(description=lb[key], icon=icon, button_style=style, layout=W.Layout(width=width))
            b.on_click(lambda _b, fn=acts.get(key, fn): self._run(fn, self.w_msg))
            btn.append(b)
        b_out = W.Button(description="log out", icon="sign-out", layout=W.Layout(width="110px"))
        b_out.on_click(lambda _b: (acts.get("logout") or self.logout)())
        self.b_submit = btn[0]
        if lib is not None:                      # the app shows the state of the SSH library itself
            lib = [lib]
        elif has_ssh():
            lib = []
        else:
            lib = []
            self.w_lib_msg = W.HTML()
            t = ("<b style='color:#b00020'>The Python package 'paramiko' (SSH) is missing here</b>; it is needed for "
                 "the direct login. ")
            if server_mode:
                lib = [W.HTML(t + "Please ask the administrators of this NOMAD installation to install it, or use the "
                                  "start command below.")]
            else:
                b_inst = W.Button(description="install paramiko", icon="download", button_style="warning")
                b_inst.on_click(lambda _b: self._run(lambda: (install_ssh(self.log), setattr(
                    self.w_lib_msg, "value", _ok("installed"))), self.w_lib_msg))
                lib = [W.HTML(t + "Install it with this button, or use the start command below."), b_inst,
                       self.w_lib_msg]
        rows = [W.HBox([_lab("server"), self.w_server]),
                W.HBox([_lab(""), W.VBox([self.w_host, self.w_user]), W.VBox([self.w_pass, self.w_code])])]
        sl = [self.w_slurm[k] for k, _l, _p in SLURM_FIELDS]
        rows += [W.HBox([_lab("SLURM"), W.VBox(sl[0:3:2]), W.VBox(sl[1:2] + sl[4:5])]),
                 W.HBox([_lab(""), W.VBox([sl[3], sl[5]])])]
        rows += lib
        self.slurm_settings = W.VBox(rows)
        # the box for the fingerprint right below the message that asks for it
        self.slurm_run = W.VBox([W.HBox([_lab(""), W.HBox(btn + [b_out])]), W.HBox([_lab(""), self.w_msg]),
                                 W.HBox([_lab(""), self.w_trust]), self.w_out,
                       W.HTML("<small>The password and one-time code are used for this login only and are never "
                              "stored. The computer that runs this dashboard must reach the login node; the start "
                              "script runs detached there, so closing the dashboard does not stop the job. "
                              "<b>Or start it from your computer</b> (ssh key, VPN): run the command below in a "
                              "terminal. It contains an access token, so do not pass it on.</small>"),
                       W.HBox([_lab(""), self.w_alias]), self.w_cmd])
        # ---- Galaxy
        gm = self._mem("galaxy") or {}
        gopts = list(SERVERS) + [(u, u) for u in gm.get("servers", []) if u not in [v for _l, v in SERVERS]]
        self.w_gurl = W.Combobox(value=gm.get("url") or SERVERS[0][1], options=[v for _l, v in gopts],
                                 ensure_option=False, description="server", style={"description_width": "120px"},
                                 layout=W.Layout(width="420px"))
        self.w_gkey = W.Password(description="API key", placeholder="Galaxy: User → Preferences → Manage API Key",
                                 style={"description_width": "120px"}, layout=W.Layout(width="420px"))
        b_gc = W.Button(description="connect", icon="plug", layout=W.Layout(width="110px"))
        b_gc.on_click(lambda _b: self._run(self.galaxy_connect, self.w_gmsg))
        self.w_gconn = W.HTML()
        self.w_ghist = W.Combobox(value=gm.get("history") or f"{app} {time.strftime('%Y-%m-%d')}",
                                  placeholder="name of a history (new if it does not exist)", ensure_option=False,
                                  description="history", style={"description_width": "120px"},
                                  layout=W.Layout(width="420px"))
        self.w_gq = W.Text(placeholder="search tools, e.g. python, hyperspy …", layout=W.Layout(width="260px"))
        b_gs = W.Button(description="find", icon="search", layout=W.Layout(width="80px"))
        b_gs.on_click(lambda _b: self._run(self._galaxy_search, self.w_gmsg))
        self.w_gtool = W.Combobox(value=(gm.get("tools") or {}).get(app, galaxy_tool), ensure_option=False,
                                  placeholder="tool ID", description="tool", style={"description_width": "120px"},
                                  layout=W.Layout(width="420px"))
        b_gt = W.Button(description="show its inputs", icon="list", layout=W.Layout(width="150px"))
        b_gt.on_click(lambda _b: self._run(self._galaxy_tool, self.w_gmsg))
        self.w_ginputs = W.VBox([])
        self._ginputs = []
        gb = []
        for text, fn, icon, style in (("send the data and run", self._galaxy_run, "paper-plane", "primary"),
                                      ("status", self._galaxy_status, "refresh", ""),
                                      ("fetch the results", self._galaxy_fetch, "download", "success")):
            b = W.Button(description=text, icon=icon, button_style=style, layout=W.Layout(width="200px"))
            b.on_click(lambda _b, fn=fn: self._run(fn, self.w_gmsg))
            gb.append(b)
        self.w_gmsg = W.HTML()
        self.w_gout = W.HTML()
        self.galaxy_settings = W.VBox([
            W.HBox([_lab("Galaxy"), W.VBox([self.w_gurl, self.w_gkey]), b_gc]), W.HBox([_lab(""), self.w_gconn]),
            W.HBox([_lab(""), self.w_ghist]),
            W.HBox([_lab(""), self.w_gtool, b_gt]), W.HBox([_lab(""), self.w_gq, b_gs]),
            W.HBox([_lab(""), self.w_ginputs])])
        self.galaxy_run = W.VBox([
            W.HBox([_lab(""), W.HBox(gb)]), W.HBox([_lab(""), self.w_gmsg]),
            W.HBox([_lab(""), self.w_gout]),
            W.HTML("<small>The data are sent to the Galaxy server (files in NOMAD: Galaxy fetches them with a link "
                   "that is valid for a short time; files of this session: uploaded from here), the tool runs "
                   "there, and <i>fetch the results</i> puts its outputs into the folder of the results (tab of the "
                   "results). The tool must be installed on that Galaxy server — search for it, or enter its ID. The "
                   "API key is used for this session only and never stored.</small>")])
        # settings (where and how: needed before the job is prepared) and running (after); box: both
        self.settings_box = W.VBox(([store.widget] if store is not None and store.widget is not None else [])
                                   + [W.HBox([_lab("Run on"), self.w_kind]), self.slurm_settings,
                                      self.galaxy_settings])
        self.run_box = W.VBox([self.slurm_run, self.galaxy_run])
        self.box = W.VBox([self.settings_box, self.run_box])
        if store is not None:
            store.on_load.append(lambda _s: self._load_remembered())
        self._kind()

    # ================================================================== helpers
    def _mem(self, key):
        return self.store.get(key) if self.store else None

    def _run(self, fn, w_msg):
        def go():
            try:
                fn()
            except InterruptedError:
                w_msg.value = _ok("stopped", None)
            except Exception as e:  # noqa: BLE001
                w_msg.value = _ok(html.escape(str(e)), False)
        if self.runner is not None and not self.synchronous:
            self.runner(go)
        elif self.synchronous:
            go()
        else:
            threading.Thread(target=go, daemon=True).start()

    def _kind(self):
        g = self.w_kind.value == "galaxy"
        for w in (self.slurm_settings, self.slurm_run):
            w.layout.display = "none" if g else "flex"
        for w in (self.galaxy_settings, self.galaxy_run):
            w.layout.display = "flex" if g else "none"

    # ================================================================== remembered servers
    def _servers(self):
        return [s for s in (self._mem("hpc_servers") or []) if isinstance(s, dict) and s.get("host")]

    @staticmethod
    def _server_options(servers):
        return [(f"{s.get('user') + '@' if s.get('user') else ''}{s['host']}"
                 + (f" · {s['partition']}" if s.get("partition") else ""), i) for i, s in enumerate(servers)] + \
            [("— a new server —", -1)]

    def _pick_server(self, i):
        servers = self._servers()
        if i is None or i < 0 or i >= len(servers):
            return
        s = servers[i]
        self.w_host.value, self.w_user.value = s.get("host", ""), s.get("user", "")
        for k, w in self.w_slurm.items():
            if s.get(k) is not None:
                w.value = str(s[k])

    def _load_remembered(self):
        servers = self._servers()
        self.w_server.options = self._server_options(servers)
        if servers and not self.w_host.value.strip():
            self.w_server.value = 0
            self._pick_server(0)
        gm = self._mem("galaxy") or {}
        if gm.get("url") and self.galaxy is None:
            self.w_gurl.value = gm["url"]
        if (gm.get("tools") or {}).get(self.app) and not self.w_gtool.value:
            self.w_gtool.value = gm["tools"][self.app]

    def remember_server(self):
        """The login node, user name and SLURM settings (never the password) into the browser."""
        if self.store is None or not self.w_host.value.strip():
            return
        s = {"host": self.w_host.value.strip(), "user": self.w_user.value.strip(),
             **{k: w.value.strip() for k, w in self.w_slurm.items()}}
        servers = remember_list(self._servers(), s, key=lambda x: (x.get("host"), x.get("user")), n=8)
        self.store.set("hpc_servers", servers)
        kinds = self._mem("hpc_kind") if isinstance(self._mem("hpc_kind"), dict) else {}
        self.store.set("hpc_kind", dict(kinds, **{self.app: self.w_kind.value}))
        self.w_server.options = self._server_options(servers)

    def slurm(self):
        """The SLURM settings of the server: dict(partition, gres, account, modules, venv, email)."""
        return {k: w.value.strip() for k, w in self.w_slurm.items()}

    # ================================================================== SLURM over SSH
    def login(self):
        """The SSH session (logs in if needed)."""
        if self.cluster is not None and self.cluster.connected:
            return self.cluster
        if not self.secure:
            raise SubmitError("this page was not loaded through https: a password entered here could be read on the "
                              "way. Use the start command below.")
        c = self.cluster_cls(self.w_host.value, self.w_user.value.strip(), self.trusted)
        if self.allowed_hosts and c.host not in self.allowed_hosts:
            raise SubmitError("this dashboard may only connect to: " + ", ".join(self.allowed_hosts))
        if self.w_trust.value and self._pending and self._pending[0] == c.label:
            self.trusted[c.label] = self._pending[1]
        if not self.w_pass.value:
            raise SubmitError("enter your password for the cluster")
        self.w_msg.value = _ok(f"connecting to {html.escape(c.label)} …", None)
        try:
            c.connect(self.w_pass.value, self.w_code.value)
        except UnknownHost as e:
            self._pending = (e.host, e.fingerprint)
            self.w_trust.value, self.w_trust.layout.display = False, ""
            raise SubmitError(f"{e}. Compare the fingerprint with the one published by your computing centre, tick "
                              "the box below and press the button again. Your password has not been sent.") from None
        finally:
            self.w_code.value = ""
        self.w_pass.value = ""
        self.w_trust.layout.display = "none"
        self.cluster = c
        self.remember_server()
        self.log(f"logged in to {c.label} as {c.user}")
        return c

    def logout(self):
        if self.cluster is not None:
            self.cluster.close()
        self.cluster, self.w_pass.value = None, ""
        self.w_msg.value = _ok("logged out")

    def line(self, text):
        """One line of output of the start script (shown below the buttons)."""
        self._lines = getattr(self, "_lines", [])
        self._lines.append(text)
        self.w_out.value = "\n".join(self._lines[-200:])

    def _submit(self):
        if self.on_submit is None:
            raise SubmitError("nothing to submit")
        c = self.login()
        self._lines = []
        self.on_submit(c, self)

    def _status(self):
        self.w_out.value = self.login().status(self.job_name())
        self.w_msg.value = _ok("updated " + time.strftime("%H:%M:%S"))

    def _cancel(self):
        self.w_msg.value = _ok(html.escape(self.login().cancel(self.job_name()) or "no jobs to cancel"))

    def _clean(self):
        c = self.login()
        self.w_msg.value = _ok("comparing the results with those in NOMAD …", None)
        self.w_out.value = out = c.clean(self.job_name())
        last = out.strip().splitlines()[-1] if out.strip() else "no answer"
        self.w_msg.value = _ok(html.escape(last), "nothing was deleted" not in last)

    # ================================================================== Galaxy
    def galaxy_connect(self):
        g = GalaxyClient(self.w_gurl.value, self.w_gkey.value)
        me = g.me()
        self.galaxy = g
        hist = g.histories()
        self._hist = {h["name"]: h["id"] for h in hist if h.get("name")}
        cur = self.w_ghist.value
        self.w_ghist.options = list(self._hist)
        self.w_ghist.value = cur
        quota = f", {me['quota_percent']:.0f} % of the quota used" if isinstance(me.get("quota_percent"),
                                                                              (int, float)) else ""
        self.w_gconn.value = _ok(f"✔ signed in to {html.escape(g.url)} as <b>{html.escape(me.get('username') or '')}"
                                 f"</b>{quota}; {len(hist)} histories")
        self._remember_galaxy()
        if self.w_gtool.value.strip():
            self._galaxy_tool()

    def _remember_galaxy(self):
        if self.store is None:
            return
        gm = dict(self._mem("galaxy") or {})
        url = self.galaxy.url if self.galaxy else self.w_gurl.value.strip()
        gm.update(url=url, history=self.w_ghist.value.strip(),
                  servers=remember_list(gm.get("servers"), url, n=5),
                  tools=dict(gm.get("tools") or {}, **({self.app: self.w_gtool.value.strip()}
                                                       if self.w_gtool.value.strip() else {})))
        self.store.set("galaxy", gm)
        kinds = self._mem("hpc_kind") if isinstance(self._mem("hpc_kind"), dict) else {}
        self.store.set("hpc_kind", dict(kinds, **{self.app: self.w_kind.value}))

    def _need_galaxy(self):
        if self.galaxy is None:
            self.galaxy_connect()
        return self.galaxy

    def _galaxy_search(self):
        g = self._need_galaxy()
        ids = g.search_tools(self.w_gq.value.strip() or self.app)
        self.w_gtool.options = ids
        self.w_gmsg.value = _ok(f"{len(ids)} tool(s) found: choose one in the field 'tool'" if ids else
                                "no tool found", True if ids else None)

    def _galaxy_tool(self):
        g = self._need_galaxy()
        tid = self.w_gtool.value.strip()
        if not tid:
            raise GalaxyError("choose a tool")
        t = g.tool(tid)
        ins = g.tool_inputs(t)
        files = [f["name"] for f in self.galaxy_inputs()]
        rows, self._ginputs = [], []
        for k, (name, label, kind, default) in enumerate(ins):
            if kind == "data":
                opts = [(f"file of the job: {n}", ("job", n)) for n in files] + [("(none)", None)]
                w = W.Dropdown(options=opts, value=opts[min(k, len(opts) - 1)][1] if files else None,
                               description=label[:40], style={"description_width": "200px"},
                               layout=W.Layout(width="560px"))
            else:
                w = W.Text(value="" if default is None else str(default), description=label[:40],
                           style={"description_width": "200px"}, layout=W.Layout(width="560px"))
            self._ginputs.append((name, kind, w))
            rows.append(w)
        self.w_ginputs.children = [W.HTML(f"<small><b>{html.escape(t.get('name') or tid)}</b> "
                                          f"{html.escape(t.get('version') or '')}: "
                                          f"{html.escape(t.get('description') or '')}</small>")] + rows
        self.w_gmsg.value = _ok(f"{len(ins)} input(s)")
        self._remember_galaxy()

    def _history(self):
        g = self._need_galaxy()
        name = self.w_ghist.value.strip() or f"{self.app} {time.strftime('%Y-%m-%d')}"
        hid = getattr(self, "_hist", {}).get(name)
        if not hid:
            hid = g.create_history(name)["id"]
            self._hist = dict(getattr(self, "_hist", {}), **{name: hid})
        return hid

    def _signed_url(self, client, upload_id, path):
        """A link to a raw file of NOMAD that Galaxy can fetch (signature token, valid for a short time); None if
        this NOMAD has no public address."""
        base = getattr(client, "public_url", None) or client.url
        if not base or "localhost" in base or "127.0.0.1" in base:
            return None
        tok = client._req("GET", "/auth/signature_token").get("signature_token")
        return (f"{base.rstrip('/')}/uploads/{upload_id}/raw/{urllib.parse.quote(path)}?"
                + urllib.parse.urlencode({"signature_token": tok}))

    def _galaxy_run(self):
        g = self._need_galaxy()
        tid = self.w_gtool.value.strip()
        if not tid:
            raise GalaxyError("choose a tool")
        if not self._ginputs:
            self._galaxy_tool()
        hid = self._history()
        items = {f["name"]: f for f in self.galaxy_inputs()}
        need = {w.value[1] for _n, kind, w in self._ginputs if kind == "data" and w.value}
        ids = {}
        for k, name in enumerate(sorted(need)):
            f = items[name]
            self.w_gmsg.value = _ok(f"sending {html.escape(name)} ({k + 1} of {len(need)}) …", None)
            url = self._signed_url(*f["nomad"]) if f.get("nomad") else None
            if url:
                ids[name] = g.from_url(hid, url, name)["id"]
            else:
                path = f.get("path")
                if not path and f.get("nomad"):
                    client, uid, p = f["nomad"]
                    path = os.path.join(self.work_dir, "galaxy_inputs", os.path.basename(p))
                    client.download_to(uid, p, path)
                ids[name] = g.upload(hid, path, name, progress=lambda s, t: setattr(
                    self.w_gmsg, "value", _ok(f"uploading {html.escape(name)}: {100 * s / max(t, 1):.0f} %", None)))["id"]
        if ids:
            self.w_gmsg.value = _ok("waiting until Galaxy has the data …", None)
            st = g.wait(list(ids.values()), timeout=6 * 3600)
            bad = [n for n, i in ids.items() if st.get(i) != "ok"]
            if bad:
                raise GalaxyError("Galaxy could not get: " + ", ".join(bad))
        inputs = {}
        for name, kind, w in self._ginputs:
            if kind == "data":
                if w.value:
                    inputs[name] = {"src": "hda", "id": ids[w.value[1]]}
            elif w.value != "":
                inputs[name] = w.value
        r = g.run_tool(hid, tid, inputs)
        self._gjobs = [j["id"] for j in r["jobs"]]
        self._gouts = [o["id"] for o in r.get("outputs") or []]
        self._ghid = hid
        self.w_gmsg.value = _ok(f"✔ started on {html.escape(g.url)}: {len(self._gjobs)} job(s)")
        self.w_gout.value = (f"<small><a href='{html.escape(g.history_url(hid))}' target='_blank' rel='noopener'>"
                             f"open the history in Galaxy ↗</a></small>")
        self._remember_galaxy()

    def _galaxy_status(self):
        g = self._need_galaxy()
        if not self._gjobs:
            raise GalaxyError("no job started in this session")
        st = [(j, (g.job(j) or {}).get("state", "?")) for j in self._gjobs]
        self.w_gout.value = "<small>" + "; ".join(f"job {html.escape(j[:8])}: <b>{html.escape(s)}</b>"
                                                  for j, s in st) + "</small>"
        self.w_gmsg.value = _ok("updated " + time.strftime("%H:%M:%S"))
        return dict(st)

    def _galaxy_fetch(self):
        g = self._need_galaxy()
        st = self._galaxy_status()
        if any(s not in ("ok", "error", "deleted", "failed") for s in st.values()):
            raise GalaxyError("the job is not finished yet")
        outs = []
        for j in self._gjobs:
            outs += [o["id"] for o in g.job_outputs(j) if o.get("id")]
        outs = outs or getattr(self, "_gouts", [])
        dest = os.path.join(self.work_dir, "galaxy_results", time.strftime("%Y%m%d_%H%M%S"))
        paths = []
        for k, i in enumerate(outs):
            if (g.dataset(i) or {}).get("state") != "ok":
                continue
            self.w_gmsg.value = _ok(f"downloading output {k + 1} of {len(outs)} …", None)
            paths.append(g.download(i, dest))
        if not paths:
            raise GalaxyError("the job has no outputs that could be fetched")
        if self.on_galaxy_results is not None:
            self.on_galaxy_results(paths)
        elif self.target is not None:
            self.target.upload([(p, os.path.basename(p)) for p in paths])
            self.w_gmsg.value = _ok(f"✔ {len(paths)} result file(s) stored in NOMAD: {html.escape(self.target.summary())}")
            return
        self.w_gmsg.value = _ok(f"✔ {len(paths)} result file(s) fetched")
        self.log("Galaxy results: " + json.dumps(paths))
