#!/usr/bin/env python3
"""
Генерация PDF-сертификатов из CSV/JSON и HTML-шаблонов (WeasyPrint).

Системные зависимости WeasyPrint: https://doc.courtbouillon.org/weasyprint/stable/first_steps.html#installation
"""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
from tqdm import tqdm

PROJECT_ROOT = Path(__file__).resolve().parent
DATA_DIR = PROJECT_ROOT / "data"
TEMPLATES_DIR = PROJECT_ROOT / "templates"
OUTPUT_DIR = PROJECT_ROOT / "output"

PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
INVALID_FILENAME_CHARS = frozenset('\\/:*?"<>|')


def _prepare_weasyprint_runtime() -> None:
    """macOS: добавить lib из Homebrew в DYLD_FALLBACK_LIBRARY_PATH (см. troubleshooting WeasyPrint)."""
    if platform.system() != "Darwin":
        return
    extra = [p for p in ("/opt/homebrew/lib", "/usr/local/lib") if Path(p).is_dir()]
    if not extra:
        return
    prev = os.environ.get("DYLD_FALLBACK_LIBRARY_PATH", "")
    parts = list(extra)
    if prev:
        parts.append(prev)
    os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = os.pathsep.join(parts)


def list_data_files() -> list[Path]:
    if not DATA_DIR.is_dir():
        return []
    return sorted(
        p for p in DATA_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in (".csv", ".json")
    )


def list_template_files() -> list[Path]:
    if not TEMPLATES_DIR.is_dir():
        return []
    return sorted(
        p for p in TEMPLATES_DIR.iterdir()
        if p.is_file() and p.suffix.lower() == ".html"
    )


def _normalize_cell(v) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "-"
    s = str(v).strip()
    return s if s else "-"


def load_csv(path: Path) -> list[dict]:
    last_err: Exception | None = None
    for encoding in ("utf-8-sig", "windows-1251"):
        try:
            df = pd.read_csv(path, encoding=encoding)
            break
        except UnicodeDecodeError as e:
            last_err = e
            continue
        except Exception as e:
            last_err = e
            if encoding == "windows-1251":
                raise
            continue
    else:
        raise ValueError(f"Не удалось прочитать CSV (кодировка): {path}") from last_err

    df = df.where(pd.notna(df), "-")
    records: list[dict] = []
    for _, row in df.iterrows():
        rec = {str(k).strip(): _normalize_cell(v) for k, v in row.items()}
        records.append(rec)
    return records


def load_json(path: Path) -> list[dict]:
    raw = path.read_bytes()
    data = None
    last_err: Exception | None = None
    for encoding in ("utf-8-sig", "utf-8", "windows-1251"):
        try:
            text = raw.decode(encoding)
            data = json.loads(text)
            break
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            last_err = e
            continue
    if data is None:
        raise ValueError(f"Не удалось прочитать JSON: {path}") from last_err

    if isinstance(data, dict) and "participants" in data:
        data = data["participants"]
    if not isinstance(data, list):
        raise ValueError(
            'JSON должен быть массивом объектов или объектом с ключом "participants".'
        )

    records: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        rec = {str(k).strip(): _normalize_cell(v) for k, v in item.items()}
        records.append(rec)
    return records


def load_participants(path: Path) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return load_csv(path)
    if suffix == ".json":
        return load_json(path)
    raise ValueError(f"Неподдерживаемый тип файла: {path}")


def render_html(template: str, record: dict) -> str:
    def repl(match: re.Match[str]) -> str:
        key = match.group(1)
        return record.get(key, "-")

    return PLACEHOLDER_RE.sub(repl, template)


def _issue_date_iso(record: dict) -> str:
    raw = record.get("issue_date", "-")
    if not raw or raw == "-":
        return datetime.now().strftime("%Y-%m-%d")
    raw = str(raw).strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return datetime.now().strftime("%Y-%m-%d")


def _sanitize_component(text: str, max_len: int = 100) -> str:
    cleaned = "".join(c if c not in INVALID_FILENAME_CHARS else "_" for c in text)
    cleaned = "_".join(cleaned.split())
    cleaned = cleaned.strip("._") or "certificate"
    return cleaned[:max_len]


def build_output_filename(record: dict) -> str:
    date_part = _issue_date_iso(record)
    name_part = _sanitize_component(record.get("full_name", "-"))
    prog_part = _sanitize_component(record.get("program", "-"))
    return f"{date_part}_{name_part}_{prog_part}.pdf"


