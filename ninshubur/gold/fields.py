# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The fields a blind check asks about, per source: only what the record's page shows a reader, never a person field.

Each source's API gives some values as codes where its page shows words (TED's buyer country ``POL``, page "Poland"). The
sample stores the page's wording in ``api`` (the code kept beside it as ``<field>_code``), using the tables below, so the
comparison is between like and like. A wrong table entry shows up as a disagreement in ``gold check``, never silently.

A hint's quoted names are also the labels ``extract.labels_of`` looks for on the page: quote only the page's own label for
that field, and write any other name on the page (a section, a nearby row) without quotes.
"""
from __future__ import annotations

from .audit import Field

NAMES = {"arxiv": "arXiv", "ted": "TED (EU tenders)", "ashby": "Ashby job board", "greenhouse": "Greenhouse job board"}

FIELDS: dict[str, tuple[Field, ...]] = {   # each source's boxes in the order its page shows them, top to bottom
    "arxiv": (
        Field("primary_category", "Primary subject code",
              "In the Subjects line, the code in brackets after the first subject (lower-case letters, a dot, a short tag)."),
        Field("journal_ref", "Journal reference",
              "Under the abstract, \"Journal reference:\". Tick \"Not on the page\" if there's none."),
        Field("doi", "DOI", "\"Related DOI:\" under the abstract, without https://doi.org/. Not the 10.48550/arXiv. DOI in the Cite "
              "as rows, which every paper has. Tick \"Not on the page\" if there's no Related DOI."),
        Field("submitted", "First version submitted on", "Submission history, the [v1] line: the date only.", "date"),
        Field("versions", "Number of versions", "Submission history: the highest [vN].", "number"),
    ),
    "ted": (
        Field("procedure_type", "Type of procedure", "Section 2.1 (Procedure), \"Type of procedure\", just above 2.1.1."),
        Field("contract_nature", "Main nature of the contract", "Section 2.1.1, e.g. Supplies, Services, Works.",
              "choice", ("Supplies", "Services", "Works")),
        Field("main_cpv", "Main classification (CPV) code", "Section 2.1.1, \"Main classification (cpv)\": the 8 digits.",
              "number"),
        Field("deadline", "Deadline for receipt of tenders", "Section 5.1.12 (first lot): the date only.", "date"),
        Field("buyer_country", "Buyer's country",
              "Section 8 Organisations: the organisation whose roles include Buyer, its \"Country\", in words. "
              "Not the Country under 2.1.2 Place of performance."),
        Field("publication_date", "Publication date", "Near the end: \"Notice publication number … Publication date\".",
              "date"),
    ),
    "ashby": (
        Field("location", "Location", "In the panel beside or above the description. Several places: separate with |.",
              "list"),
        Field("employment_type", "Employment type", "\"Employment Type\", e.g. Full time.",
              "choice", ("Full time", "Part time", "Contract", "Intern", "Temporary")),
        Field("workplace", "Location type", "\"Location Type\": Remote, Hybrid or On-site.",
              "choice", ("Remote", "Hybrid", "On-site")),
        Field("department", "Department", "\"Department\" in the same panel. If the row gives two names, the first one: "
              "the department, not the team under it."),
    ),
    "greenhouse": (
        Field("location", "Location", "Under the job title. Several places: separate with |.", "list"),
    ),
}

# TED codes as the English notice page writes them. Countries: ISO 3166-1 alpha-3, European and neighbouring states.
TED_COUNTRY = {
    "AUT": "Austria", "BEL": "Belgium", "BGR": "Bulgaria", "HRV": "Croatia", "CYP": "Cyprus", "CZE": "Czechia",
    "DNK": "Denmark", "EST": "Estonia", "FIN": "Finland", "FRA": "France", "DEU": "Germany", "GRC": "Greece",
    "HUN": "Hungary", "IRL": "Ireland", "ITA": "Italy", "LVA": "Latvia", "LTU": "Lithuania", "LUX": "Luxembourg",
    "MLT": "Malta", "NLD": "Netherlands", "POL": "Poland", "PRT": "Portugal", "ROU": "Romania", "SVK": "Slovakia",
    "SVN": "Slovenia", "ESP": "Spain", "SWE": "Sweden", "NOR": "Norway", "ISL": "Iceland", "LIE": "Liechtenstein",
    "CHE": "Switzerland", "GBR": "United Kingdom", "MKD": "North Macedonia", "SRB": "Serbia", "MNE": "Montenegro",
    "ALB": "Albania", "BIH": "Bosnia and Herzegovina", "MDA": "Moldova", "UKR": "Ukraine", "GEO": "Georgia",
    "TUR": "Türkiye",
}
TED_PROCEDURE = {
    "open": "Open", "restricted": "Restricted", "comp-dial": "Competitive dialogue", "innovation": "Innovation partnership",
    "neg-w-call": "Competitive procedure with negotiation", "neg-wo-call": "Negotiated without prior call for competition",
    "oth-single": "Other single stage procedure", "oth-mult": "Other multiple stage procedure",
}
ASHBY_EMPLOYMENT = {"FullTime": "Full time", "PartTime": "Part time", "Contract": "Contract", "Intern": "Intern",
                    "Temporary": "Temporary"}
ASHBY_WORKPLACE = {"Remote": "Remote", "Hybrid": "Hybrid", "OnSite": "On-site"}
