"""Small, read-only document excerpts. Never extract archives, run formulas or follow external links."""
from __future__ import annotations

import io
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib

OFFICE = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"}
MAX_BYTES = 24_000_000
MAX_XML = 12_000_000


def _text(node):
    return "".join(t.text or "" for t in node.iter() if t.tag.endswith("}t"))


def _column(address, default):
    match = re.match("[A-Z]{1,3}", address)
    if not match:
        return default
    number = 0
    for ch in match[0]:
        number = number * 26 + ord(ch) - 64
    return number - 1


class _Reader:
    def __init__(self, archive):
        self.archive = archive
        self.remaining = MAX_XML
        self.chars = 500_000
        self.rows = 1200
        self.cells = 20_000
        self.cut = False
        self.wide = False
        self.sections = []

    def xml(self, part):
        info = self.archive.getinfo(part)
        if info.file_size > self.remaining or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError
        data = self.archive.read(info)
        self.remaining -= len(data)
        # OOXML and OpenDocument need no DTD. Accept UTF-8 parts only.
        if b"\0" in data or b"<!DOCTYPE" in data or b"<!ENTITY" in data or data.count(b"<") > 500_000:
            raise ValueError
        return ET.fromstring(data.decode("utf-8-sig"))

    def section(self, title, rows, table=False):
        if len(self.sections) >= 50 or self.cut:
            self.cut = True
            return
        output = []
        for row in rows:
            if not self.rows or not self.chars or len(row) > self.cells:
                self.cut = True
                break
            self.rows -= 1
            self.cells -= len(row)
            line = []
            for value in row:
                line.append(value[:self.chars])
                self.chars -= len(line[-1])
                if len(line[-1]) < len(value):
                    self.cut = True
                    break
            output.append(line)
        if output:
            self.sections.append({"title": title[:200], "rows": output, "table": table})

    def parts(self, main, tag):
        folder, name = posixpath.split(main)
        links = self.xml(f"{folder}/_rels/{name}.rels")
        targets = {rel.get("Id"): rel.get("Target") for rel in links if rel.get("TargetMode") != "External"}
        for node in self.xml(main).iterfind(".//{*}" + tag):
            key = next((v for k, v in node.attrib.items() if k.endswith("}id")), None)
            target = targets.get(key)
            if not key or not target:
                continue
            part = posixpath.normpath(posixpath.join(folder, target)).lstrip("/")
            if part.startswith(folder + "/") and part.endswith(".xml"):
                yield node, part

    def sheet_rows(self, sheet, strings):
        for row in sheet.iterfind(".//{*}sheetData/{*}row"):
            line = []
            for cell in row.iterfind("{*}c"):
                col = _column(cell.get("r", ""), len(line))
                if col >= 100 or len(line) >= 100:
                    self.wide = True
                    break
                line.extend([""] * (col - len(line)))
                value = cell.findtext("{*}v") or ""
                if cell.get("t") == "s":
                    index = int(value)
                    value = strings[index] if 0 <= index < len(strings) else ""
                elif cell.get("t") == "inlineStr":
                    value = _text(cell)
                elif cell.get("t") == "b":
                    value = "TRUE" if value == "1" else "FALSE"
                line.append(value)
            if line:
                yield line

    def read(self, suffix):
        if suffix == ".docx":
            doc = self.xml("word/document.xml")
            self.section("", ([_text(p)] for p in doc.iterfind(".//{*}p")))
        elif suffix == ".xlsx":
            shared = "xl/sharedStrings.xml"
            strings = ([_text(s) for s in self.xml(shared).iterfind("{*}si")]
                       if shared in self.archive.namelist() else [])
            for sheet, name in self.parts("xl/workbook.xml", "sheet"):
                if sheet.get("state", "visible") != "visible":
                    continue
                self.section(sheet.get("name", ""), self.sheet_rows(self.xml(name), strings), True)
                if self.cut:
                    break
        elif suffix == ".pptx":
            for n, (_, name) in enumerate(self.parts("ppt/presentation.xml", "sldId"), 1):
                slide = self.xml(name)
                self.section(f"Slide {n}", ([_text(p)] for p in slide.iterfind(".//{*}p")))
                if self.cut:
                    break
        else:
            doc = self.xml("content.xml")
            self.section("", (["".join(p.itertext())] for p in doc.iter() if p.tag.endswith(("}p", "}h"))))
        if not any(cell.strip() for s in self.sections for row in s["rows"] for cell in row):
            raise ValueError
        return {"kind": "office", "sections": self.sections, "cut": self.cut or self.wide}


def preview(data: bytes, suffix: str) -> dict:
    if suffix not in OFFICE or len(data) > MAX_BYTES:
        raise ValueError
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if len(archive.infolist()) > 10000:
                raise ValueError
            return _Reader(archive).read(suffix)
    except (zipfile.BadZipFile, OSError, KeyError, RuntimeError, EOFError, zlib.error, ET.ParseError):
        raise ValueError("No readable document preview.") from None