def parse_row_selection(user_input: str, count: int) -> list[int] | None:
    s = user_input.strip().lower()
    if s == "all":
        return list(range(count))
    if "-" in s:
        parts = s.split("-", 1)
        try:
            a, b = int(parts[0].strip()), int(parts[1].strip())
        except ValueError:
            return None
        lo, hi = min(a, b), max(a, b)
        indices = [i for i in range(lo - 1, hi) if 0 <= i < count]
        return indices if indices else None
    try:
        idx = int(s) - 1
        if 0 <= idx < count:
            return [idx]
    except ValueError:
        pass
    return None


def print_numbered_list(title: str, paths: list[Path]) -> None:
    print(f"\n{title}")
    for i, p in enumerate(paths, start=1):
        print(f"  {i}. {p.name}")


def choose_index(prompt: str, paths: list[Path]) -> Path:
    while True:
        raw = input(prompt).strip()
        try:
            n = int(raw)
            if 1 <= n <= len(paths):
                return paths[n - 1]
        except ValueError:
            pass
        print(f"Неверный номер. Введите от 1 до {len(paths)}.")


def print_records_preview(records: list[dict]) -> None:
    print("\nЗаписи (номер — ФИО — программа):")
    for i, r in enumerate(records, start=1):
        name = r.get("full_name", "-")
        prog = r.get("program", "-")
        print(f"  {i}. {name} — {prog}")
    print('\nВыбор: один номер, диапазон (например 2-5) или all.')


def generate_pdf(html_str: str, out_path: Path) -> None:
    try:
        from weasyprint import HTML
    except OSError as exc:
        hint = ""
        if platform.system() == "Darwin":
            hint = (
                "На macOS установите нативные зависимости, затем перезапустите скрипт:\n"
                "  brew install weasyprint\n"
                "Если библиотеки уже стоят, но ошибка остаётся, запустите из терминала:\n"
                "  export DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib:$DYLD_FALLBACK_LIBRARY_PATH\n"
                "(на Intel Mac вместо /opt/homebrew/lib используйте /usr/local/lib)\n\n"
            )
        print(
            "WeasyPrint не смог загрузить системные библиотеки (Pango, GObject и др.).\n"
            f"{hint}"
            "Документация: https://doc.courtbouillon.org/weasyprint/stable/first_steps.html#installation",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc

    out_path.parent.mkdir(parents=True, exist_ok=True)
    HTML(string=html_str, base_url=str(PROJECT_ROOT)).write_pdf(str(out_path))


def try_open_file(path: Path) -> None:
    system = platform.system()
    try:
        if system == "Darwin":
            subprocess.run(["open", str(path)], check=False)
        elif system == "Windows":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.run(["xdg-open", str(path)], check=False)
    except OSError:
        pass


def main() -> int:
    _prepare_weasyprint_runtime()
    data_files = list_data_files()
    template_files = list_template_files()

    if not data_files:
        print(f"В папке {DATA_DIR} нет файлов .csv или .json.", file=sys.stderr)
        return 1
    if not template_files:
        print(f"В папке {TEMPLATES_DIR} нет файлов .html.", file=sys.stderr)
        return 1

    print("=== Генератор PDF-сертификатов ===")
    print_numbered_list("Файлы данных (data/):", data_files)
    print_numbered_list("Шаблоны (templates/):", template_files)
    data_path = choose_index("Номер файла данных: ", data_files)
    template_path = choose_index("Номер шаблона: ", template_files)

    try:
        records = load_participants(data_path)
    except Exception as e:
        print(f"Ошибка чтения данных: {e}", file=sys.stderr)
        return 1

    if not records:
        print("В файле данных нет записей.", file=sys.stderr)
        return 1

    print_records_preview(records)
    while True:
        choice = input("Ваш выбор: ").strip()
        indices = parse_row_selection(choice, len(records))
        if indices is not None:
            break
        print("Неверный ввод. Укажите номер, диапазон (например 2-5) или all.")

    template_html = template_path.read_text(encoding="utf-8")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    created: list[Path] = []
    selected = [records[i] for i in indices]
    for rec in tqdm(selected, desc="Генерация PDF", unit="файл"):
        html_out = render_html(template_html, rec)
        fname = build_output_filename(rec)
        out_path = OUTPUT_DIR / fname
        generate_pdf(html_out, out_path)
        created.append(out_path)

    out_abs = OUTPUT_DIR.resolve()
    print(f"\nГотово. Создано файлов: {len(created)}")
    print(f"Папка вывода: {out_abs}")

    if created:
        ans = input("\nОткрыть первый PDF? [y/N]: ").strip().lower()
        if ans in ("y", "yes", "д", "да"):
            try_open_file(created[0])

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
