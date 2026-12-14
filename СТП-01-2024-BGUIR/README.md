# СТП 01-2024 БГУИР — скилл (DOCX/ODT)

Чистый набор для оформления и проверки учебных работ БГУИР по СТП 01-2024. Поддерживает `.docx` и `.odt`.

## Состав

- `SKILL.md` — скилл (инструкция для агента/пользователя).
- `reference.md` — краткая справка по нормам.
- `practical-checks.md` — чек-лист перед сдачей.
- `scripts/stp_check.py` — проверка.
- `scripts/stp_fix_typography.py` — нормализация типографики.

## Требования

- Python 3.10+ (stdlib, без зависимостей).

## Запуск

```bash
python scripts/stp_check.py work.docx
python scripts/stp_check.py work.odt

python scripts/stp_fix_typography.py work.docx --dry-run
python scripts/stp_fix_typography.py work.docx fixed.docx --quotes
```

Перед правкой делай копию. Итоговую пагинацию/оглавление проверяй в Word/LibreOffice.