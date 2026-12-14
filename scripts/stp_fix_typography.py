#!/usr/bin/env python3
"""Normalize typography in DOCX/ODT for BSUIR STP workflow.

Safe defaults: replace em dash with en dash, collapse double spaces.
Optional: --quotes replaces straight quotes with «» using a simple toggle.

Stdlib only. Works on a copy (output path) or in-place with --inplace.
Uses regex on XML text nodes to avoid namespace rewriting by ElementTree.
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
import zipfile
from pathlib import Path

EM_DASH = "\u2014"
EN_DASH = "\u2013"


def normalize_text(s: str, fix_dashes: bool, fix_spaces: bool, fix_quotes: bool, quote_state: list[int]) -> tuple[str, dict[str, int]]:
    counts = {"em_dash": 0, "double_spaces": 0, "quotes": 0}
    out = s
    if fix_dashes and EM_DASH in out:
        counts["em_dash"] = out.count(EM_DASH)
        out = out.replace(EM_DASH, EN_DASH)
    if fix_spaces and "  " in out:
        before = out
        # collapse regular double spaces
        while "  " in out:
            out = out.replace("  ", " ")
        counts["double_spaces"] = len(before) - len(out)
    if fix_quotes and '"' in out:
        chars = []
        for ch in out:
            if ch == '"':
                if quote_state[0] == 0:
                    chars.append('«')
                    quote_state[0] = 1
                else:
                    chars.append('»')
                    quote_state[0] = 0
                counts["quotes"] += 1
            else:
                chars.append(ch)
        out = ''.join(chars)
    return out, counts


def merge_counts(total: dict[str, int], add: dict[str, int]) -> None:
    for k, v in add.items():
        total[k] = total.get(k, 0) + v


def _replace_in_tagged_text(xml: str, tag_pattern: str, fix_dashes: bool, fix_spaces: bool, fix_quotes: bool) -> tuple[str, dict[str, int]]:
    total = {"em_dash": 0, "double_spaces": 0, "quotes": 0}
    # process per paragraph-like block for quote toggle
    # for docx: split by <w:p ...> ... </w:p>
    # for odt: split by <text:p ...>...</text:p> or <text:h ...>...</text:h>
    para_re = re.compile(r'(<(?:w:p\b|text:p\b|text:h\b)[^>]*>.*?</(?:w:p|text:p|text:h)>)', re.DOTALL)
    parts = para_re.split(xml)
    if len(parts) == 1:
        # no paragraph blocks found, fallback to direct tag replacement
        return _replace_in_matches(xml, tag_pattern, fix_dashes, fix_spaces, fix_quotes, [0], total)

    out_parts: list[str] = []
    for part in parts:
        if para_re.match(part):
            quote_state = [0]
            part2, _ = _replace_in_matches(part, tag_pattern, fix_dashes, fix_spaces, fix_quotes, quote_state, total)
            out_parts.append(part2)
        else:
            # outside paragraphs: don't toggle quotes across blocks; reset
            out_parts.append(part)
    return ''.join(out_parts), total


def _replace_in_matches(xml: str, tag_pattern: str, fix_dashes: bool, fix_spaces: bool, fix_quotes: bool, quote_state: list[int], total: dict[str, int]) -> tuple[str, dict[str, int]]:
    rx = re.compile(tag_pattern, re.DOTALL)

    def repl(m: re.Match[str]) -> str:
        prefix, text, suffix = m.group(1), m.group(2), m.group(3)
        new, c = normalize_text(text, fix_dashes, fix_spaces, fix_quotes, quote_state)
        merge_counts(total, c)
        return prefix + new + suffix

    return rx.sub(repl, xml), total


def fix_docx_xml_text(xml: str, fix_dashes: bool, fix_spaces: bool, fix_quotes: bool) -> tuple[str, dict[str, int]]:
    # replace inside w:t and w:instrText
    total = {"em_dash": 0, "double_spaces": 0, "quotes": 0}
    # per paragraph quote reset
    para_re = re.compile(r'(<w:p\b[^>]*>.*?</w:p>)', re.DOTALL)
    parts = para_re.split(xml)
    if len(parts) == 1:
        out, c = _replace_in_matches(xml, r'(<(?:w:t|w:instrText|w:delText)\b[^>]*>)(.*?)(</(?:w:t|w:instrText|w:delText)>)', fix_dashes, fix_spaces, fix_quotes, [0], total)
        merge_counts(total, c)
        return out, total
    out_parts = []
    for part in parts:
        if para_re.match(part):
            quote_state = [0]
            part2, _ = _replace_in_matches(part, r'(<(?:w:t|w:instrText|w:delText)\b[^>]*>)(.*?)(</(?:w:t|w:instrText|w:delText)>)', fix_dashes, fix_spaces, fix_quotes, quote_state, total)
            out_parts.append(part2)
        else:
            # also handle text outside paragraphs (rare)
            part2, _ = _replace_in_matches(part, r'(<(?:w:t|w:instrText|w:delText)\b[^>]*>)(.*?)(</(?:w:t|w:instrText|w:delText)>)', fix_dashes, fix_spaces, fix_quotes, [0], total)
            out_parts.append(part2)
    return ''.join(out_parts), total


def fix_odt_xml_text(xml: str, fix_dashes: bool, fix_spaces: bool, fix_quotes: bool) -> tuple[str, dict[str, int]]:
    total = {"em_dash": 0, "double_spaces": 0, "quotes": 0}
    # ODT text can be directly inside text:p/text:h and also inside text:span.
    # We replace in text nodes between > and < but only when inside paragraph blocks.
    para_re = re.compile(r'(<(?:text:p|text:h)\b[^>]*>.*?</(?:text:p|text:h)>)', re.DOTALL)
    parts = para_re.split(xml)
    if len(parts) == 1:
        return _replace_in_text_segments(xml, fix_dashes, fix_spaces, fix_quotes, [0], total)
    out_parts = []
    for part in parts:
        if para_re.match(part):
            quote_state = [0]
            part2, _ = _replace_in_text_segments(part, fix_dashes, fix_spaces, fix_quotes, quote_state, total)
            out_parts.append(part2)
        else:
            out_parts.append(part)
    return ''.join(out_parts), total


def _replace_in_text_segments(xml: str, fix_dashes: bool, fix_spaces: bool, fix_quotes: bool, quote_state: list[int], total: dict[str, int]) -> tuple[str, dict[str, int]]:
    # Replace only in text between tags (>...<), not in tags.
    rx = re.compile(r'>([^<]+)<', re.DOTALL)

    def repl(m: re.Match[str]) -> str:
        text = m.group(1)
        new, c = normalize_text(text, fix_dashes, fix_spaces, fix_quotes, quote_state)
        merge_counts(total, c)
        return '>' + new + '<'

    return rx.sub(repl, xml), total


def process_package(src: Path, dst: Path, fix_dashes: bool, fix_spaces: bool, fix_quotes: bool) -> dict[str, int]:
    total = {"em_dash": 0, "double_spaces": 0, "quotes": 0}
    suf = src.suffix.lower()
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, 'w') as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            name = item.filename
            try_text = False
            if suf == '.docx' and name.startswith('word/') and name.endswith('.xml'):
                try_text = True
                xml = data.decode('utf-8')
                xml2, c = fix_docx_xml_text(xml, fix_dashes, fix_spaces, fix_quotes)
                merge_counts(total, c)
                data = xml2.encode('utf-8')
            elif suf == '.odt' and name in ('content.xml', 'styles.xml'):
                xml = data.decode('utf-8')
                xml2, c = fix_odt_xml_text(xml, fix_dashes, fix_spaces, fix_quotes)
                merge_counts(total, c)
                data = xml2.encode('utf-8')
            zi = zipfile.ZipInfo(item.filename)
            zi.date_time = item.date_time
            zi.compress_type = item.compress_type
            zi.external_attr = item.external_attr
            zi.create_system = item.create_system
            if item.flag_bits & 0x800:
                zi.flag_bits |= 0x800
            # mimetype in ODT must be stored uncompressed and first ideally; we preserve as-is
            zout.writestr(zi, data)
    return total


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Нормализация типографики DOCX/ODT (СТП БГУИР)")
    ap.add_argument("input", help="Входной .docx/.odt")
    ap.add_argument("output", nargs='?', help="Выходной файл (если не указан: --dry-run или --inplace)")
    ap.add_argument("--inplace", action="store_true", help="Перезаписать входной файл (создаёт .bak)")
    ap.add_argument("--dry-run", action="store_true", help="Только показать, что будет изменено")
    ap.add_argument("--quotes", action="store_true", help="Также заменять прямые кавычки \" на «» (простая эвристика)")
    ap.add_argument("--no-dashes", action="store_true", help="Не заменять — на –")
    ap.add_argument("--no-spaces", action="store_true", help="Не схлопывать двойные пробелы")
    args = ap.parse_args(argv)

    src = Path(args.input)
    if not src.exists():
        print(f"ERROR: file not found: {src}", file=sys.stderr)
        return 2
    if src.suffix.lower() not in ('.docx', '.odt'):
        print("ERROR: supported formats: .docx, .odt", file=sys.stderr)
        return 2

    fix_dashes = not args.no_dashes
    fix_spaces = not args.no_spaces
    fix_quotes = args.quotes

    if args.dry_run or (not args.output and not args.inplace):
        tmp = src.with_suffix(src.suffix + '.tmp')
        try:
            total = process_package(src, tmp, fix_dashes, fix_spaces, fix_quotes)
        finally:
            if tmp.exists():
                tmp.unlink()
        print(f"FILE={src}")
        print("MODE=dry-run")
        print(f"em_dash_replaced={total['em_dash']}")
        print(f"double_spaces_collapsed={total['double_spaces']}")
        print(f"quotes_replaced={total['quotes']}")
        return 0

    if args.inplace:
        backup = src.with_suffix(src.suffix + '.bak')
        shutil.copy2(src, backup)
        dst = src.with_suffix(src.suffix + '.tmp')
        total = process_package(src, dst, fix_dashes, fix_spaces, fix_quotes)
        dst.replace(src)
        print(f"FILE={src}")
        print(f"BACKUP={backup}")
    else:
        dst = Path(args.output)
        total = process_package(src, dst, fix_dashes, fix_spaces, fix_quotes)
        print(f"FILE={dst}")

    print(f"em_dash_replaced={total['em_dash']}")
    print(f"double_spaces_collapsed={total['double_spaces']}")
    print(f"quotes_replaced={total['quotes']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))