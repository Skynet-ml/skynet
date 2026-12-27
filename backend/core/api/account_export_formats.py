"""Render the account export bundle in the file formats the app's table exports offer.

The bundle from :func:`core.api.account_data_service.export_account` is one
nested JSON document. JSON and Pickle carry it whole. The tabular formats
(CSV, Excel, Parquet, Feather) need flat tables, so :func:`bundle_tables`
splits it: every list section becomes a table with one row per item, every
object section becomes a one-row table, and lists of objects nested inside a
row (an agent conversation's messages, the billing ledger) become their own
table linked back by ``parent_id``. Any other nested value is written as a
JSON string in its cell.

CSV, Parquet and Feather ship as a ZIP with one file per table; Excel ships as
one workbook with one sheet per table. Everything is built with the standard
library and pyarrow, so no extra dependency is needed.

An account can hold 10 GB of skill files, so each format is made in parts, with
the files of one skill in memory at a time (SKY-1753). An error between two
parts ends the write, so no incomplete file is saved.
"""

from __future__ import annotations

import base64
import csv
import functools
import io
import itertools
import json
import pickle
import re
import time
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any, Literal
from xml.sax.saxutils import escape

import pyarrow as pa
import pyarrow.parquet as pq

ExportFormat = Literal["json", "csv", "xlsx", "parquet", "feather", "pkl"]

EXPORT_FORMATS: tuple[ExportFormat, ...] = ("json", "csv", "xlsx", "parquet", "feather", "pkl")

FILE_STEM = "skynet-account-export"

# Excel refuses to open a workbook with a longer cell, so longer text is cut and marked.
_XLSX_CELL_LIMIT = 32767
_XLSX_TRUNCATED = "…[truncated, see the JSON export]"
# The most rows that Excel opens, and a size below the 2 GiB that a ZIP member can have without ZIP64.
_XLSX_ROW_LIMIT = 1_048_576
_XLSX_SHEET_BYTES = 2_000_000_000
# Excel and other readers take ``_x0041_`` for the escape of one character.
_XLSX_ESCAPE = re.compile("_[xX][0-9A-Fa-f]{4}_")
_XML_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")

# The writer of the object store holds a part at a time, and a build can stop between two parts.
_PART_BYTES = 64 * 1024

Cell = str | int | float | bool | None


@dataclass(frozen=True)
class StreamedSkills:
    """The skills of the bundle, whose files stay in the store until their turn.

    Attributes:
        rows: Each skill in its export form, with an empty ``files``.
        files: Reads the files of the skill at an index of ``rows``.
    """

    rows: list[dict[str, Any]]
    files: Callable[[int], list[dict[str, str]]]

    def __iter__(self) -> Iterator[dict[str, Any]]:
        """Yield each skill with its files.

        Yields:
            The skill.
        """
        for index, row in enumerate(self.rows):
            yield {**row, "files": self.files(index)}

    def file_rows(self) -> Iterator[list[dict[str, Cell]]]:
        """Yield the rows of the files table, one skill at a time.

        Yields:
            The rows of a skill that has files.
        """
        for index in range(len(self.rows)):
            if files := self.files(index):
                yield [
                    {"parent_id": index, "path": file["path"], "text": file.get("text"), "base64": file.get("base64")}
                    for file in files
                ]


@dataclass(frozen=True)
class RenderedExport:
    """A rendered export file ready to save.

    Attributes:
        content: The file bytes, in small parts.
        media_type: The response content type.
        filename: The download filename, extension included.
    """

    content: Iterator[bytes]
    media_type: str
    filename: str


@dataclass(frozen=True)
class ExportTable:
    """One flat table cut from the bundle.

    Attributes:
        name: Table name, used for the file or sheet name.
        columns: Column order, in first-seen order across rows.
        rows: One dict per row, keyed by column.
        streamed: Gives the rows in parts, for a table that is too large for ``rows``.
    """

    name: str
    columns: list[str]
    rows: list[dict[str, Cell]]
    streamed: Callable[[], Iterator[list[dict[str, Cell]]]] | None = None

    def parts(self) -> Iterable[list[dict[str, Cell]]]:
        """Return the rows in the parts that a writer takes.

        Returns:
            All rows as one part, or the parts of ``streamed``.
        """
        return [self.rows] if self.streamed is None else self.streamed()


