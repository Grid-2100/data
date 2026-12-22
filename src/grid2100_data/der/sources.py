"""Discover editions from provider catalogues. Keep public URLs and provider IDs."""

import hashlib
import html
import json
import re
from pathlib import PurePosixPath
from urllib.parse import urljoin, urlsplit

from ..power.common import require

ODS = {
    "northernpowergrid": [
        "ecr_manual_combine_test",
        "embedded-capacity-register",
        "embedded-capacity-register-part-2",
    ],
    "ukpowernetworks": [
        "ukpn-embedded-capacity-register",
        "ukpn-embedded-capacity-register-1-under-1mw",
        "ukpn-low-carbon-technologies-lsoa",
    ],
    "spenergynetworks": [
        "embedded-capacity-register",
        "embedded-capacity-register-50kv-1mw",
    ],
    "electricitynorthwest": [
        "enwl-embedded-capacity-register-2-1mw-and-above",
        "enwl-embedded-capacity-register-1-under-1mw",
        "enwl-embedded-capacity-register-3-dsr",
        "mcs-lct-per-enwl-substation",
    ],
}
GOV = "https://www.gov.uk/government/"
PAGES = {
    "repd": ("publications/renewable-energy-planning-database-quarterly-extract", r"repd.*\.csv"),
    "regional": ("statistics/regional-renewable-statistics", r".*\.xlsx"),
    "solar": ("statistics/energy-trends-section-6-renewables", r"et_6\.3.*\.xlsx"),
    "dukes": (
        "statistics/electricity-chapter-5-digest-of-united-kingdom-energy-statistics-dukes",
        r"dukes_5\.1[126]\.xlsx",
    ),
    "heat-pumps": ("collections/heat-pump-deployment-statistics", r".*\.xlsx"),
}
OFGEM = "https://www.ofgem.gov.uk"
RER = "https://rer.ofgem.gov.uk/Reports/Dashboard"
OSM = "https://download.geofabrik.de/europe/great-britain/"
PV = "https://api.pvlive.uk/capacity/"
CKAN = {
    "ssen": "https://data-api.ssen.co.uk/api/3/action/package_show?id=embedded_capacity_register",
    "nged": "https://connecteddata.nationalgrid.co.uk/api/3/action/package_show?id=embedded-capacity-register",
    "neso": "https://api.neso.energy/api/3/action/package_show?id=transmission-entry-capacity-tec-register",
}
OGL = "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
LICENCES = {
    "ssen": "https://creativecommons.org/licenses/by/4.0/",
    "desnz": OGL,
    "fit": "https://www.ofgem.gov.uk/c-ofgem-2026",
    "stations": "https://rer.ofgem.gov.uk/Home/TermsAndConditions",
    "nged": "https://www.nationalgrid.co.uk/open-data-licence",
    "neso": "https://www.neso.energy/data-portal/neso-open-licence",
    "pvlive": "Unverified for capacity files",
    "geofabrik": "https://www.openstreetmap.org/copyright",
}


def links(page, base):
    return sorted(
        {
            urljoin(base, html.unescape(h))
            for h in re.findall(r"""(?i)\bhref=["']([^"']+)["']""", page)
        }
    )


def station_url(page, scheme):
    for row in re.findall(r"<tr\b.*?</tr>", page, re.S):
        if f"Accredited Stations ({scheme})" in row:
            for url in links(row, RER):
                if url.startswith(
                    "https://ofgemcloud.sharepoint.com/:x:/s/RERExternalReportsLive/"
                ) and url.endswith("?download=1"):
                    return url
    raise ValueError("Missing public station download")


def fit_pages(fetch):
    """The Ofgem installation reports landing page does not enumerate all editions."""
    sitemap = OFGEM + "/sitemap.xml"
    parts = re.findall(
        r"<loc>(https://www\.ofgem\.gov\.uk/sitemap\.xml\?page=\d+)</loc>", fetch(sitemap)
    )
    require(1 <= len(parts) <= 40, "Unexpected sitemap size")
    pages = set()
    for part in parts:
        pages.update(
            re.findall(
                r"<loc>(https://www\.ofgem\.gov\.uk/(?:data|transparency-document|publications)/feed-(?:in-)?tariff-installation-report-[a-z0-9-]+)</loc>",
                fetch(part),
            )
        )
    require(len(pages) >= 50, "Incomplete FiT index")
    return pages


