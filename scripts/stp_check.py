#!/usr/bin/env python3
"""Check DOCX/ODT files against common BSUIR STP 01-2024 text/markup rules.

Stdlib only. This is a helper, not a full substitute for visual review in Word/LibreOffice.
"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {
    "w": W_NS,
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
}

EM_DASH = "\u2014"
EN_DASH = "\u2013"


def read_zip_entries(path: Path, names: list[str]) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    with zipfile.ZipFile(path) as z:
        for name in names:
            try:
                out[name] = z.read(name)
            except KeyError:
                pass
    return out


def list_zip_entries(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as z:
        return z.namelist()


def text_from_docx(path: Path) -> tuple[str, list[str], dict[str, int]]:
    names = list_zip_entries(path)
    wanted = [n for n in names if n.startswith("word/") and n.endswith(".xml")]
    # prioritize main document/story parts
    priority = [
        "word/document.xml",
        "word/footnotes.xml",
        "word/endnotes.xml",
    ]
    ordered = [n for n in priority if n in wanted] + [n for n in wanted if n not in priority and re.match(r"word/(header|footer)\d+\.xml", n)]
    blobs = read_zip_entries(path, ordered)
    paras: list[str] = []
    drawing_count = 0
    table_count = 0
    for name in ordered:
        data = blobs.get(name)
        if not data:
            continue
        root = ET.fromstring(data)
        # tables/drawings from main document only to avoid double-counting
        if name == "word/document.xml":
            table_count = len(root.findall('.//w:tbl', NS))
            drawing_count = len(root.findall('.//w:drawing', NS)) + len(root.findall('.//w:pict', NS))
        for p in root.findall('.//w:p', NS):
            texts = []
            for t in p.findall('.//w:t', NS):
                if t.text:
                    texts.append(t.text)
            para = ''.join(texts)
            if para.strip() or para == "":
                paras.append(para)
    full = "\n".join(paras)
    meta = {"tables_xml": table_count, "drawings_xml": drawing_count}
    return full, paras, meta


def text_from_odt(path: Path) -> tuple[str, list[str], dict[str, int]]:
    blobs = read_zip_entries(path, ["content.xml"])
    data = blobs.get("content.xml")
    if not data:
        return "", [], {}
    root = ET.fromstring(data)
    paras: list[str] = []

    def walk(node: ET.Element) -> None:
        tag = node.tag
        if tag in {f"{{{NS['text']}}}p", f"{{{NS['text']}}}h"}:
            # collect text recursively
            buf: list[str] = []
            def collect(n: ET.Element) -> None:
                if n.text:
                    buf.append(n.text)
                for c in n:
                    if c.tag == f"{{{NS['text']}}}tab":
                        buf.append("\t")
                    elif c.tag == f"{{{NS['text']}}}line-break":
                        buf.append("\n")
                    elif c.tag == f"{{{NS['text']}}}s":
                        count = c.get(f"{{{NS['text']}}}c")
                        buf.append(" " * (int(count) if count and count.isdigit() else 1))
                    collect(c)
                    if c.tail:
                        buf.append(c.tail)
            collect(node)
            paras.append(''.join(buf))
            return
        for c in node:
            walk(c)

    walk(root)
    full = "\n".join(paras)
    drawings = len(root.findall('.//draw:frame', NS))
    tables = len(root.findall('.//table:table', NS))
    return full, paras, {"tables_xml": tables, "drawings_xml": drawings}


def load_text(path: Path) -> tuple[str, list[str], dict[str, int]]:
    suf = path.suffix.lower()
    if suf == ".docx":
        return text_from_docx(path)
    if suf == ".odt":
        return text_from_odt(path)
    raise ValueError(f"Unsupported format: {suf} (expected .docx or .odt)")


def count_pattern(text: str, pattern: str) -> int:
    return len(re.findall(pattern, text, flags=re.MULTILINE))


def find_issues(text: str, paras: list[str], meta: dict[str, int]) -> list[tuple[str, str, str]]:
    issues: list[tuple[str, str, str]] = []  # severity, code, message

    em = text.count(EM_DASH)
    en = text.count(EN_DASH)
    dbl = count_pattern(text, r"[^\S\n]{2,}")  # two+ spaces/tabs in line (rough)
    # better double-space check excluding leading indentation
    dbl2 = 0
    for p in paras:
        # ignore leading spaces
        stripped = p.lstrip(' ')
        if '  ' in stripped:
            dbl2 += stripped.count('  ')
    straight = text.count('"')
    curly_open = text.count('«') + text.count('„')
    curly_close = text.count('»') + text.count('“')
    markers = len(re.findall(r"\^\{|\_\{", text))
    todos = len(re.findall(r"\bTODO\b|\bFIXME\b|\?\?\?|TBD", text))
    refs = re.findall(r"\[(\d+(?:\s*[,\-–]\s*\d+)*)\]", text)
    ref_nums = sorted({int(n) for r in refs for n in re.findall(r"\d+", r)})

    fig_caps = len(re.findall(r"(?mi)^\s*Рисунок\s+\d+(?:\.\d+)?\s*[–-]", text))
    tab_caps = len(re.findall(r"(?mi)^\s*Таблица\s+\d+(?:\.\d+)?\s*[–-]", text))
    fig_refs = len(re.findall(r"(?i)рисун\w+\s+\d+(?:\.\d+)?", text))
    tab_refs = len(re.findall(r"(?i)таблиц\w+\s+\d+(?:\.\d+)?", text))

    # empty paragraph runs
    empty_runs = 0
    run = 0
    for p in paras:
        if p.strip() == "":
            run += 1
            if run == 3:
                empty_runs += 1
        else:
            run = 0

    if em > 0:
        issues.append(("ERROR", "em_dash", f"Найдено длинных тире U+2014: {em} (используй –)"))
    issues.append(("INFO", "en_dash", f"Коротких тире U+2013: {en}"))
    if dbl2 > 0:
        issues.append(("WARN", "double_spaces", f"Двойные пробелы (примерно): {dbl2}"))
    if straight > 0:
        issues.append(("WARN", "straight_quotes", f"Прямые кавычки \": {straight} (ожидаются «»/„“)"))
    issues.append(("INFO", "curly_quotes", f"Кавычки-ёлочки/лапки: open={curly_open} close={curly_close}"))
    if markers > 0:
        issues.append(("ERROR", "markup_markers", f"Маркер(ы) ^{{ / _{{: {markers} (не должно быть в готовом тексте)"))
    if todos > 0:
        issues.append(("WARN", "todo", f"TODO/FIXME/???/TBD: {todos}"))
    issues.append(("INFO", "refs", f"Ссылки [n] в тексте: {len(refs)} (уникальные номера: {ref_nums[:20]}{'...' if len(ref_nums)>20 else ''})"))
    issues.append(("INFO", "figure_captions", f"Подписи рисунков (Рисунок X.Y –): {fig_caps}"))
    issues.append(("INFO", "table_captions", f"Подписи таблиц (Таблица X.Y –): {tab_caps}"))
    issues.append(("INFO", "figure_refs", f"Упоминания рисунков в тексте: {fig_refs}"))
    issues.append(("INFO", "table_refs", f"Упоминания таблиц в тексте: {tab_refs}"))
    if fig_caps > 0 and fig_refs == 0:
        issues.append(("WARN", "figure_refs_missing", "Есть подписи рисунков, но нет ссылок вида 'рисунок N' в тексте"))
    if tab_caps > 0 and tab_refs == 0:
        issues.append(("WARN", "table_refs_missing", "Есть подписи таблиц, но нет ссылок вида 'таблица N' в тексте"))
    if empty_runs > 0:
        issues.append(("WARN", "empty_runs", f"Подозрительные серии пустых абзацев (3+ подряд): {empty_runs}"))
    if meta:
        issues.append(("INFO", "xml_objects", f"XML-объекты: tables={meta.get('tables_xml', 0)} drawings={meta.get('drawings_xml', 0)}"))

    # basic structure hints
    has_intro = bool(re.search(r"(?mi)^\s*введение\s*$", text))
    has_concl = bool(re.search(r"(?mi)^\s*заключение\s*$", text))
    has_refs = bool(re.search(r"(?mi)^\s*список\s+использованных\s+источников\s*$", text))
    issues.append(("INFO", "struct", f"Структурные заголовки: введение={has_intro} заключение={has_concl} список_источников={has_refs}"))

    return issues


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Проверка DOCX/ODT на типовые правила СТП БГУИР 01-2024")
    ap.add_argument("path", help="Путь к .docx или .odt")
    ap.add_argument("--json", action="store_true", help="Вывести результат в JSON")
    args = ap.parse_args(argv)

    path = Path(args.path)
    if not path.exists():
        print(f"ERROR: file not found: {path}", file=sys.stderr)
        return 2

    try:
        full, paras, meta = load_text(path)
    except Exception as e:
        print(f"ERROR: cannot read {path}: {e}", file=sys.stderr)
        return 2

    issues = find_issues(full, paras, meta)
    errors = [i for i in issues if i[0] == "ERROR"]
    warns = [i for i in issues if i[0] == "WARN"]

    if args.json:
        import json as _json
        payload = {
            "file": str(path),
            "format": path.suffix.lower().lstrip('.'),
            "paragraphs": len(paras),
            "errors": len(errors),
            "warnings": len(warns),
            "issues": [{"severity": s, "code": c, "message": m} for s, c, m in issues],
        }
        print(_json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"FILE={path}")
        print(f"FORMAT={path.suffix.lower().lstrip('.')}")
        print(f"PARAGRAPHS={len(paras)}")
        for sev, code, msg in issues:
            print(f"{sev}\t{code}\t{msg}")
        print(f"SUMMARY\terrors={len(errors)}\twarnings={len(warns)}")
        print("RESULT=" + ("FAIL" if errors else "OK"))

    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))