def _is_row_list(value: Any) -> bool:
    """Return whether ``value`` is a non-empty list made only of dicts.

    Args:
        value: Any bundle value.

    Returns:
        True when the value can become a child table.
    """
    return isinstance(value, list) and bool(value) and all(isinstance(item, dict) for item in value)


def _cell(value: Any) -> Cell:
    """Reduce a bundle value to a flat cell, writing nested values as JSON.

    Args:
        value: Any JSON-safe bundle value.

    Returns:
        A primitive cell value.
    """
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _table(name: str, rows: list[dict[str, Cell]]) -> ExportTable:
    """Build a table whose columns are the union of its rows' keys.

    Args:
        name: Table name.
        rows: Flat rows.

    Returns:
        The table, with every row holding every column.
    """
    columns: list[str] = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    return ExportTable(name=name, columns=columns, rows=[{col: row.get(col) for col in columns} for row in rows])


def _flatten_rows(name: str, items: list[dict[str, Any]], tables: list[ExportTable]) -> None:
    """Add a table for ``items`` and a child table for each nested list of objects.

    Args:
        name: Table name for the items.
        items: The section's rows.
        tables: Output list the tables are appended to.
    """
    rows: list[dict[str, Cell]] = []
    children: dict[str, list[dict[str, Cell]]] = {}
    for index, item in enumerate(items):
        row: dict[str, Cell] = {}
        parent_id = item.get("id", index)
        for key, value in item.items():
            if _is_row_list(value):
                children.setdefault(key, []).extend(
                    {"parent_id": _cell(parent_id), **{k: _cell(v) for k, v in child.items()}} for child in value
                )
            else:
                row[key] = _cell(value)
        rows.append(row)
    tables.append(_table(name, rows))
    tables.extend(_table(f"{name}_{key}", child_rows) for key, child_rows in children.items())


def bundle_tables(bundle: dict[str, Any]) -> list[ExportTable]:
    """Split the nested export bundle into flat tables.

    The top-level scalars (format, time, username) become an ``export_info``
    table. Empty sections still produce a table, so a reader always finds the
    same set of files.

    Args:
        bundle: The bundle from ``export_account``.

    Returns:
        The tables, in bundle order.
    """
    tables: list[ExportTable] = []
    info: dict[str, Cell] = {}
    for key, value in bundle.items():
        if isinstance(value, StreamedSkills):
            _flatten_rows(key, [{k: v for k, v in row.items() if k != "files"} for row in value.rows], tables)
            if value.rows:
                # Both content columns are always there: only a read of all files shows whether one is empty.
                tables.append(ExportTable(f"{key}_files", ["parent_id", "path", "text", "base64"], [], value.file_rows))
        elif isinstance(value, list):
            _flatten_rows(key, value, tables)
        elif isinstance(value, dict):
            nested = {k: v for k, v in value.items() if _is_row_list(v) or (isinstance(v, list) and not v)}
            _flatten_rows(key, [{k: v for k, v in value.items() if k not in nested}], tables)
            for child, child_rows in nested.items():
                _flatten_rows(f"{key}_{child}", child_rows, tables)
        elif value is None:
            tables.append(ExportTable(name=key, columns=[], rows=[]))
        else:
            info[key] = _cell(value)
    return [_table("export_info", [info]), *tables]


def _arrow_table(columns: list[str], rows: list[dict[str, Cell]]) -> pa.Table:
    """Build a typed Arrow table, keeping a column numeric or boolean only when every value is.

    Args:
        columns: The columns of the table.
        rows: Its rows, or one part of them.

    Returns:
        The Arrow table; mixed columns fall back to strings.
    """
    arrays: dict[str, pa.Array] = {}
    for column in columns:
        values = [row[column] for row in rows]
        present = [v for v in values if v is not None]
        if present and all(isinstance(v, bool) for v in present):
            arrays[column] = pa.array(values, type=pa.bool_())
        elif present and all(isinstance(v, int) and not isinstance(v, bool) for v in present):
            arrays[column] = pa.array(values, type=pa.int64())
        elif present and all(isinstance(v, int | float) and not isinstance(v, bool) for v in present):
            arrays[column] = pa.array([None if v is None else float(v) for v in values], type=pa.float64())
        else:
            arrays[column] = pa.array([None if v is None else str(v) for v in values], type=pa.string())
    return pa.table(arrays) if arrays else pa.table({})


