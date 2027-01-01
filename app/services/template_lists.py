"""The lists of EFRAG's VS Digital Template: countries, sector codes, types of waste.

The converter refuses a cell whose text is not on the template's own list, so the forms check what people type
against the same lists. Everything is read from the template that ships with the app.
"""
from __future__ import annotations

import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from functools import cache
from pathlib import Path

TEMPLATE_VERSION = "2.0.1"
TEMPLATE = Path(__file__).resolve().parent.parent / "data" / "efrag" / f"VS-Digital-Template-{TEMPLATE_VERSION}.xlsx"

NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}

class TemplateError(Exception):
    pass


CELL = re.compile(r"^([A-Z]{1,3})(\d+)$")


def split_ref(ref: str) -> tuple[str, int]:
    match = CELL.match(ref)
    if match is None:
        raise TemplateError(f"not a cell reference: {ref}")
    return match.group(1), int(match.group(2))


def workbook_maps(archive: zipfile.ZipFile) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """Sheet name -> part path, and workbook-scoped named range -> (sheet, 'A1' or 'A1:A9')."""
    workbook = ET.fromstring(archive.read("xl/workbook.xml"))
    rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    targets = {r.get("Id"): r.get("Target") for r in rels.findall("rel:Relationship", NS)}
    sheets = {}
    for sheet in workbook.find("m:sheets", NS):
        target = targets[sheet.get(f"{{{NS['r']}}}id")].lstrip("/")
        sheets[sheet.get("name")] = target if target.startswith("xl/") else f"xl/{target}"
    names: dict[str, tuple[str, str]] = {}
    defined = workbook.find("m:definedNames", NS)
    for name in defined if defined is not None else []:
        if name.get("localSheetId") is not None:
            continue
        match = re.fullmatch(r"'?(.+?)'?!(\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?)", (name.text or "").strip())
        if match:
            names[name.get("name")] = (match.group(1).replace("''", "'"), match.group(2).replace("$", ""))
    return sheets, names


def read_cells(archive: zipfile.ZipFile, part: str) -> dict[str, str]:
    """Cell reference -> stored value of one sheet; for a formula, the result it had when the file was saved."""
    main = f"{{{NS['m']}}}"
    shared = []
    if "xl/sharedStrings.xml" in archive.namelist():
        shared = ["".join(t.text or "" for t in item.iter(f"{main}t")) for item in ET.fromstring(archive.read("xl/sharedStrings.xml"))]
    cells = {}
    for cell in ET.fromstring(archive.read(part)).iter(f"{main}c"):
        value = cell.find("m:v", NS)
        if value is not None and value.text:
            cells[cell.get("r", "")] = shared[int(value.text)] if cell.get("t") == "s" else value.text
    return cells


@cache
def enumeration(name: str, template: Path = TEMPLATE) -> tuple[str, ...]:
    """The values of one of the template's lists. A cell outside its list is an error for the converter."""
    with zipfile.ZipFile(template) as archive:
        sheets, names = workbook_maps(archive)
        sheet, ref = names[name]
        (column, top), (_, bottom) = (split_ref(part) for part in ref.split(":"))
        cells = read_cells(archive, sheets[sheet])
    return tuple(cells[f"{column}{row}"] for row in range(top, bottom + 1) if f"{column}{row}" in cells)


def plain(text: str) -> str:
    letters = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return " ".join(re.findall(r"[a-z0-9]+", letters))


# What people type, against the template's own spelling: 'Netherlands (Kingdom of the)'.
_COUNTRY_ALIASES = {
    "nederland": "netherlands", "nl": "netherlands", "holland": "netherlands", "the netherlands": "netherlands", "belgie": "belgium", "be": "belgium",
    "duitsland": "germany", "deutschland": "germany", "de": "germany", "frankrijk": "france", "fr": "france", "luxemburg": "luxembourg",
    "czech republic": "czechia", "uk": "united kingdom of great britain and northern ireland", "united kingdom": "united kingdom of great britain and northern ireland",
}


@cache
def country(raw: str) -> str | None:
    wanted = _COUNTRY_ALIASES.get(plain(raw), plain(raw))
    for name in enumeration("enum_ListCountriesName"):
        if wanted in (plain(name), plain(name.split("(")[0])):
            return name
    return None


@cache
def pollutant(raw: str) -> str | None:
    """'ammonia' or 'NH3' -> the template's 'Ammonia (NH3)'. None for a pollutant that is not on the European list."""
    for name in enumeration("enum_ListPollutants"):
        if name != "Other pollutant" and plain(raw) and plain(raw) in (plain(name), plain(name.split("(")[0]), *(plain(part) for part in re.findall(r"\(([^()]*)\)", name))):
            return name
    return None


@cache
def nace(raw: str) -> tuple[list[str], list[str]]:
    """(the template's names for the sector codes in a text, codes it does not know).

    Reads 'C10.71', '10.71 and 47.24' and a Dutch SBI code such as '10711', whose first four digits are the
    NACE class. Only four-digit classes count: the template refuses broader categories.
    """
    listed = {m.group(2): (m.group(1), name) for name in enumeration("enum_ListNACETechnicalName") if (m := re.match(r"NACE ([A-Z]) - (\d\d\.\d\d) ", name))}
    found, unknown = [], []
    for letter, digits in re.findall(r"\b([A-Za-z]?)[\s.]?(\d{2}\.?\d{0,3})(?![\d])", raw):
        plain = digits.replace(".", "")
        section, name = listed.get(f"{plain[:2]}.{plain[2:4]}", ("", ""))
        if name and (not letter or letter.upper() == section):
            found += [name] if name not in found else []
        else:
            unknown.append(letter + digits)
    return found, unknown


@cache
def wastes() -> dict[str, tuple[str, bool]]:
    """The European List of Waste: '20 01 08' -> (the template's name, hazardous or not). Only six-digit types."""
    found = {}
    for name in enumeration("enum_ListTypeOfWastes"):
        if match := re.match(r"\s*(\d\d)\s(\d\d)\s(\d\d) - (Non-Hazardous|Hazardous) - ", name):
            found[" ".join(match.groups()[:3])] = (name, match.group(4) == "Hazardous")
    return found


def waste(raw: str) -> str | None:
    """'200108', '20.01.08' or a line picked from the list -> '20 01 08', if that type exists."""
    match = re.match(r"\s*(\d\d)[\s.]?(\d\d)[\s.]?(\d\d)(?!\d)", raw)
    code = " ".join(match.groups()) if match else ""
    return code if code in wastes() else None


def waste_name(code: str) -> str:
    """'20 01 08' -> 'Biodegradable kitchen and canteen waste'."""
    name, _ = wastes().get(code, ("", False))
    return re.sub(r"\s+", " ", name.split(" - ", 2)[-1]).strip()
