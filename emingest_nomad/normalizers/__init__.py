# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Christoph T. Koch
"""Normalizer ``emingest_nomad.normalizers:nxem_authors``: the users of an NXem file (``/ENTRY/userID``) become
authors of its NOMAD entry (see :mod:`emingest_nomad.authors`)."""
from nomad.config.models.plugins import NormalizerEntryPoint


class NXemAuthorsEntryPoint(NormalizerEntryPoint):
    def load(self):
        from .authors_normalizer import NXemAuthorsNormalizer
        return NXemAuthorsNormalizer(**self.model_dump())


nxem_authors = NXemAuthorsEntryPoint(
    name="NXem authors (emingest)",
    description="Makes the users of NXem files (NeXus /ENTRY/userID) authors of their entries: people registered in "
                "this NOMAD are linked to their account, everybody else is listed with name and affiliation.",
)
