# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""See :mod:`emingest_nomad.normalizers`."""
from nomad.normalizing import Normalizer

from ..authors import nxem_people, set_entry_authors

SUFFIXES = (".nxs", ".nxs.h5", ".nx5", ".nexus")


def _definition(g):
    try:
        v = g["definition"][()]
    except Exception:  # noqa: BLE001
        return ""
    if hasattr(v, "tolist"):
        v = v.tolist()
    return v.decode() if hasattr(v, "decode") else str(v)


class NXemAuthorsNormalizer(Normalizer):
    domain = None
    normalizer_level = 10

    def __init__(self, **kwargs):
        super().__init__()

    def normalize(self, archive, logger=None):
        super().normalize(archive, logger)
        md = getattr(archive, "metadata", None)
        main = getattr(md, "mainfile", "") or ""
        if not main.lower().endswith(SUFFIXES) or archive.m_context is None:
            return
        try:
            import h5py
            with archive.m_context.raw_file(main, "rb") as f, h5py.File(f, "r") as h5:
                if not any(_definition(g) == "NXem" for g in h5.values()):
                    return
                people = nxem_people(h5)
        except Exception as e:  # noqa: BLE001
            self.logger.warning("emingest: users of the NXem file not read", exc_info=e)
            return
        if people:
            authors = set_entry_authors(archive, people, logger=self.logger)
            self.logger.info("emingest: authors of the NXem entry", n_authors=len(authors))
