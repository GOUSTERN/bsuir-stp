# СТП БГУИР (Python) — DOCX/ODT

Новый скилл/набор инструментов для проверки оформления учебных работ БГУИР по СТП 01-2024. Поддерживает **.docx** и **.odt**.

## Состав

- `SKILL.md` — инструкция для агента/пользователя (чисто СТП).
- `reference.md` — краткая справка по нормам СТП 01-2024.
- `scripts/stp_check.py` — проверка типовых проблем.
- `scripts/stp_fix_typography.py` — безопасная нормализация типографики.

## Требования

- Python 3.10+.
- Внешние зависимости не нужны (только стандартная библиотека).

## Примеры

```bash
python scripts/stp_check.py work.docx
python scripts/stp_check.py work.odt

python scripts/stp_fix_typography.py work.docx --dry-run
python scripts/stp_fix_typography.py work.docx fixed.docx --quotes

python scripts/stp_fix_typography.py work.odt --dry-run
python scripts/stp_fix_typography.py work.odt fixed.odt
```

## Ограничения

- Скрипты проверяют текст/разметку по XML, но не заменяют визуальную проверку в Word/LibreOffice.
- Поля, точная пагинация, оглавление и номера страниц нужно проверять в редакторе.
- Перед правкой делайте копию файла.