class _Sink(io.RawIOBase):
    """A file that keeps only the bytes that were written since the last :meth:`take`.

    It cannot seek, so ``zipfile`` writes each size after its member.
    """

    def __init__(self) -> None:
        """Start empty."""
        super().__init__()
        self._written = bytearray()

    def writable(self) -> bool:
        """Say that the file takes bytes.

        Returns:
            True.
        """
        return True

    def write(self, data: Any) -> int:
        """Keep bytes for the next :meth:`take`.

        Args:
            data: The bytes, in any buffer.

        Returns:
            Their count.
        """
        self._written += data
        return len(data)

    def take(self) -> bytes:
        """Return the bytes since the last call and forget them.

        Returns:
            The bytes.
        """
        data = bytes(self._written)
        self._written.clear()
        return data


def _csv_parts(table: ExportTable) -> Iterator[bytes]:
    """Write one table as UTF-8 CSV with a BOM so Excel reads Hebrew correctly.

    Args:
        table: A flat export table.

    Yields:
        The CSV bytes.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(table.columns)
    yield buffer.getvalue().encode("utf-8-sig")
    for rows in table.parts():
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        for row in rows:
            writer.writerow(["" if row[col] is None else row[col] for col in table.columns])
        yield buffer.getvalue().encode("utf-8")


def _parquet_writer(sink: _Sink, schema: pa.Schema) -> pq.ParquetWriter:
    """Open a Parquet file.

    Args:
        sink: Where its bytes go.
        schema: Its columns.

    Returns:
        The writer.
    """
    return pq.ParquetWriter(sink, schema)


def _feather_writer(sink: _Sink, schema: pa.Schema) -> pa.RecordBatchFileWriter:
    """Open a Feather file, which is an Arrow IPC file with LZ4 compression.

    Args:
        sink: Where its bytes go.
        schema: Its columns.

    Returns:
        The writer.
    """
    return pa.ipc.new_file(sink, schema, options=pa.ipc.IpcWriteOptions(compression="lz4"))


def _arrow_parts(table: ExportTable, open_writer: Callable[[_Sink, pa.Schema], Any]) -> Iterator[bytes]:
    """Write one table with an Arrow writer.

    Args:
        table: A flat export table.
        open_writer: Opens the file format.

    Yields:
        The file bytes.
    """
    sink = _Sink()
    writer = None
    for rows in table.parts():
        part = _arrow_table(table.columns, rows)
        writer = writer or open_writer(sink, part.schema)
        writer.write_table(part)
        yield sink.take()
    # Each skill of a streamed table can disappear before its turn.
    writer = writer or open_writer(sink, _arrow_table(table.columns, []).schema)
    writer.close()
    yield sink.take()


def _zip_parts(members: Iterable[tuple[str, Iterable[bytes]]], *, zip64: bool = False) -> Iterator[bytes]:
    """Pack files into a ZIP while they are made.

    Args:
        members: The name and the bytes of each file.
        zip64: True when a file can be larger than 2 GiB. A workbook does not use it, because Excel can show a repair
            warning for this form.

    Yields:
        The ZIP bytes.
    """
    sink = _Sink()
    with zipfile.ZipFile(sink, "w") as archive:
        for name, parts in members:
            info = zipfile.ZipInfo(name, time.localtime()[:6])
            info.compress_type = zipfile.ZIP_DEFLATED
            with archive.open(info, "w", force_zip64=zip64) as member:
                for part in parts:
                    member.write(part)
                    yield sink.take()
    yield sink.take()


def _column_letter(index: int) -> str:
    """Return the Excel column letters for a zero-based column index.

    Args:
        index: Zero-based column index.

    Returns:
        Letters such as ``A``, ``Z`` or ``AA``.
    """
    letters = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _xlsx_cell(ref: str, value: Cell) -> str:
    """Render one worksheet cell as SpreadsheetML.

    Args:
        ref: Cell reference such as ``B3``.
        value: The cell value.

    Returns:
        The ``<c>`` element, or an empty string for a null cell.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return f'<c r="{ref}" t="b"><v>{int(value)}</v></c>'
    if isinstance(value, int | float):
        return f'<c r="{ref}"><v>{value!r}</v></c>'
    text = _XML_ILLEGAL.sub("", str(value))
    if len(text) > _XLSX_CELL_LIMIT:
        text = text[: _XLSX_CELL_LIMIT - len(_XLSX_TRUNCATED)] + _XLSX_TRUNCATED
    return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>'