def series_ids():
    for provider, sets in ODS.items():
        for dataset in sets:
            yield provider + "/" + dataset
    yield from CKAN
    for product in PAGES:
        yield "desnz/" + product
    yield "pvlive"
    yield "fit"
    yield "stations"
    yield "geofabrik"


def discover(series, period, fetch):
    """Yield independent raw files. Each change in provider edition gets a new task."""
    provider, _, product = series.partition("/")
    if provider in ODS:
        url = f"https://{provider}.opendatasoft.com/api/explore/v2.1/catalog/datasets/{product}"
        doc = json.loads(fetch(url))
        info = doc["metas"]["default"]
        require(
            doc["dataset_id"] == product and info["records_count"] > 0, "Empty or mismatched portal"
        )
        yield dict(
            series=series,
            index=url,
            url=url + "/exports/csv?use_labels=false",
            edition=info["data_processed"],
            rows=info["records_count"],
            licence=info.get("license_url") or info["license"],
            filename="register.csv",
        )
        return

    def file(index, url, edition, **extra):
        name = PurePosixPath(urlsplit(url).path).name
        require(re.fullmatch(r"[\w.()%+-]{1,185}", name), "Unexpected file name")
        return dict(
            series=series,
            index=index,
            url=url,
            edition=edition,
            filename=name,
            licence=LICENCES[provider],
            **extra,
        )

    if provider in CKAN:
        index = CKAN[provider]
        for row in json.loads(fetch(index))["result"]["resources"]:
            url = row["url"]
            if provider == "ssen" and "latest" in row["name"].lower():
                continue
            if url.lower().endswith(".xlsx" if provider == "ssen" else ".csv"):
                require(
                    url.startswith(index.split("/api/")[0] + "/dataset/"), "Unexpected CKAN origin"
                )
                yield file(index, url, row.get("last_modified") or row["metadata_modified"])
    elif provider == "desnz":
        if product == "heat-pumps":
            page = GOV + PAGES[product][0]
            indexes = [
                link
                for link in links(fetch(page), page)
                if link.startswith(GOV + "statistics/heat-pump-deployment-statistics-")
            ]
            pattern = PAGES[product][1]
        else:
            path, pattern = PAGES[product]
            indexes = [GOV + path]
        for index in indexes:
            for url in links(fetch(index), index):
                if url.startswith(
                    "https://assets.publishing.service.gov.uk/media/"
                ) and re.fullmatch(pattern, url.split("/")[-1], re.I):
                    yield file(index, url, url.split("/")[-2])
    elif provider == "pvlive":
        for edition, items in json.loads(fetch(PV)).items():
            for name, url in items.items():
                require(
                    re.fullmatch(r"\d{8}", edition)
                    and re.fullmatch(r"[\w-]+\.csv\.gz", name)
                    and url
                    == "https://storage.googleapis.com/sheffieldsolarcapacity/"
                    + edition
                    + "/"
                    + name,
                    "Unexpected Sheffield object",
                )
                yield file(PV, url, edition)
    elif provider == "stations":
        # Share links can change. Resolve them in memory at transfer time only.
        for scheme in ["RO", "REGO"]:
            yield dict(
                series=series,
                index=RER,
                url=RER,
                scheme=scheme,
                edition=period,
                filename=f"{scheme}.csv",
                licence=LICENCES[provider],
            )
    elif provider == "fit":
        page = OFGEM + "/" + product
        require(
            re.fullmatch(
                r"(?:data|transparency-document|publications)/feed-(?:in-)?tariff-installation-report-[a-z0-9-]+",
                product,
            ),
            "Unexpected report",
        )
        for url in links(fetch(page), page):
            if url.startswith(OFGEM + "/sites/default/files/") and url.lower().endswith(
                (".xls", ".xlsx", ".csv", ".zip")
            ):
                yield file(page, url, product.split("/")[-1])
    elif provider == "geofabrik":
        page = OSM.rstrip("/") + ".html"
        url = max(
            link
            for link in links(fetch(page), page)
            if link.startswith(OSM)
            and re.fullmatch(r"great-britain-\d{6}\.osm\.pbf", link.split("/")[-1])
        )
        checksum = fetch(url + ".md5").split()[0]
        require(re.fullmatch("[0-9a-f]{32}", checksum), "Invalid PBF checksum")
        yield file(page, url, url.split("-")[-1][:6], md5=checksum)


def source_key(spec):
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
