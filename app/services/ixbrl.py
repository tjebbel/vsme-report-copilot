"""Inline XBRL: hand the filled EFRAG template to EFRAG's own converter and return a report package.

A bank or a customer can read Inline XBRL in a browser, and software can read every figure in it. EFRAG
publishes the converter as open source (MIT). It pulls in Arelle, the XBRL validator, and is far heavier
than this app, so it is not a dependency: it lives in its own folder with its own virtual environment, and
runs as a separate process without this app's keys. Without it the button does not appear.

    git clone https://github.com/EFRAG-EU/Digital-Template-to-XBRL-Converter.git converter
    python -m venv converter/.venv && converter/.venv/bin/pip install ./converter
    IXBRL_CONVERTER=converter        # in .env

Two steps. LibreOffice recalculates the workbook first, because the converter reads the results of formulas
(the reporting period, totals) and a file that was written without Excel does not hold them yet. Then the
converter maps each named range to its XBRL element, writes the report and validates it.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import zipfile
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .efrag_template import GENERAL, read_cells, set_cell, unfinished_sections, workbook_maps

_one_at_a_time = threading.Semaphore(1)  # each run takes a processor and about a gigabyte of memory

_RECALCULATE = (
    '<?xml version="1.0" encoding="UTF-8"?><oor:items xmlns:oor="http://openoffice.org/2001/registry">'
    '<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="OOXMLRecalcMode" oor:op="fuse">'
    "<value>0</value></prop></item></oor:items>"
)


class ConversionFailed(Exception):
    """The report could not be converted; the text says why, for the user."""


@dataclass
class Converted:
    package: bytes  # an XBRL report package (.zip) with the Inline XBRL report
    html: bytes
    valid: bool = False  # EFRAG's converter ran the XBRL validator, and it found no errors
    problems: list[str] = field(default_factory=list)  # errors and warnings of the converter and the validator
    unfinished: list[str] = field(default_factory=list)  # sections the template marks as incomplete


@dataclass(frozen=True)
class Converter:
    folder: Path
    python: Path
    soffice: str

    @classmethod
    def from_env(cls) -> Converter | None:
        folder = os.environ.get("IXBRL_CONVERTER", "").strip()
        soffice = os.environ.get("SOFFICE", "").strip() or shutil.which("soffice") or shutil.which("libreoffice")
        if not folder or not soffice:
            return None
        root = Path(folder).expanduser().resolve()
        python = Path(os.environ.get("IXBRL_PYTHON", "").strip() or root / ".venv" / "bin" / "python").expanduser()
        return cls(root, python, soffice) if (root / "scripts" / "parse-and-ixbrl.py").is_file() and python.exists() else None


def _environment(home: Path) -> dict[str, str]:
    """Nothing of this app's environment goes along: no API keys, no database address."""
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TZ", "SYSTEMROOT")}
    return keep | {"HOME": str(home), "TMPDIR": str(home), "PYTHONUTF8": "1", "NO_COLOR": "1", "COLUMNS": "400"}


def recalculate(xlsx: bytes, soffice: str, folder: Path, timeout: float = 180) -> Path:
    """Open and save the workbook in LibreOffice, so that every formula holds its result."""
    source = folder / "report.xlsx"
    source.write_bytes(xlsx)
    profile = folder / "profile" / "user"
    profile.mkdir(parents=True)
    (profile / "registrymodifications.xcu").write_text(_RECALCULATE)
    out = folder / "calculated"
    try:
        subprocess.run(
            [soffice, f"-env:UserInstallation=file://{folder / 'profile'}", "--headless", "--calc", "--convert-to", "xlsx", "--outdir", str(out), str(source)],
            check=True, capture_output=True, timeout=timeout, env=_environment(folder),
        )
    except (subprocess.SubprocessError, OSError) as exc:
        raise ConversionFailed("The workbook could not be recalculated.") from exc
    result = out / "report.xlsx"
    if not result.exists():
        raise ConversionFailed("The workbook could not be recalculated.")
    _without_xlookup(result)
    return result