def _xlsx_files(table: ExportTable) -> ExportTable:
    """Cut the files of a skill table into cells that Excel accepts, so that the content of no file loses a byte.

    This is only true for the content: ``path`` is a normal cell of :func:`_xlsx_cell`. ``part`` counts the rows of
    one file. Joined in this order, their cells give the whole text or base64.

    Args:
        table: The streamed files table.

    Returns:
        The table with one row for each part of a file.
    """

    def parts() -> Iterator[list[dict[str, Cell]]]:
        """Cut the files of one skill at a time.

        Yields:
            The rows.
        """
        for rows in table.parts():
            cut: list[dict[str, Cell]] = []
            for row in rows:
                text, data = row["text"], row["base64"]
                if text is None and data is None:
                    # The note about missing files has no content.
                    cut.append({**row, "part": 0})
                    continue
                # XML has no such characters, and it reads a carriage return as a line feed.
                if text is not None and (
                    _XML_ILLEGAL.search(str(text)) or "\r" in str(text) or _XLSX_ESCAPE.search(str(text))
                ):
                    text, data = None, base64.b64encode(str(text).encode()).decode()
                column, value = ("base64", str(data)) if text is None else ("text", str(text))
                # Excel counts a character outside the basic plane as two.
                size = _XLSX_CELL_LIMIT if text is None else _XLSX_CELL_LIMIT // 2
                cut.extend(
                    {**row, "text": None, "base64": None, "part": part, column: value[start : start + size]}
                    for part, start in enumerate(range(0, max(len(value), 1), size))
                )
            yield cut

    return ExportTable(table.name, ["parent_id", "path", "part", "text", "base64"], [], parts)


def _xlsx_sheet(table: ExportTable) -> Iterator[bytes]:
    """Render one table as a worksheet, header row first.

    A table that is too large for a sheet ends with a row that says so, as a long cell does.

    Args:
        table: A flat export table.

    Yields:
        The worksheet XML.
    """

    def cut(index: int) -> bytes:
        """Render the last row of a sheet that is too small for its table.

        Args:
            index: The row number.

        Returns:
            The row.
        """
        return f'<row r="{index}">{_xlsx_cell(f"A{index}", _XLSX_TRUNCATED)}</row>'.encode()

    head = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
    )
    tail = b"</sheetData></worksheet>"
    yield head
    room = _XLSX_SHEET_BYTES - len(head) - len(tail) - len(cut(_XLSX_ROW_LIMIT))
    row_index = 0
    for rows in itertools.chain([[dict(zip(table.columns, table.columns, strict=True))]], table.parts()):
        rows_xml = []
        for row in rows:
            row_index += 1
            cells = "".join(
                _xlsx_cell(f"{_column_letter(i)}{row_index}", row[col]) for i, col in enumerate(table.columns)
            )
            row_xml = f'<row r="{row_index}">{cells}</row>'.encode()
            room -= len(row_xml)
            if row_index == _XLSX_ROW_LIMIT or room < 0:
                yield b"".join([*rows_xml, cut(row_index), tail])
                return
            rows_xml.append(row_xml)
        yield b"".join(rows_xml)
    yield tail


def _sheet_names(tables: list[ExportTable]) -> list[str]:
    """Return unique Excel-safe sheet names (31 characters at most).

    Args:
        tables: The flat tables.

    Returns:
        One sheet name per table.
    """
    names: list[str] = []
    for table in tables:
        base = re.sub(r"[\[\]:*?/\\]", "_", table.name)[:31]
        name, suffix = base, 2
        while name.lower() in (n.lower() for n in names):
            tail = f"_{suffix}"
            name, suffix = base[: 31 - len(tail)] + tail, suffix + 1
        names.append(name)
    return names


def _xlsx_parts(tables: list[ExportTable]) -> Iterator[bytes]:
    """Write every table into one Excel workbook, one sheet each.

    Args:
        tables: The flat tables.

    Returns:
        The parts of the ``.xlsx`` file.
    """
    tables = [table if table.streamed is None else _xlsx_files(table) for table in tables]
    names = _sheet_names(tables)
    sheet_overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(tables) + 1)
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        f"{sheet_overrides}</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    sheets = "".join(
        f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>' for i, name in enumerate(names, start=1)
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{sheets}</sheets></workbook>"
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="rId{i}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(tables) + 1)
        )
        + "</Relationships>"
    )
    return _zip_parts(
        [
            ("[Content_Types].xml", [content_types.encode()]),
            ("_rels/.rels", [root_rels.encode()]),
            ("xl/workbook.xml", [workbook.encode()]),
            ("xl/_rels/workbook.xml.rels", [workbook_rels.encode()]),
            *((f"xl/worksheets/sheet{i}.xml", _xlsx_sheet(table)) for i, table in enumerate(tables, start=1)),
        ]
    )


