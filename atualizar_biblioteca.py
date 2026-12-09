#!/usr/bin/env python3
"""
Script unificado para reparar, auditar e atualizar o catálogo livros.json
via Google Books e Open Library, pronto para execução local ou em GitHub Actions.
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
    "edicao",
    "lingua",
    "emprestado",
    "capa",
)

INVISIBLE_CHARS_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")
YEAR_RE = re.compile(r"^(1[5-9]\d{2}|20[0-2]\d)$")
ISBN_LIKE_RE = re.compile(r"^(97[89])?\d{9}[\dXx]$")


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

    # 1. Corrige padrão como: "impressao": ""1988, -> "impressao": "1988",
    fixado, n_aspas = re.subn(
        r'(:\s*)""([^"\n,}\]]+)(\s*[,}\]])',
        r'\1"\2"\3',
        texto,
    )
    if n_aspas:
        reparos.append(f"Corrigidas {n_aspas} ocorrência(s) de aspas duplas duplicadas.")
    texto = fixado

    # 2. Remove vírgulas sobrando antes de } ou ]
    fixado, n_virgulas = re.subn(r",(\s*[}\]])", r"\1", texto)
    if n_virgulas:
        reparos.append(f"Removidas {n_virgulas} vírgula(s) sobrando antes de fechamento.")
    texto = fixado

    # 3. Se estiver truncado no meio de um objeto/string, recua até o último objeto completo '}'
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

    # Caso 1: ISBN caiu no campo 'lingua'
    compacto_lingua = re.sub(r"[\s-]+", "", lingua).upper()
    if ISBN_LIKE_RE.match(compacto_lingua) and not str(item.get("isbn", "")).strip():
        item["isbn"] = compacto_lingua
        item["lingua"] = ""
        notas.append(f"ISBN '{compacto_lingua}' movido de 'lingua' para 'isbn'.")

    # Caso 2: 'titulo' ausente e 'titulo original' contém nome de autor ('Sobrenome, Nome')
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

    # Caso 3: 'titulo' começa com vírgula (ex.: ', W. Somerset') -> parte de autor deslocado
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
    Retorna True se o campo foi alterado.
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


def buscar_google_books(codigo_isbn: str) -> dict[str, str] | None:
    url = f"https://www.googleapis.com/books/v1/volumes?q=isbn:{codigo_isbn}"
    try:
        response = requests.get(url, timeout=10)
        if response.status_code == 200:
            data = response.json()
            if "items" in data and data["items"]:
                info = data["items"][0].get("volumeInfo", {})
                autor_bruto = ", ".join(info.get("authors", []))
                return {
                    "titulo": info.get("title", ""),
                    "autor": formatar_multiplos_nomes(autor_bruto),
                    "editora": info.get("publisher", ""),
                    "publicacao": extrair_ano(info.get("publishedDate", "")),
                    "lingua": info.get("language", "").upper(),
                    "capa": info.get("imageLinks", {}).get("thumbnail", ""),
                }
    except Exception:
        pass
    return None


def buscar_open_library(codigo_isbn: str) -> dict[str, str] | None:
    url = f"https://openlibrary.org/api/books?bibkeys=ISBN:{codigo_isbn}&jscmd=data&format=json"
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
                return {
                    "titulo": info.get("title", ""),
                    "autor": formatar_multiplos_nomes(autor_bruto),
                    "editora": editoras,
                    "publicacao": extrair_ano(info.get("publish_date", "")),
                    "lingua": "",
                    "capa": capa,
                }
    except Exception:
        pass
    return None


def buscar_em_apis(codigo_isbn: str) -> dict[str, str] | None:
    dados = buscar_google_books(codigo_isbn)
    if dados and (dados["titulo"] or dados["capa"]):
        return dados

    dados_ol = buscar_open_library(codigo_isbn)
    if dados_ol and (dados_ol["titulo"] or dados_ol["capa"]):
        return dados_ol

    return None


def buscar_dados_isbn(isbn_limpo: str) -> dict[str, str] | None:
    if not isbn_limpo:
        return None

    dados = buscar_em_apis(isbn_limpo)
    if dados:
        return dados

    isbn10 = isbn13_para_isbn10(isbn_limpo)
    if isbn10 and isbn10 != isbn_limpo:
        print(f"-> Tentando fallback com ISBN-10: {isbn10}...")
        dados_10 = buscar_em_apis(isbn10)
        if dados_10:
            return dados_10

    return None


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
        "isbns_invalidos": [],
        "isbns_duplicados": {},
        "registros_vazios": [],
        "sem_capa_apos_busca": [],
    }

    for idx, item_bruto in enumerate(livros_brutos):
        if not isinstance(item_bruto, dict):
            atualizado = True
            continue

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
            livros.append(ordenar_campos_livro(livro))
            continue

        titulo_vazio = not str(livro.get("titulo", "")).strip()
        capa_vazia = not str(livro.get("capa", "")).strip()

        if titulo_vazio or capa_vazia:
            print(f"Buscando dados/capa para o ISBN: {isbn_limpo}...")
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

                print(f"-> Sucesso para o ISBN: {isbn_limpo}")
            else:
                print(f"-> Aviso: ISBN {isbn_limpo} não encontrado nas APIs.")

        if preencher_titulo_original_sem_tradutor(livro):
            atualizado = True
            auditoria["titulos_originais_preenchidos"] += 1

        livro_ordenado = ordenar_campos_livro(livro)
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
