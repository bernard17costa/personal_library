#!/usr/bin/env python3
"""
Script unificado para reparar, auditar e atualizar o catálogo livros.json
via Google Books e Open Library (incluindo extração e tradução de gênero
literário/temático para português), pronto para execução local ou em GitHub Actions.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any

import requests

ARQUIVO_JSON = os.getenv("ARQUIVO_JSON", "livros.json")
ARQUIVO_RELATORIO = os.getenv("ARQUIVO_RELATORIO", "relatorio_auditoria.json")

CAMPOS_ORDENADOS = (
    "isbn",
    "titulo",
    "titulo original",
    "autor",
    "tradutor",
    "editora",
    "publicacao",
    "impressao",
    "genero",
    "edicao",
    "lingua",
    "emprestado",
    "capa",
)

INVISIBLE_CHARS_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")
YEAR_RE = re.compile(r"^(1[5-9]\d{2}|20[0-2]\d)$")
ISBN_LIKE_RE = re.compile(r"^(97[89])?\d{9}[\dXx]$")

# Mapeamento padronizado (inglês/variações -> português) ordenado do mais específico ao mais geral
MAPA_GENEROS_PT: tuple[tuple[str, str], ...] = (
    # Ficção e literatura
    ("science fiction", "Ficção científica"),
    ("ficção científica", "Ficção científica"),
    ("ficcao cientifica", "Ficção científica"),
    ("fantasy", "Fantasia"),
    ("fantasia", "Fantasia"),
    ("horror", "Terror"),
    ("terror", "Terror"),
    ("detective", "Ficção policial"),
    ("mystery", "Mistério e suspense"),
    ("thriller", "Suspense"),
    ("suspense", "Suspense"),
    ("crime", "Ficção policial"),
    ("historical fiction", "Ficção histórica"),
    ("literary fiction", "Ficção literária"),
    ("short stories", "Contos"),
    ("contos", "Contos"),
    ("novels", "Romance"),
    ("novel", "Romance"),
    ("romance", "Romance"),
    ("fiction", "Ficção"),
    ("ficção", "Ficção"),
    ("ficcao", "Ficção"),
    ("poetry", "Poesia"),
    ("poesia", "Poesia"),
    ("drama", "Teatro"),
    ("theater", "Teatro"),
    ("theatre", "Teatro"),
    ("plays", "Teatro"),
    ("comics", "Histórias em quadrinhos"),
    ("graphic novels", "Histórias em quadrinhos"),
    ("literary criticism", "Crítica literária"),
    ("crítica literária", "Crítica literária"),
    ("literature", "Literatura"),
    ("literatura", "Literatura"),
    # Ciências exatas e naturais
    ("quantum mechanics", "Física"),
    ("quantum theory", "Física"),
    ("electrodynamics", "Física"),
    ("relativity", "Física"),
    ("physics", "Física"),
    ("física", "Física"),
    ("fisica", "Física"),
    ("mathematics", "Matemática"),
    ("matemática", "Matemática"),
    ("matematica", "Matemática"),
    ("statistics", "Estatística"),
    ("estatística", "Estatística"),
    ("estatistica", "Estatística"),
    ("chemistry", "Química"),
    ("química", "Química"),
    ("quimica", "Química"),
    ("biology", "Biologia"),
    ("biologia", "Biologia"),
    ("astronomy", "Astronomia"),
    ("astronomia", "Astronomia"),
    ("computer science", "Ciência da computação"),
    ("computers", "Computação"),
    ("artificial intelligence", "Inteligência artificial"),
    ("science", "Ciências"),
    ("ciências", "Ciências"),
    ("ciencias", "Ciências"),
    # Ciências humanas, filosofia, psicologia, medicina
    ("neuroscience", "Neurociência"),
    ("neurociência", "Neurociência"),
    ("neurociencia", "Neurociência"),
    ("cognitive", "Ciência cognitiva"),
    ("psychology", "Psicologia"),
    ("psicologia", "Psicologia"),
    ("psychoanalysis", "Psicanálise"),
    ("psicanálise", "Psicanálise"),
    ("psicanalise", "Psicanálise"),
    ("medical", "Medicina"),
    ("medicine", "Medicina"),
    ("medicina", "Medicina"),
    ("health & fitness", "Saúde"),
    ("linguistics", "Linguística"),
    ("linguística", "Linguística"),
    ("linguistica", "Linguística"),
    ("language arts", "Linguagem e linguística"),
    ("semiotics", "Semiótica"),
    ("philosophy", "Filosofia"),
    ("filosofia", "Filosofia"),
    ("logic", "Lógica"),
    ("lógica", "Lógica"),
    ("ethics", "Ética"),
    ("ética", "Ética"),
    ("epistemology", "Epistemologia"),
    ("sociology", "Sociologia"),
    ("sociologia", "Sociologia"),
    ("anthropology", "Antropologia"),
    ("antropologia", "Antropologia"),
    ("political science", "Ciência política"),
    ("politics", "Política"),
    ("política", "Política"),
    ("economics", "Economia"),
    ("economia", "Economia"),
    ("history", "História"),
    ("história", "História"),
    ("historia", "História"),
    ("biography", "Biografia"),
    ("autobiography", "Biografia"),
    ("biografia", "Biografia"),
    ("education", "Educação"),
    ("educação", "Educação"),
    ("law", "Direito"),
    ("direito", "Direito"),
    ("religion", "Religião"),
    ("religião", "Religião"),
    ("art", "Artes"),
    ("artes", "Artes"),
    ("music", "Música"),
    ("música", "Música"),
    ("essays", "Ensaios"),
    ("ensaios", "Ensaios"),
    ("nonfiction", "Não ficção"),
    ("non-fiction", "Não ficção"),
    ("não ficção", "Não ficção"),
    ("nao ficcao", "Não ficção"),
)


def limpar_invisiveis(texto: str) -> str:
    """Remove caracteres Unicode invisíveis de direção/largura zero e espaços extras."""
    limpo = INVISIBLE_CHARS_RE.sub("", texto)
    limpo = "".join(
        ch for ch in limpo if unicodedata.category(ch) not in {"Cf", "Cc"} or ch in {"\n", "\t"}
    )
    return limpo.strip()


def extrair_ano(valor_data: Any) -> str:
    """Extrai apenas o ano (4 dígitos, ex.: 1990) de datas como '1990-05', 'May 1990' ou '1990'."""
    if valor_data is None:
        return ""
    texto = limpar_invisiveis(str(valor_data))
    if not texto:
        return ""
    match = re.search(r"\b(1[0-9]{3}|20[0-2][0-9])\b", texto)
    if match:
        return match.group(1)
    return texto


def normalizar_isbn(raw_isbn: Any) -> tuple[str, str | None]:
    """
    Normaliza um ISBN e retorna (isbn_limpo, motivo_problema_ou_None).
    Aceita ISBN-10 ou ISBN-13 com dígito verificador válido.
    """
    if raw_isbn is None:
        return "", "isbn_ausente"

    limpo_str = limpar_invisiveis(str(raw_isbn))
    if not limpo_str or limpo_str == "--":
        return "", "isbn_vazio"

    compacto = re.sub(r"[\s-]+", "", limpo_str).upper()

    if len(compacto) == 10 and is_valid_isbn10(compacto):
        return compacto, None
    if len(compacto) == 13 and is_valid_isbn13(compacto):
        return compacto, None

    if len(compacto) not in (10, 13):
        return compacto, f"tamanho_invalido ({len(compacto)} dígitos)"
    return compacto, "digito_verificador_invalido"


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


def reparar_json_bruto(raw_text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """
    Tenta carregar o JSON diretamente; se falhar, aplica reparos estruturais
    comuns (aspas duplicadas, vírgulas soltas e truncamento no fim do arquivo).
    """
    reparos: list[str] = []
    texto = raw_text.lstrip("\ufeff").strip()

    try:
        data = json.loads(texto)
        if isinstance(data, list):
            return data, reparos
    except json.JSONDecodeError as err:
        reparos.append(f"JSON inválido originalmente: {err}")

    fixado, n_aspas = re.subn(
        r'(:\s*)""([^"\n,}\]]+)(\s*[,}\]])',
        r'\1"\2"\3',
        texto,
    )
    if n_aspas:
        reparos.append(f"Corrigidas {n_aspas} ocorrência(s) de aspas duplas duplicadas.")
    texto = fixado

    fixado, n_virgulas = re.subn(r",(\s*[}\]])", r"\1", texto)
    if n_virgulas:
        reparos.append(f"Removidas {n_virgulas} vírgula(s) sobrando antes de fechamento.")
    texto = fixado

    try:
        data = json.loads(texto)
        if isinstance(data, list):
            return data, reparos
    except json.JSONDecodeError:
        ultimo_fim_obj = texto.rfind("}")
        if ultimo_fim_obj != -1:
            candidato = texto[: ultimo_fim_obj + 1].rstrip().rstrip(",") + "\n]"
            try:
                data = json.loads(candidato)
                if isinstance(data, list):
                    reparos.append(
                        "Arquivo truncado recuperado até o último objeto completo antes do corte."
                    )
                    return data, reparos
            except json.JSONDecodeError as err2:
                raise ValueError(
                    f"Não foi possível recuperar o JSON automaticamente: {err2}"
                ) from err2

    raise ValueError("Estrutura JSON inesperada (esperada uma lista de livros).")


def parece_autor_invertido(val: str) -> bool:
    """Ex.: 'Christie, Agatha' ou 'Jung, Carl Gustav'."""
    return bool(re.match(r"^[A-ZÀ-Ÿ][^,]{1,40},\s+[A-ZÀ-Ÿ].+", val.strip()))


def alinhar_campos_deslocados(entry: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """
    Detecta e realinha padrões típicos de deslocamento de colunas vindos do CSV.
    """
    notas: list[str] = []
    item: dict[str, Any] = {
        k: (limpar_invisiveis(v) if isinstance(v, str) else v) for k, v in entry.items()
    }

    for campo in CAMPOS_ORDENADOS:
        if campo not in item or item[campo] is None:
            item[campo] = ""

    titulo = str(item.get("titulo", "") or "")
    titulo_orig = str(item.get("titulo original", "") or "")
    autor = str(item.get("autor", "") or "")
    tradutor = str(item.get("tradutor", "") or "")
    editora = str(item.get("editora", "") or "")
    publicacao = str(item.get("publicacao", "") or "")
    lingua = str(item.get("lingua", "") or "")

    compacto_lingua = re.sub(r"[\s-]+", "", lingua).upper()
    if ISBN_LIKE_RE.match(compacto_lingua) and not str(item.get("isbn", "")).strip():
        item["isbn"] = compacto_lingua
        item["lingua"] = ""
        notas.append(f"ISBN '{compacto_lingua}' movido de 'lingua' para 'isbn'.")

    if not titulo and parece_autor_invertido(titulo_orig):
        if YEAR_RE.match(editora) and not publicacao:
            item["publicacao"] = editora
            item["editora"] = ""
            notas.append(f"Ano '{editora}' movido de 'editora' para 'publicacao'.")
        if autor and not tradutor:
            item["tradutor"] = autor
            notas.append(f"'{autor}' movido de 'autor' para 'tradutor'.")
        item["autor"] = titulo_orig
        item["titulo original"] = ""
        notas.append(
            f"Autor '{titulo_orig}' movido de 'titulo original' para 'autor' (título pendente)."
        )

    if titulo.startswith(","):
        fragmento = titulo.lstrip(",").strip()
        if autor and not editora:
            item["editora"] = autor
            notas.append(f"Editora '{autor}' movida de 'autor' para 'editora'.")
        item["autor"] = fragmento
        item["titulo"] = ""
        notas.append(f"Fragmento de autor '{fragmento}' movido de 'titulo' para 'autor'.")

    return item, notas


def preencher_titulo_original_sem_tradutor(livro: dict[str, Any]) -> bool:
    """
    Se o livro não tiver tradutor, possui título preenchido e ainda não tem
    'titulo original', copia o valor de 'titulo' para 'titulo original'.
    """
    tradutor = str(livro.get("tradutor", "") or "").strip()
    titulo = str(livro.get("titulo", "") or "").strip()
    titulo_original = str(livro.get("titulo original", "") or "").strip()

    if not tradutor and titulo and not titulo_original:
        livro["titulo original"] = titulo
        return True
    return False


def registro_esta_vazio(entry: dict[str, Any]) -> bool:
    """Verifica se apenas 'isbn' está preenchido e os demais metadados estão vazios."""
    outros_valores = [
        str(v).strip()
        for k, v in entry.items()
        if k != "isbn" and v is not None and str(v).strip() != ""
    ]
    return len(outros_valores) == 0


def isbn13_para_isbn10(isbn13: str) -> str | None:
    """Converte um ISBN-13 com prefixo 978 para ISBN-10 calculando o dígito verificador mod 11."""
    limpo = "".join(ch for ch in str(isbn13) if ch.isdigit())
    if len(limpo) != 13 or not limpo.startswith("978"):
        return None

    corpo = limpo[3:12]
    soma = sum((10 - i) * int(digito) for i, digito in enumerate(corpo))
    resto = (11 - (soma % 11)) % 11
    digito_verificador = "X" if resto == 10 else str(resto)
    return corpo + digito_verificador


def formatar_multiplos_nomes(string_nomes: str) -> str:
    if not string_nomes:
        return ""
    nomes = string_nomes.replace(" e ", ", ").split(",")
    nomes_limpos = [n.strip() for n in nomes if n.strip()]

    formatados = []
    for nome_atual in nomes_limpos:
        partes = nome_atual.split()
        if len(partes) > 1 and "," not in nome_atual:
            sobrenome = partes[-1]
            nome = " ".join(partes[:-1])
            formatados.append(f"{sobrenome}, {nome}")
        else:
            formatados.append(nome_atual)

    return "; ".join(formatados)


def classificar_por_cdd(cdd_lista: list[str]) -> str:
    """Inferência auxiliar de gênero/área em português a partir da CDD (Dewey)."""
    for codigo in cdd_lista:
        limpo = limpar_invisiveis(str(codigo))
        match = re.match(r"^(\d{3})", limpo)
        if not match:
            continue
        num = int(match.group(1))
        if 100 <= num <= 129 or 140 <= num <= 149 or 160 <= num <= 199:
            return "Filosofia"
        if 130 <= num <= 139 or 150 <= num <= 159:
            return "Psicologia"
        if 200 <= num <= 299:
            return "Religião"
        if 300 <= num <= 309:
            return "Sociologia"
        if 320 <= num <= 329:
            return "Ciência política"
        if 330 <= num <= 339:
            return "Economia"
        if 340 <= num <= 349:
            return "Direito"
        if 370 <= num <= 379:
            return "Educação"
        if 400 <= num <= 499:
            return "Linguística"
        if 510 <= num <= 519:
            return "Matemática"
        if 520 <= num <= 529:
            return "Astronomia"
        if 530 <= num <= 539:
            return "Física"
        if 540 <= num <= 549:
            return "Química"
        if 570 <= num <= 579:
            return "Biologia"
        if 610 <= num <= 619:
            return "Medicina"
        if 700 <= num <= 779:
            return "Artes"
        if 780 <= num <= 789:
            return "Música"
        if 800 <= num <= 899:
            if ".1" in limpo:
                return "Poesia"
            if ".2" in limpo:
                return "Teatro"
            if ".3" in limpo:
                return "Ficção"
            if ".4" in limpo:
                return "Ensaios"
            return "Literatura"
        if 900 <= num <= 919 or 930 <= num <= 999:
            return "História"
        if 920 <= num <= 929:
            return "Biografia"
    return ""


def classificar_por_lcc(lcc_lista: list[str]) -> str:
    """Inferência auxiliar de gênero/área em português a partir da LCC."""
    for codigo in lcc_lista:
        limpo = limpar_invisiveis(str(codigo)).upper()
        if limpo.startswith(("BD", "BH", "BJ")) or re.match(r"^B\d", limpo):
            return "Filosofia"
        if limpo.startswith("BF"):
            return "Psicologia"
        if limpo.startswith(("BL", "BM", "BP", "BQ", "BR", "BS", "BT", "BV", "BX")):
            return "Religião"
        if limpo.startswith(("HM", "HN", "HQ", "HT", "HV")):
            return "Sociologia"
        if limpo.startswith("GN"):
            return "Antropologia"
        if limpo.startswith(("HB", "HC", "HD", "HE", "HF", "HG", "HJ")):
            return "Economia"
        if limpo.startswith(("J", "JA", "JC", "JF", "JK", "JL", "JN", "JQ", "JZ")):
            return "Ciência política"
        if limpo.startswith("K"):
            return "Direito"
        if limpo.startswith("L"):
            return "Educação"
        if limpo.startswith("M"):
            return "Música"
        if limpo.startswith("N"):
            return "Artes"
        if re.match(r"^P(\d|$)", limpo):
            return "Linguística"
        if limpo.startswith(("PA", "PB", "PC", "PD", "PE", "PF", "PG", "PH", "PJ", "PK", "PL", "PM", "PN", "PQ", "PR", "PS", "PT", "PZ")):
            return "Literatura"
        if limpo.startswith("QA"):
            return "Matemática"
        if limpo.startswith("QB"):
            return "Astronomia"
        if limpo.startswith("QC"):
            return "Física"
        if limpo.startswith("QD"):
            return "Química"
        if limpo.startswith(("QH", "QK", "QL", "QM", "QP", "QR")):
            return "Biologia"
        if limpo.startswith("R"):
            return "Medicina"
        if limpo.startswith(("C", "D", "E", "F")):
            return "História"
    return ""


def traduzir_categoria_para_pt(termo: str) -> str:
    """
    Mapeia uma categoria/assunto bruto para português padronizado; se não estiver no
    dicionário, traduz via endpoint público do Google Translate e capitaliza.
    """
    limpo = limpar_invisiveis(termo)
    if not limpo:
        return ""

    # Quebra caminhos hierárquicos como "Fiction / Literary" ou "Science -- Physics"
    partes = [p.strip() for p in re.split(r"[/|>]|--", limpo) if p.strip()]
    candidatos = list(reversed(partes)) + [limpo]

    for cand in candidatos:
        cand_lower = cand.lower()
        for chave, rotulo_pt in MAPA_GENEROS_PT:
            if chave in cand_lower:
                return rotulo_pt

    # Fallback: tradução automática de termos não mapeados para português
    alvo = partes[-1] if partes else limpo
    try:
        resp = requests.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "auto", "tl": "pt", "dt": "t", "q": alvo},
            timeout=8,
        )
        if resp.status_code == 200:
            payload = resp.json()
            traduzido = "".join(seg[0] for seg in payload[0] if seg and seg[0]).strip()
            if traduzido:
                return traduzido[0].upper() + traduzido[1:]
    except Exception:
        pass

    return alvo[0].upper() + alvo[1:]


def determinar_genero_pt(
    categorias_brutas: list[str],
    cdd_lista: list[str] | None = None,
    lcc_lista: list[str] | None = None,
) -> str:
    """
    Combina assuntos/categorias das APIs e classificações sistemáticas (CDD/LCC)
    para retornar o gênero/área em português.
    """
    # 1. Tenta match direto no dicionário padronizado pelos assuntos/categorias
    for cat in categorias_brutas:
        limpo = limpar_invisiveis(str(cat))
        if not limpo:
            continue
        partes = [p.strip() for p in re.split(r"[/|>]|--", limpo) if p.strip()]
        for cand in list(reversed(partes)) + [limpo]:
            cand_lower = cand.lower()
            for chave, rotulo_pt in MAPA_GENEROS_PT:
                if chave in cand_lower:
                    return rotulo_pt

    # 2. Tenta classificação sistemática CDD ou LCC
    if cdd_lista:
        por_cdd = classificar_por_cdd(cdd_lista)
        if por_cdd:
            return por_cdd

    if lcc_lista:
        por_lcc = classificar_por_lcc(lcc_lista)
        if por_lcc:
            return por_lcc

    # 3. Traduz o primeiro assunto/categoria válido encontrado
    for cat in categorias_brutas:
        traduzido = traduzir_categoria_para_pt(str(cat))
        if traduzido:
            return traduzido

    return ""


def buscar_google_books(codigo_isbn: str) -> dict[str, Any] | None:
    url = f"https://www.googleapis.com/books/v1/volumes?q=isbn:{codigo_isbn}"
    try:
        response = requests.get(url, timeout=10)
        if response.status_code == 200:
            data = response.json()
            if "items" in data and data["items"]:
                info = data["items"][0].get("volumeInfo", {})
                autor_bruto = ", ".join(info.get("authors", []))
                categorias = [str(c) for c in info.get("categories", []) if c]
                return {
                    "titulo": info.get("title", ""),
                    "autor": formatar_multiplos_nomes(autor_bruto),
                    "editora": info.get("publisher", ""),
                    "publicacao": extrair_ano(info.get("publishedDate", "")),
                    "lingua": info.get("language", "").upper(),
                    "capa": info.get("imageLinks", {}).get("thumbnail", ""),
                    "categorias": categorias,
                    "cdd": [],
                    "lcc": [],
                }
    except Exception:
        pass
    return None


def buscar_open_library_edicao(codigo_isbn: str) -> dict[str, Any]:
    """Consulta o endpoint de edição da Open Library (/isbn/{isbn}.json) para CDD, LCC e subjects."""
    url = f"https://openlibrary.org/isbn/{codigo_isbn}.json"
    try:
        response = requests.get(url, timeout=10)
        if response.status_code == 200:
            data = response.json()
            subjects = [str(s) for s in data.get("subjects", []) if s]
            cdd = [str(c) for c in data.get("dewey_decimal_class", []) if c]
            lcc = [str(c) for c in data.get("lc_classifications", []) if c]

            # Se a edição não tiver subjects, tenta buscar na obra (/works/OL...W.json)
            if not subjects and data.get("works"):
                work_key = data["works"][0].get("key", "")
                if work_key:
                    w_resp = requests.get(f"https://openlibrary.org{work_key}.json", timeout=10)
                    if w_resp.status_code == 200:
                        w_data = w_resp.json()
                        subjects = [str(s) for s in w_data.get("subjects", []) if s]

            return {"categorias": subjects, "cdd": cdd, "lcc": lcc}
    except Exception:
        pass
    return {"categorias": [], "cdd": [], "lcc": []}


def buscar_open_library(codigo_isbn: str) -> dict[str, Any] | None:
    url = f"https://openlibrary.org/api/books?bibkeys=ISBN:{codigo_isbn}&jscmd=data&format=json"
    edicao_extra = buscar_open_library_edicao(codigo_isbn)
    try:
        response = requests.get(url, timeout=10)
        if response.status_code == 200:
            data = response.json()
            chave = f"ISBN:{codigo_isbn}"
            if chave in data:
                info = data[chave]
                autores_lista = [a.get("name", "") for a in info.get("authors", [])]
                autor_bruto = ", ".join(autores_lista)
                editoras = ", ".join(e.get("name", "") for e in info.get("publishers", []))
                capa = info.get("cover", {}).get("medium", "")
                subjects_api = [
                    s.get("name", "") if isinstance(s, dict) else str(s)
                    for s in info.get("subjects", [])
                ]
                categorias = [s for s in subjects_api if s] or edicao_extra["categorias"]
                classifications = info.get("classifications", {})
                cdd = classifications.get("dewey_decimal_class", []) or edicao_extra["cdd"]
                lcc = classifications.get("lc_classifications", []) or edicao_extra["lcc"]
                return {
                    "titulo": info.get("title", ""),
                    "autor": formatar_multiplos_nomes(autor_bruto),
                    "editora": editoras,
                    "publicacao": extrair_ano(info.get("publish_date", "")),
                    "lingua": "",
                    "capa": capa,
                    "categorias": categorias,
                    "cdd": cdd,
                    "lcc": lcc,
                }
    except Exception:
        pass

    if edicao_extra["categorias"] or edicao_extra["cdd"] or edicao_extra["lcc"]:
        return {
            "titulo": "",
            "autor": "",
            "editora": "",
            "publicacao": "",
            "lingua": "",
            "capa": "",
            "categorias": edicao_extra["categorias"],
            "cdd": edicao_extra["cdd"],
            "lcc": edicao_extra["lcc"],
        }
    return None


def buscar_em_apis(codigo_isbn: str) -> dict[str, Any] | None:
    dados_gb = buscar_google_books(codigo_isbn)
    dados_ol = buscar_open_library(codigo_isbn)

    if not dados_gb and not dados_ol:
        return None

    base = dict(dados_gb or {})
    if not base:
        base = dict(dados_ol or {})
    elif dados_ol:
        for campo in ("titulo", "autor", "editora", "publicacao", "lingua", "capa"):
            if not base.get(campo) and dados_ol.get(campo):
                base[campo] = dados_ol[campo]
        base["categorias"] = list(
            dict.fromkeys((base.get("categorias") or []) + (dados_ol.get("categorias") or []))
        )
        base["cdd"] = list(dict.fromkeys((base.get("cdd") or []) + (dados_ol.get("cdd") or [])))
        base["lcc"] = list(dict.fromkeys((base.get("lcc") or []) + (dados_ol.get("lcc") or [])))

    base["genero"] = determinar_genero_pt(
        base.get("categorias") or [],
        base.get("cdd") or [],
        base.get("lcc") or [],
    )
    return base


def buscar_dados_isbn(isbn_limpo: str) -> dict[str, Any] | None:
    if not isbn_limpo:
        return None

    dados = buscar_em_apis(isbn_limpo)
    if dados and (dados.get("titulo") or dados.get("capa") or dados.get("genero")):
        return dados

    isbn10 = isbn13_para_isbn10(isbn_limpo)
    if isbn10 and isbn10 != isbn_limpo:
        print(f"-> Tentando fallback com ISBN-10: {isbn10}...")
        dados_10 = buscar_em_apis(isbn10)
        if dados_10:
            if dados:
                for k in ("titulo", "autor", "editora", "publicacao", "lingua", "capa", "genero"):
                    if not dados.get(k) and dados_10.get(k):
                        dados[k] = dados_10[k]
                return dados
            return dados_10

    return dados


def ordenar_campos_livro(livro: dict[str, Any]) -> dict[str, Any]:
    ordenado = {campo: livro.get(campo, "") for campo in CAMPOS_ORDENADOS}
    for chave, valor in livro.items():
        if chave not in ordenado:
            ordenado[chave] = valor
    return ordenado


def main() -> None:
    caminho_json = Path(ARQUIVO_JSON)
    if not caminho_json.exists():
        print(f"Arquivo {ARQUIVO_JSON} não encontrado.")
        return

    raw_text = caminho_json.read_text(encoding="utf-8", errors="replace")

    try:
        livros_brutos, reparos_sintaxe = reparar_json_bruto(raw_text)
    except ValueError as err:
        print(f"Erro crítico ao ler {ARQUIVO_JSON}: {err}")
        raise SystemExit(1) from err

    atualizado = len(reparos_sintaxe) > 0
    livros: list[dict[str, Any]] = []
    ocorrencias_isbn: dict[str, list[dict[str, Any]]] = defaultdict(list)

    auditoria: dict[str, Any] = {
        "total_registros": len(livros_brutos),
        "reparos_sintaxe": reparos_sintaxe,
        "campos_realinhados": [],
        "titulos_originais_preenchidos": 0,
        "generos_preenchidos": 0,
        "isbns_invalidos": [],
        "isbns_duplicados": {},
        "registros_vazios": [],
        "sem_capa_apos_busca": [],
        "sem_genero_apos_busca": [],
    }

    for idx, item_bruto in enumerate(livros_brutos):
        if not isinstance(item_bruto, dict):
            atualizado = True
            continue

        chaves_originais = list(item_bruto.keys())
        livro, notas_alinhamento = alinhar_campos_deslocados(item_bruto)
        if notas_alinhamento:
            atualizado = True
            auditoria["campos_realinhados"].append(
                {
                    "indice": idx,
                    "titulo": livro.get("titulo", ""),
                    "autor": livro.get("autor", ""),
                    "alteracoes": notas_alinhamento,
                }
            )

        # Se um gênero já estava preenchido manualmente em outro idioma, normaliza para PT
        genero_existente = str(livro.get("genero", "") or "").strip()
        if genero_existente:
            genero_normalizado = traduzir_categoria_para_pt(genero_existente)
            if genero_normalizado and genero_normalizado != genero_existente:
                livro["genero"] = genero_normalizado
                atualizado = True

        isbn_limpo, motivo_invalido = normalizar_isbn(livro.get("isbn", ""))
        if livro.get("isbn") != isbn_limpo:
            livro["isbn"] = isbn_limpo
            atualizado = True

        if motivo_invalido:
            auditoria["isbns_invalidos"].append(
                {
                    "indice": idx,
                    "isbn_original": item_bruto.get("isbn", ""),
                    "isbn_limpo": isbn_limpo,
                    "titulo": livro.get("titulo", ""),
                    "motivo": motivo_invalido,
                }
            )

        if isbn_limpo:
            ocorrencias_isbn[isbn_limpo].append(
                {
                    "indice": idx,
                    "titulo": livro.get("titulo", ""),
                    "autor": livro.get("autor", ""),
                }
            )

        if not isbn_limpo:
            if preencher_titulo_original_sem_tradutor(livro):
                atualizado = True
                auditoria["titulos_originais_preenchidos"] += 1
            livro_ordenado = ordenar_campos_livro(livro)
            if list(livro_ordenado.keys()) != chaves_originais:
                atualizado = True
            livros.append(livro_ordenado)
            if not str(livro_ordenado.get("genero", "")).strip():
                auditoria["sem_genero_apos_busca"].append(
                    {"indice": idx, "isbn": "", "titulo": livro_ordenado.get("titulo", "")}
                )
            continue

        titulo_vazio = not str(livro.get("titulo", "")).strip()
        capa_vazia = not str(livro.get("capa", "")).strip()
        genero_vazio = not str(livro.get("genero", "")).strip()

        if titulo_vazio or capa_vazia or genero_vazio:
            print(f"Buscando dados/capa/gênero para o ISBN: {isbn_limpo}...")
            dados = buscar_dados_isbn(isbn_limpo)

            if dados:
                if titulo_vazio and dados.get("titulo"):
                    livro["titulo"] = dados["titulo"]
                    atualizado = True

                if not str(livro.get("autor", "")).strip() and dados.get("autor"):
                    livro["autor"] = dados["autor"]
                    atualizado = True

                if not str(livro.get("editora", "")).strip() and dados.get("editora"):
                    livro["editora"] = dados["editora"]
                    atualizado = True

                if not str(livro.get("publicacao", "")).strip() and dados.get("publicacao"):
                    livro["publicacao"] = extrair_ano(dados["publicacao"])
                    atualizado = True

                if not str(livro.get("lingua", "")).strip() and dados.get("lingua"):
                    livro["lingua"] = dados["lingua"]
                    atualizado = True

                if dados.get("capa") and dados["capa"] != livro.get("capa", ""):
                    livro["capa"] = dados["capa"]
                    atualizado = True

                if genero_vazio and dados.get("genero"):
                    livro["genero"] = dados["genero"]
                    atualizado = True
                    auditoria["generos_preenchidos"] += 1

                print(
                    f"-> Sucesso para o ISBN: {isbn_limpo} "
                    f"(Gênero: {livro.get('genero') or 'não identificado'})"
                )
            else:
                print(f"-> Aviso: ISBN {isbn_limpo} não encontrado nas APIs.")

        if preencher_titulo_original_sem_tradutor(livro):
            atualizado = True
            auditoria["titulos_originais_preenchidos"] += 1

        livro_ordenado = ordenar_campos_livro(livro)
        if list(livro_ordenado.keys()) != chaves_originais:
            atualizado = True
        livros.append(livro_ordenado)

        if registro_esta_vazio(livro_ordenado):
            auditoria["registros_vazios"].append({"indice": idx, "isbn": isbn_limpo})

        if not str(livro_ordenado.get("capa", "")).strip():
            auditoria["sem_capa_apos_busca"].append(
                {
                    "indice": idx,
                    "isbn": isbn_limpo,
                    "titulo": livro_ordenado.get("titulo", ""),
                }
            )

        if not str(livro_ordenado.get("genero", "")).strip():
            auditoria["sem_genero_apos_busca"].append(
                {
                    "indice": idx,
                    "isbn": isbn_limpo,
                    "titulo": livro_ordenado.get("titulo", ""),
                }
            )

    for isbn_key, itens in ocorrencias_isbn.items():
        if len(itens) > 1:
            auditoria["isbns_duplicados"][isbn_key] = itens

    if auditoria["isbns_duplicados"]:
        print(
            f"⚠️ Aviso: {len(auditoria['isbns_duplicados'])} ISBN(s) duplicado(s) "
            f"encontrado(s) em {ARQUIVO_JSON}:"
        )
        for isbn_key, itens in auditoria["isbns_duplicados"].items():
            locais = ", ".join(
                f"item #{item['indice'] + 1} ['{item['titulo'] or '(sem título)'}']"
                for item in itens
            )
            print(f"   - {isbn_key}: {len(itens)} ocorrências -> {locais}")

    if atualizado:
        caminho_json.write_text(
            json.dumps(livros, ensure_ascii=False, indent=4) + "\n",
            encoding="utf-8",
        )
        print("Base de dados atualizada com sucesso!")
    else:
        print("Nenhum livro precisou de atualização.")

    Path(ARQUIVO_RELATORIO).write_text(
        json.dumps(auditoria, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Relatório de auditoria salvo em {ARQUIVO_RELATORIO}.")


if __name__ == "__main__":
    main()