def _json_parts(bundle: dict[str, Any], skills: StreamedSkills) -> Iterator[bytes]:
    """Write the bundle as one indented JSON document.

    Args:
        bundle: The bundle from ``export_account``.
        skills: Its skills.

    Yields:
        The same bytes that ``json.dumps`` makes from the whole bundle.
    """
    text = json.dumps({**bundle, "skills": []}, ensure_ascii=False, indent=2)
    if not skills.rows:
        yield text.encode("utf-8")
        return
    # A string value has no line break in JSON, so this text can only be the key of the bundle.
    head, tail = text.split('\n  "skills": []')
    yield f'{head}\n  "skills": ['.encode()
    for index, skill in enumerate(skills):
        item = json.dumps(skill, ensure_ascii=False, indent=2).replace("\n", "\n    ")
        yield f"{',' if index else ''}\n    {item}".encode()
    yield f"\n  ]{tail}".encode()


def _pickle_parts(bundle: dict[str, Any]) -> Iterator[bytes]:
    """Write the bundle as one pickle of built-in types, which needs only the Python standard library.

    ``pickle`` can only write a whole object, so this joins the pickles of the
    items with the operations that put them in the list and the dict.

    Args:
        bundle: The bundle from ``export_account``.

    Yields:
        The pickle bytes.
    """

    def item(value: Any) -> bytes:
        """Pickle a value without the header and the end.

        Args:
            value: The value.

        Returns:
            The operations that put the value on the stack. Protocol 3 has no frames, so they can be joined.
        """
        return pickle.dumps(value, protocol=3)[2:-1]

    yield pickle.PROTO + b"\x03" + pickle.EMPTY_DICT + pickle.MARK
    for key, value in bundle.items():
        yield item(key)
        if isinstance(value, StreamedSkills):
            yield pickle.EMPTY_LIST
            for skill in value:
                yield item(skill) + pickle.APPEND
        else:
            yield item(value)
    yield pickle.SETITEMS + pickle.STOP


def _small(parts: Iterable[bytes]) -> Iterator[bytes]:
    """Cut bytes into parts that are small enough to send.

    Args:
        parts: The bytes.

    Yields:
        The same bytes, at most :data:`_PART_BYTES` at a time.
    """
    for part in parts:
        for start in range(0, len(part), _PART_BYTES):
            yield part[start : start + _PART_BYTES]


def render_export(bundle: dict[str, Any], export_format: ExportFormat, date_stamp: str) -> RenderedExport:
    """Render the export bundle as a downloadable file.

    Args:
        bundle: The bundle from ``export_account``.
        export_format: One of :data:`EXPORT_FORMATS`.
        date_stamp: ``YYYY-MM-DD`` appended to the filename.

    Returns:
        The parts of the file, its content type and its filename.
    """
    stem = f"{FILE_STEM}_{date_stamp}"
    if export_format == "json":
        return RenderedExport(_small(_json_parts(bundle, bundle["skills"])), "application/json", f"{stem}.json")
    if export_format == "pkl":
        return RenderedExport(_small(_pickle_parts(bundle)), "application/octet-stream", f"{stem}.pkl")
    tables = bundle_tables(bundle)
    if export_format == "xlsx":
        return RenderedExport(
            _small(_xlsx_parts(tables)),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            f"{stem}.xlsx",
        )
    writers: dict[str, Callable[[ExportTable], Iterator[bytes]]] = {
        "csv": _csv_parts,
        "parquet": functools.partial(_arrow_parts, open_writer=_parquet_writer),
        "feather": functools.partial(_arrow_parts, open_writer=_feather_writer),
    }
    write = writers[export_format]
    members = ((f"{FILE_STEM}/{table.name}.{export_format}", write(table)) for table in tables)
    return RenderedExport(_small(_zip_parts(members, zip64=True)), "application/zip", f"{stem}_{export_format}.zip")
