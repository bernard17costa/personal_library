#!/usr/bin/env python3
"""
Validador, reparador e auditor para o catálogo livros.json.

Funcionalidades:
1. Repara erros comuns de sintaxe JSON (aspas duplas duplicadas como ""1988,,
   vírgulas finais antes de } ou ], truncamento no final do arquivo).
2. Normaliza ISBNs (remove caracteres invisíveis Unicode como LRM/ZWNJ, espaços,
   hífens e valida tamanho/checksum ISBN-10 e ISBN-13).
3. Detecta e corrige heuristicamente registros com campos deslocados na conversão
   do CSV (ex.: autor no campo 'titulo original', ano no campo 'editora',
   ISBN no campo 'lingua', título invertido ', Nome').
4. Identifica registros vazios, sem capa e ISBNs duplicados entre títulos distintos.
5. Exporta livros_corrigido.json e relatorio_auditoria.json.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any


INVISIBLE_CHARS_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")
YEAR_RE = re.compile(r"^(1[5-9]\d{2}|20[0-2]\d)$")
ISBN_LIKE_RE = re.compile(r"^(97[89])?\d{9}[\dXx]$")


def clean_invisible(text: str) -> str:
    """Remove caracteres Unicode invisíveis de direção/largura zero e espaços extras."""
    cleaned = INVISIBLE_CHARS_RE.sub("", text)
    cleaned = "".join(
        ch for ch in cleaned if unicodedata.category(ch) not in {"Cf", "Cc"} or ch in {"\n", "\t"}
    )
    return cleaned.strip()


def normalize_isbn(raw_isbn: Any) -> tuple[str, str | None]:
    """
    Normaliza um ISBN e retorna (isbn_limpo, motivo_problema_ou_None).
    """
    if raw_isbn is None:
        return "", "isbn_ausente"

    cleaned = clean_invisible(str(raw_isbn))
    if not cleaned:
        return "", "isbn_vazio"

    compact = re.sub(r"[\s-]+", "", cleaned).upper()

    if len(compact) == 10 and is_valid_isbn10(compact):
        return compact, None
    if len(compact) == 13 and is_valid_isbn13(compact):
        return compact, None

    if len(compact) not in (10, 13):
        return compact, f"tamanho_invalido ({len(compact)} dígitos)"
    return compact, "digito_verificador_invalido"


def is_valid_isbn10(isbn: str) -> bool:
    if not re.match(r"^\d{9}[\dX]$", isbn):
        return False
    total = 0
    for i, ch in enumerate(isbn):
        val = 10 if ch == "X" else int(ch)
        total += val * (10 - i)
    return total % 11 == 0


def is_valid_isbn13(isbn: str) -> bool:
    if not re.match(r"^\d{13}$", isbn):
        return False
    total = sum(int(ch) * (1 if i % 2 == 0 else 3) for i, ch in enumerate(isbn[:12]))
    check = (10 - (total % 10)) % 10
    return check == int(isbn[12])


def repair_raw_json_text(raw_text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """
    Tenta carregar o JSON diretamente; se falhar, aplica reparos estruturais
    comuns (aspas duplicadas, vírgulas soltas e truncamento no fim do arquivo).
    """
    repairs: list[str] = []
    text = raw_text.lstrip("\ufeff").strip()

    try:
        data = json.loads(text)
        if isinstance(data, list):
            return data, repairs
    except json.JSONDecodeError as err:
        repairs.append(f"JSON inválido originalmente: {err}")

    # 1. Corrige padrão como: "impressao": ""1988, -> "impressao": "1988",
    fixed, n_double_quotes = re.subn(
        r'(:\s*)""([^"\n,}\]]+)(\s*[,}\]])',
        r'\1"\2"\3',
        text,
    )
    if n_double_quotes:
        repairs.append(f"Corrigidas {n_double_quotes} ocorrência(s) de aspas duplas duplicadas.")
    text = fixed

    # 2. Remove vírgulas sobrando antes de } ou ]
    fixed, n_trailing = re.subn(r",(\s*[}\]])", r"\1", text)
    if n_trailing:
        repairs.append(f"Removidas {n_trailing} vírgula(s) sobrando antes de fechamento.")
    text = fixed

    # 3. Se estiver truncado no meio de um objeto/string, recua até o último objeto completo '}'
    try:
        data = json.loads(text)
        if isinstance(data, list):
            return data, repairs
    except json.JSONDecodeError:
        last_obj_end = text.rfind("}")
        if last_obj_end != -1:
            candidate = text[: last_obj_end + 1].rstrip().rstrip(",") + "\n]"
            try:
                data = json.loads(candidate)
                if isinstance(data, list):
                    repairs.append(
                        "Arquivo truncado recuperado até o último objeto completo antes do corte."
                    )
                    return data, repairs
            except json.JSONDecodeError as err2:
                raise ValueError(
                    f"Não foi possível recuperar o JSON automaticamente: {err2}"
                ) from err2

    raise ValueError("Estrutura JSON inesperada (esperada uma lista de livros).")


def looks_like_author_inverted(val: str) -> bool:
    """Ex.: 'Christie, Agatha' ou 'Jung, Carl Gustav'."""
    return bool(re.match(r"^[A-ZÀ-Ÿ][^,]{1,40},\s+[A-ZÀ-Ÿ].+", val.strip()))


def fix_shifted_fields(entry: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """
    Detecta e realinha padrões típicos de deslocamento de colunas vindos do CSV.
    """
    notes: list[str] = []
    item = {k: (clean_invisible(v) if isinstance(v, str) else v) for k, v in entry.items()}

    titulo = str(item.get("titulo", "") or "")
    titulo_orig = str(item.get("titulo original", "") or "")
    autor = str(item.get("autor", "") or "")
    tradutor = str(item.get("tradutor", "") or "")
    editora = str(item.get("editora", "") or "")
    ano = str(item.get("ano", "") or "")
    lingua = str(item.get("lingua", "") or "")

    # Caso 1: ISBN caiu no campo 'lingua'
    compact_lingua = re.sub(r"[\s-]+", "", lingua)
    if ISBN_LIKE_RE.match(compact_lingua) and not item.get("isbn"):
        item["isbn"] = compact_lingua
        item["lingua"] = ""
        notes.append(f"ISBN '{compact_lingua}' movido de 'lingua' para 'isbn'.")

    # Caso 2: 'titulo' ausente e 'titulo original' contém nome de autor ('Sobrenome, Nome')
    if not titulo and looks_like_author_inverted(titulo_orig):
        # Padrão observado: titulo='', titulo original='Christie, Agatha', autor='Cal, Stella de', editora='1956'
        if YEAR_RE.match(editora) and not ano:
            item["ano"] = editora
            item["editora"] = ""
            notes.append(f"Ano '{editora}' movido de 'editora' para 'ano'.")
        if autor and not tradutor:
            item["tradutor"] = autor
            notes.append(f"'{autor}' movido de 'autor' para 'tradutor'.")
        item["autor"] = titulo_orig
        item["titulo original"] = ""
        notes.append(f"Autor '{titulo_orig}' movido de 'titulo original' para 'autor' (título pendente).")

    # Caso 3: 'titulo' começa com vírgula (ex.: ', W. Somerset') -> parte de autor deslocado
    if titulo.startswith(","):
        fragment = titulo.lstrip(",").strip()
        if autor and not editora:
            item["editora"] = autor
            notes.append(f"Editora '{autor}' movida de 'autor' para 'editora'.")
        item["autor"] = fragment
        item["titulo"] = ""
        notes.append(f"Fragmento de autor '{fragment}' movido de 'titulo' para 'autor'.")

    return item, notes


def is_empty_record(entry: dict[str, Any]) -> bool:
    """Verifica se apenas 'isbn' está preenchido e os demais metadados estão vazios."""
    non_isbn_values = [
        str(v).strip()
        for k, v in entry.items()
        if k != "isbn" and v is not None and str(v).strip() != ""
    ]
    return len(non_isbn_values) == 0


def process_catalog(
    input_path: str | Path = "livros.json",
    output_path: str | Path = "livros_corrigido.json",
    report_path: str | Path = "relatorio_auditoria.json",
) -> dict[str, Any]:
    in_file = Path(input_path)
    raw_text = in_file.read_text(encoding="utf-8", errors="replace")

    records, syntax_repairs = repair_raw_json_text(raw_text)

    cleaned_records: list[dict[str, Any]] = []
    isbn_map: dict[str, list[dict[str, Any]]] = defaultdict(list)

    audit: dict[str, Any] = {
        "total_registros": len(records),
        "reparos_sintaxe": syntax_repairs,
        "registros_vazios": [],
        "campos_realinhados": [],
        "isbns_invalidos": [],
        "isbns_duplicados": {},
        "sem_capa": [],
    }

    for idx, raw_entry in enumerate(records):
        if not isinstance(raw_entry, dict):
            continue

        entry, shift_notes = fix_shifted_fields(raw_entry)
        if shift_notes:
            audit["campos_realinhados"].append(
                {
                    "indice": idx,
                    "titulo": entry.get("titulo", ""),
                    "autor": entry.get("autor", ""),
                    "alteracoes": shift_notes,
                }
            )

        isbn_clean, isbn_issue = normalize_isbn(entry.get("isbn", ""))
        entry["isbn"] = isbn_clean

        if isbn_issue:
            audit["isbns_invalidos"].append(
                {
                    "indice": idx,
                    "isbn_original": raw_entry.get("isbn", ""),
                    "isbn_limpo": isbn_clean,
                    "titulo": entry.get("titulo", ""),
                    "motivo": isbn_issue,
                }
            )

        if isbn_clean:
            isbn_map[isbn_clean].append(
                {
                    "indice": idx,
                    "titulo": entry.get("titulo", ""),
                    "autor": entry.get("autor", ""),
                }
            )

        if is_empty_record(entry):
            audit["registros_vazios"].append({"indice": idx, "isbn": isbn_clean})

        capa = str(entry.get("capa", "") or "").strip()
        if not capa:
            audit["sem_capa"].append(
                {
                    "indice": idx,
                    "isbn": isbn_clean,
                    "titulo": entry.get("titulo", ""),
                }
            )

        cleaned_records.append(entry)

    for isbn, occurrences in isbn_map.items():
        if len(occurrences) > 1:
            audit["isbns_duplicados"][isbn] = occurrences

    Path(output_path).write_text(
        json.dumps(cleaned_records, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    Path(report_path).write_text(
        json.dumps(audit, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    return audit


if __name__ == "__main__":
    resumo = process_catalog("livros.json", "livros_corrigido.json", "relatorio_auditoria.json")
    print(f"Total de registros processados : {resumo['total_registros']}")
    print(f"Reparos de sintaxe aplicados   : {len(resumo['reparos_sintaxe'])}")
    print(f"Registros vazios (só ISBN)     : {len(resumo['registros_vazios'])}")
    print(f"Registros com campos alinhados : {len(resumo['campos_realinhados'])}")
    print(f"ISBNs inválidos/suspeitos      : {len(resumo['isbns_invalidos'])}")
    print(f"ISBNs duplicados               : {len(resumo['isbns_duplicados'])}")
    print(f"Registros sem capa             : {len(resumo['sem_capa'])}")