def _without_xlookup(workbook: Path) -> None:
    """Two lists in the template use XLOOKUP, which LibreOffice has only since version 24.8. An older one leaves
    '#NAME?' there, which the converter reports as an error. Fill in what the formulas would have found."""
    with zipfile.ZipFile(workbook) as archive:
        sheets, _ = workbook_maps(archive)
        general, technical = sheets[GENERAL], sheets["Technical Sheet"]
        if read_cells(archive, general).get("E128") != "#NAME?":
            return
        contents = read_cells(archive, sheets["Table of Contents & Validation"])
        ticked = [contents[f"B{row}"] for row in range(5, 66) if contents.get(f"D{row}", "").upper() in ("1", "TRUE")] or ["None"]
        xml = {name: archive.read(name).decode("utf-8") for name in (general, technical)}
        for n, row in enumerate(range(127, 173)):  # the sections left out as confidential
            xml[general] = set_cell(xml[general], f"E{row}", ticked[n] if n < len(ticked) else None, replace_formula=True)
        for row in range(281, 330):  # texts that come from a separate Word file; this app never has those
            xml[technical] = set_cell(xml[technical], f"B{row}", None, replace_formula=True)
        files = [(item, xml[item.filename].encode("utf-8") if item.filename in xml else archive.read(item.filename)) for item in archive.infolist()]
    with zipfile.ZipFile(workbook, "w", zipfile.ZIP_DEFLATED) as copy:
        for item, data in files:
            copy.writestr(item, data)


def convert(converter: Converter, xlsx: bytes, prior: bytes | None = None, timeout: float = 240) -> Converted:
    """`prior` is last year's workbook; its figures become the comparatives in the report."""
    if not _one_at_a_time.acquire(timeout=5):
        raise ConversionFailed("Another report is being converted. Try again in a minute.")
    try:
        with tempfile.TemporaryDirectory(prefix="ixbrl_") as tmp:
            folder = Path(tmp).resolve()
            workbook = recalculate(xlsx, converter.soffice, folder)
            comparatives = []
            if prior is not None:
                (folder / "prior").mkdir()
                comparatives = ["--prior", str(recalculate(prior, converter.soffice, folder / "prior"))]
            out = folder / "out"
            out.mkdir()
            try:
                run = subprocess.run(
                    [str(converter.python), str(converter.folder / "scripts" / "parse-and-ixbrl.py"), str(workbook), str(out), *comparatives],
                    capture_output=True, text=True, timeout=timeout, cwd=converter.folder, env=_environment(folder),
                )
            except (subprocess.SubprocessError, OSError) as exc:
                raise ConversionFailed("The converter did not finish.") from exc
            packages, pages = sorted(out.rglob("*.zip")), sorted(out.rglob("*.*html"))
            errors, problems, validated = messages(run.stdout)
            if not packages or not pages:
                raise ConversionFailed("The converter made no report." + (f" It said: {problems[0]}" if problems else ""))
            package = packages[0].read_bytes()
            if zipfile.ZipFile(io.BytesIO(package)).testzip() is not None:
                raise ConversionFailed("The converter made a damaged package.")
            return Converted(package, pages[0].read_bytes(), validated and not errors, problems, unfinished_sections(workbook))
    finally:
        _one_at_a_time.release()


class Conversions:
    """The last few results by content, so that looking at a report and downloading it is one conversion."""

    def __init__(self, keep: int = 20):
        self._keep, self._done, self._lock = keep, OrderedDict(), threading.Lock()

    def get(self, converter: Converter, xlsx: bytes, key: str, prior: bytes | None = None) -> Converted:
        with self._lock:
            if key in self._done:
                self._done.move_to_end(key)
                return self._done[key]
        result = convert(converter, xlsx, prior)
        with self._lock:
            self._done[key] = result
            while len(self._done) > self._keep:
                self._done.popitem(last=False)
        return result


def key_for(cells: Mapping[str, object], prior: Mapping[str, object] | None = None) -> str:
    return hashlib.sha256(json.dumps([sorted(cells.items()), sorted((prior or {}).items())], default=str).encode()).hexdigest()


_LINE = re.compile(r"^\W*(Error|Warning|Info)\s*:\s*([\w ]+?)\s*:\s*(.+)$")


def messages(output: str) -> tuple[int, list[str], bool]:
    """(number of errors, errors and warnings as text, whether the XBRL validator ran) from the converter's report."""
    errors, problems, validated = 0, [], False
    for line in output.splitlines():
        match = _LINE.match(re.sub(r"\x1b\[[0-9;]*m", "", line).strip())
        if not match:
            continue
        severity, source, text = match.group(1), match.group(2), " ".join(match.group(3).split())
        validated |= source == "XBRL Validation" and text.startswith("Validated")
        errors += severity == "Error"
        if severity != "Info" and text not in problems:
            problems.append(text[:400])
    return errors, problems, validated
