#!/usr/bin/env python3
"""BSUIR STP 01-2024 helper for DOCX/ODT.

Commands:
  check <file>                 - report common STP issues
  fix <in> [out] [--dry-run]   - normalize typography (copy by default)

Stdlib only.
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {
    "w": W_NS,
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
}
EM_DASH = "\u2014"
EN_DASH = "\u2013"


# ---------- read ----------

def _read_zip(path: Path, names: list[str]) -> dict[str, bytes]:
    out = {}
    with zipfile.ZipFile(path) as z:
        for n in names:
            try:
                out[n] = z.read(n)
            except KeyError:
                pass
    return out


def _docx_parts(path: Path) -> list[tuple[str, bytes]]:
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
    wanted = [n for n in names if n.startswith("word/") and n.endswith(".xml")]
    order = ["word/document.xml", "word/footnotes.xml", "word/endnotes.xml"]
    ordered = [n for n in order if n in wanted] + [
        n for n in wanted if n not in order and re.match(r"word/(header|footer)\d+\.xml", n)
    ]
    blobs = _read_zip(path, ordered)
    return [(n, blobs[n]) for n in ordered if n in blobs]


def _docx_text(path: Path) -> tuple[str, list[str], dict[str, int]]:
    parts = _docx_parts(path)
    paras: list[str] = []
    tables = drawings = 0
    for name, data in parts:
        root = ET.fromstring(data)
        if name == "word/document.xml":
            tables = len(root.findall('.//w:tbl', NS))
            drawings = len(root.findall('.//w:drawing', NS)) + len(root.findall('.//w:pict', NS))
        for p in root.findall('.//w:p', NS):
            paras.append(''.join(t.text or '' for t in p.findall('.//w:t', NS)))
    return '\n'.join(paras), paras, {"tables_xml": tables, "drawings_xml": drawings}


def _odt_text(path: Path) -> tuple[str, list[str], dict[str, int]]:
    blobs = _read_zip(path, ["content.xml"])
    data = blobs.get("content.xml")
    if not data:
        return "", [], {"tables_xml": 0, "drawings_xml": 0}
    root = ET.fromstring(data)
    paras: list[str] = []

    def collect(node: ET.Element) -> str:
        buf = []
        if node.text:
            buf.append(node.text)
        for c in node:
            tag = c.tag
            if tag == f"{{{NS['text']}}}tab":
                buf.append('\t')
            elif tag == f"{{{NS['text']}}}line-break":
                buf.append('\n')
            elif tag == f"{{{NS['text']}}}s":
                n = c.get(f"{{{NS['text']}}}c")
                buf.append(' ' * (int(n) if n and n.isdigit() else 1))
            else:
                buf.append(collect(c))
            if c.tail:
                buf.append(c.tail)
        return ''.join(buf)

    def walk(node: ET.Element) -> None:
        tag = node.tag
        if tag in (f"{{{NS['text']}}}p", f"{{{NS['text']}}}h"):
            paras.append(collect(node))
            return
        for c in node:
            walk(c)

    walk(root)
    return '\n'.join(paras), paras, {
        "tables_xml": len(root.findall('.//table:table', NS)),
        "drawings_xml": len(root.findall('.//draw:frame', NS)),
    }


def load_text(path: Path) -> tuple[str, list[str], dict[str, int]]:
    ext = path.suffix.lower()
    if ext == '.docx':
        return _docx_text(path)
    if ext == '.odt':
        return _odt_text(path)
    raise ValueError(f"Unsupported format: {ext}")


# ---------- check ----------

def check_file(path: Path) -> tuple[list[tuple[str, str, str]], dict[str, int | str]]:
    text, paras, meta = load_text(path)
    issues: list[tuple[str, str, str]] = []

    em = text.count(EM_DASH)
    en = text.count(EN_DASH)
    dbl = 0
    for p in paras:
        s = p.lstrip(' ')
        if '  ' in s:
            dbl += s.count('  ')
    straight = text.count('"')
    markers = len(re.findall(r"\^\{|\_\{", text))
    todos = len(re.findall(r"\bTODO\b|\bFIXME\b|\?\?\?|TBD", text))
    refs = re.findall(r"\[(\d+(?:\s*[,\-–]\s*\d+)*)\]", text)
    ref_nums = sorted({int(n) for r in refs for n in re.findall(r"\d+", r)})

    fig_caps = len(re.findall(r"(?mi)^\s*Рисунок\s+\d+(?:\.\d+)?\s*[–-]", text))
    tab_caps = len(re.findall(r"(?mi)^\s*Таблица\s+\d+(?:\.\d+)?\s*[–-]", text))
    fig_refs = len(re.findall(r"(?i)рисун\w+\s+\d+(?:\.\d+)?", text))
    tab_refs = len(re.findall(r"(?i)таблиц\w+\s+\d+(?:\.\d+)?", text))

    empty_runs = run = 0
    for p in paras:
        if p.strip() == '':
            run += 1
            if run == 3:
                empty_runs += 1
        else:
            run = 0

    def add(sev: str, code: str, msg: str) -> None:
        issues.append((sev, code, msg))

    if em:
        add("ERROR", "em_dash", f"Длинное тире U+2014: {em} (используй –)")
    add("INFO", "en_dash", f"Короткое тире U+2013: {en}")
    if dbl:
        add("WARN", "double_spaces", f"Двойные пробелы: {dbl}")
    if straight:
        add("WARN", "straight_quotes", f'Прямые кавычки ": {straight}')
    if markers:
        add("ERROR", "markers", f"Маркер(ы) ^{{/_{{: {markers}")
    if todos:
        add("WARN", "todo", f"TODO/FIXME/???/TBD: {todos}")
    add("INFO", "refs", f"Ссылки [n]: {len(refs)}; номера: {ref_nums[:25]}{'...' if len(ref_nums)>25 else ''}")
    add("INFO", "figures", f"Подписи рисунков: {fig_caps}; упоминания: {fig_refs}")
    add("INFO", "tables", f"Подписи таблиц: {tab_caps}; упоминания: {tab_refs}")
    if fig_caps and not fig_refs:
        add("WARN", "figure_refs_missing", "Есть подписи рисунков, но нет ссылок в тексте")
    if tab_caps and not tab_refs:
        add("WARN", "table_refs_missing", "Есть подписи таблиц, но нет ссылок в тексте")
    if empty_runs:
        add("WARN", "empty_runs", f"Серии пустых абзацев (3+): {empty_runs}")
    add("INFO", "xml_objects", f"XML: tables={meta.get('tables_xml',0)} drawings={meta.get('drawings_xml',0)}")

    has = lambda name: bool(re.search(rf"(?mi)^\s*{name}\s*$", text))
    add("INFO", "structure", f"введение={has('введение')} заключение={has('заключение')} список_источников={has(r'список\s+использованных\s+источников')}")

    summary = {
        "paragraphs": len(paras),
        "errors": sum(1 for s, _, _ in issues if s == "ERROR"),
        "warnings": sum(1 for s, _, _ in issues if s == "WARN"),
    }
    return issues, summary


# ---------- fix ----------

def _normalize(s: str, dashes: bool, spaces: bool, quotes: bool, qstate: list[int]) -> tuple[str, dict[str, int]]:
    c = {"em_dash": 0, "double_spaces": 0, "quotes": 0}
    out = s
    if dashes and EM_DASH in out:
        c["em_dash"] = out.count(EM_DASH)
        out = out.replace(EM_DASH, EN_DASH)
    if spaces and '  ' in out:
        before = len(out)
        while '  ' in out:
            out = out.replace('  ', ' ')
        c["double_spaces"] = before - len(out)
    if quotes and '"' in out:
        buf = []
        for ch in out:
            if ch == '"':
                buf.append('«' if qstate[0] == 0 else '»')
                qstate[0] = 1 - qstate[0]
                c["quotes"] += 1
            else:
                buf.append(ch)
        out = ''.join(buf)
    return out, c


def _merge(dst: dict[str, int], src: dict[str, int]) -> None:
    for k, v in src.items():
        dst[k] = dst.get(k, 0) + v


def _sub_text_segments(xml: str, dashes: bool, spaces: bool, quotes: bool) -> tuple[str, dict[str, int]]:
    total = {"em_dash": 0, "double_spaces": 0, "quotes": 0}
    para_re = re.compile(r'(<(?:w:p\b|text:p\b|text:h\b)[^>]*>.*?</(?:w:p|text:p|text:h)>)', re.DOTALL)
    parts = para_re.split(xml)
    text_re = re.compile(r'(<(?:w:t|w:instrText|w:delText)\b[^>]*>)(.*?)(</(?:w:t|w:instrText|w:delText)>)', re.DOTALL) if '<w:p' in xml else None
    seg_re = re.compile(r'>([^<]+)<', re.DOTALL)

    def repl_block(block: str, qstate: list[int]) -> str:
        if text_re:
            def r(m: re.Match[str]) -> str:
                a, t, b = m.groups()
                nt, c = _normalize(t, dashes, spaces, quotes, qstate)
                _merge(total, c)
                return a + nt + b
            return text_re.sub(r, block)
        def r2(m: re.Match[str]) -> str:
            t = m.group(1)
            nt, c = _normalize(t, dashes, spaces, quotes, qstate)
            _merge(total, c)
            return '>' + nt + '<'
        return seg_re.sub(r2, block)

    if len(parts) == 1:
        return repl_block(xml, [0]), total
    out = []
    for part in parts:
        if para_re.match(part):
            out.append(repl_block(part, [0]))
        else:
            out.append(part)
    return ''.join(out), total


def fix_package(src: Path, dst: Path, dashes: bool, spaces: bool, quotes: bool) -> dict[str, int]:
    total = {"em_dash": 0, "double_spaces": 0, "quotes": 0}
    ext = src.suffix.lower()
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, 'w') as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            name = item.filename
            target = (ext == '.docx' and name.startswith('word/') and name.endswith('.xml')) or (ext == '.odt' and name in ('content.xml', 'styles.xml'))
            if target:
                xml = data.decode('utf-8')
                xml2, c = _sub_text_segments(xml, dashes, spaces, quotes)
                _merge(total, c)
                data = xml2.encode('utf-8')
            zi = zipfile.ZipInfo(item.filename)
            zi.date_time = item.date_time
            zi.compress_type = item.compress_type
            zi.external_attr = item.external_attr
            zi.create_system = item.create_system
            zi.flag_bits = item.flag_bits
            zout.writestr(zi, data)
    return total


# ---------- cli ----------

def cmd_check(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not path.exists():
        print(f"ERROR: file not found: {path}", file=sys.stderr)
        return 2
    try:
        issues, summary = check_file(path)
    except Exception as e:
        print(f"ERROR: cannot read {path}: {e}", file=sys.stderr)
        return 2

    print(f"FILE={path}")
    print(f"FORMAT={path.suffix.lower().lstrip('.')}")
    print(f"PARAGRAPHS={summary['paragraphs']}")
    for sev, code, msg in issues:
        print(f"{sev}\t{code}\t{msg}")
    print(f"SUMMARY\terrors={summary['errors']}\twarnings={summary['warnings']}")
    ok = summary['errors'] == 0
    print("RESULT=" + ("OK" if ok else "FAIL"))
    return 0 if ok else 1


def cmd_fix(args: argparse.Namespace) -> int:
    src = Path(args.input)
    if not src.exists():
        print(f"ERROR: file not found: {src}", file=sys.stderr)
        return 2
    if src.suffix.lower() not in ('.docx', '.odt'):
        print("ERROR: supported formats: .docx, .odt", file=sys.stderr)
        return 2

    dashes = not args.no_dashes
    spaces = not args.no_spaces
    quotes = args.quotes

    if args.dry_run or not args.output:
        tmp = src.with_suffix(src.suffix + '.tmp')
        try:
            total = fix_package(src, tmp, dashes, spaces, quotes)
        finally:
            if tmp.exists():
                tmp.unlink()
        print(f"FILE={src}")
        print("MODE=dry-run")
        for k, v in total.items():
            print(f"{k}={v}")
        return 0

    dst = Path(args.output)
    if args.inplace:
        backup = src.with_suffix(src.suffix + '.bak')
        shutil.copy2(src, backup)
        tmp = src.with_suffix(src.suffix + '.tmp')
        total = fix_package(src, tmp, dashes, spaces, quotes)
        tmp.replace(src)
        print(f"FILE={src}")
        print(f"BACKUP={backup}")
    else:
        total = fix_package(src, dst, dashes, spaces, quotes)
        print(f"FILE={dst}")
    for k, v in total.items():
        print(f"{k}={v}")
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog='stp.py', description='BSUIR STP 01-2024 helper (DOCX/ODT)')
    sub = p.add_subparsers(dest='cmd', required=True)

    c = sub.add_parser('check', help='Проверить файл')
    c.add_argument('file')
    c.set_defaults(func=cmd_check)

    f = sub.add_parser('fix', help='Нормализовать типографику')
    f.add_argument('input')
    f.add_argument('output', nargs='?')
    f.add_argument('--dry-run', action='store_true')
    f.add_argument('--inplace', action='store_true')
    f.add_argument('--quotes', action='store_true')
    f.add_argument('--no-dashes', action='store_true')
    f.add_argument('--no-spaces', action='store_true')
    f.set_defaults(func=cmd_fix)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))