#!/usr/bin/env python3
"""
Extrai as ferrovias de um arquivo do OpenStreetMap, no formato do app Mapa dos Trilhos.

Uso:
    pip install osmium
    python gerar.py brazil-latest.osm.pbf --regiao "Brasil"

Cria ferrovias-v2.trilhos (as ferrovias) e versao-v2.json (o resumo que o app consulta
para saber se há novidade).
"""

import argparse
import datetime
import json
import math
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

try:
    import osmium
except ImportError:
    sys.exit("Falta a biblioteca osmium. Instale com:  pip install osmium")

# Formato do arquivo. Ao mudar a estrutura, aumente o número aqui e em FORMATO, no
# src/carregar.ts do app: as versões antigas do app continuam usando o arquivo antigo.
VERSAO = 2

# A ordem é a mesma de CATEGORIAS em src/estilo.ts, no app
OPERACAO, METRO, VLT, TURISTICA, DESATIVADA, ABANDONADA, OBRA = range(7)
NOMES_CATEGORIA = [
    "em operação", "metrô", "VLT/bonde/monotrilho", "turística",
    "desativada", "abandonada", "em obras/projeto",
]

# A ordem é a mesma de TIPOS_PONTO em src/estilo.ts, no app
ESTACAO, PARADA, ESTACAO_ANTIGA, ESTACAO_OBRA, PATIO, PONTE, TUNEL = range(7)
ESTACOES = {ESTACAO, PARADA, ESTACAO_ANTIGA, ESTACAO_OBRA}

TREM = {"rail", "narrow_gauge"}
LEVE = {"light_rail", "tram", "monorail", "funicular"}
TRILHO = TREM | LEVE | {"subway", "preserved"}
SECUNDARIO = {"yard", "siding", "spur", "crossover"}

SEM_USO = ("disused:railway",)
SEM_TRILHO = ("abandoned:railway", "razed:railway", "dismantled:railway",
              "demolished:railway", "removed:railway")
FUTURO = ("construction:railway", "proposed:railway", "planned:railway")
CHAVES = ("railway",) + SEM_USO + SEM_TRILHO + FUTURO

OBRA_DE_ARTE = re.compile(r"^(ponte|viaduto|pontilh[aã]o|t[uú]nel)\b", re.IGNORECASE)

# Rotas do OSM que juntam as vias de uma mesma ferrovia, e as que são serviços de passageiros
ROTAS_DE_FERROVIA = {"railway", "tracks", "historic_railway"}
ROTAS_DE_PASSAGEIROS = {"train", "subway", "light_rail", "tram", "monorail", "funicular"}
CODIGO = re.compile(r"^EF[- ]?(\d{3})$")
SIGLA = re.compile(r"^EF[A-Z]{1,3}$")
# Muito leito antigo virou rua, e muita via de pátio tem nome próprio ("Via A"): esses
# nomes não são da ferrovia.
NOME_DE_RUA = re.compile(
    r"^(rua|r\.|avenida|av\.?|rodovia|rod\.|estrada (?!de ferro|f[eé]rrea)|estr\.|travessa|alameda|"
    r"pra[çc]a|viela|beco|vicinal|acesso|anel vi|contorno (?!ferro)|largo|ladeira|servid[aã]o|passagem|"
    r"caminho|marginal|ciclovia|corredor brt|boulevard|parque|passarela|cal[çc]ad|esta[çc][aã]o)\b",
    re.IGNORECASE)
NOME_DE_VIA = re.compile(r"^(via|plataforma) \w{1,2}\b", re.IGNORECASE)
NOME_GENERICO = re.compile(
    r"^((antig[oa]|leito|linha|via|d[aeo]) )*(estrada de ferro|linha f[eé]rrea|via f[eé]rrea|ferrovia|"
    r"linha do trem|trilhos?)( (abandonad|desativad|antig)[ao])?$", re.IGNORECASE)
PALAVRA_DE_FERROVIA = re.compile(
    r"ferrov|ferro\b|f[eé]rrea|\be\.? ?f\.? |ramal|\blinha\b|trilh|\btrem\b|trens|\bleito|mog[iy]ana|"
    r"sorocabana|leopoldina|companhia|\bcia\b|\bvlt\b|metr[oô]|bonde|variante", re.IGNORECASE)
PREFIXO_ESTACAO = re.compile(r"^estacao (ferroviaria |rodoferroviaria |de metro |do metro )?(d[aeo]s? )?")

METROS_POR_GRAU = 111_320.0


# ---------------------------------------------------------------- classificação

def classificar(tags):
    """Devolve (categoria, secundaria) ou None se não for uma linha férrea."""
    tipo = tags.get("railway")
    secundaria = tags.get("service") in SECUNDARIO

    if tipo in TREM or tipo == "preserved":
        if tipo == "preserved" or tags.get("usage") == "tourism" \
                or tags.get("railway:preserved") == "yes":
            return TURISTICA, secundaria
        return OPERACAO, secundaria or tags.get("usage") in ("industrial", "military")
    if tipo == "subway":
        return METRO, secundaria
    if tipo in LEVE:
        return VLT, secundaria
    if tipo == "disused":
        return DESATIVADA, secundaria
    if tipo in ("abandoned", "razed", "dismantled"):
        return ABANDONADA, secundaria
    if tipo in ("construction", "proposed"):
        futuro = tags.get(tipo) or tags.get(f"{tipo}:railway")
        return (OBRA, secundaria) if futuro in TRILHO or futuro is None else None

    if any(tags.get(c) in TRILHO for c in SEM_USO):
        return DESATIVADA, secundaria
    if any(tags.get(c) in TRILHO for c in SEM_TRILHO):
        return ABANDONADA, secundaria
    if any(tags.get(c) in TRILHO for c in FUTURO):
        return OBRA, secundaria
    return None


def classificar_ponto(tags):
    tipo = tags.get("railway")
    if tipo in ("station", "halt", "tram_stop"):
        if tags.get("disused") == "yes" or tags.get("abandoned") == "yes":
            return ESTACAO_ANTIGA
        return ESTACAO if tipo == "station" else PARADA
    if tipo == "yard":
        return PATIO
    if any(tags.get(c) in ("station", "halt") for c in SEM_USO + SEM_TRILHO) \
            or tags.get("historic") == "railway_station":
        return ESTACAO_ANTIGA
    if tags.get("construction" if tipo == "construction" else "proposed") in ("station", "halt") \
            or any(tags.get(c) in ("station", "halt") for c in FUTURO):
        return ESTACAO_OBRA
    return None


# ------------------------------------------------------------------- atributos

def limpar(texto):
    """Padroniza espaços e travessões; listas do OSM ('A;B') viram 'A / B'."""
    if not texto:
        return ""
    texto = re.sub(r"\s*;\s*", " / ", texto.strip())
    texto = re.sub(r"\s+[–—-]\s+", " - ", texto)
    return re.sub(r"\s+", " ", texto)


def maiuscula(texto):
    return texto[:1].upper() + texto[1:]


def bitola(tags):
    """'1600;1000' -> '1000;1600'. Só os números, em milímetros."""
    valores = {int(n) for n in re.findall(r"\d{3,4}", tags.get("gauge", ""))}
    return ";".join(str(v) for v in sorted(valores))


def eletrificacao(tags):
    valor = tags.get("electrified", "")
    if not valor:
        return ""
    if valor == "no":
        return "Não"
    partes = []
    volts = re.match(r"^\d+$", tags.get("voltage", ""))
    if volts:
        corrente = {"0": " CC", "": ""}.get(tags.get("frequency", ""), " CA")
        partes.append(f"{int(volts.group()):,}".replace(",", ".") + " V" + corrente)
    if "contact_line" in valor:
        partes.append("rede aérea")
    if re.search(r"(^|;)\s*(rail|4th_rail)", valor):
        partes.append("terceiro trilho")
    return maiuscula(", ".join(partes)) or "Sim"


def uso(tags):
    partes = []
    servico = {"yard": "Via de pátio", "siding": "Desvio", "spur": "Ramal curto",
               "crossover": "Travessão"}.get(tags.get("service"))
    principal = {"main": "Linha principal", "branch": "Ramal", "industrial": "Ramal industrial",
                 "military": "Uso militar", "tourism": "Trem turístico"}.get(tags.get("usage"))
    partes.append(servico or principal)
    partes.append({"freight": "carga", "passenger": "passageiros",
                   "mixed": "carga e passageiros"}.get(tags.get("railway:traffic_mode")))
    return maiuscula(", ".join(p for p in partes if p))


def velocidade(tags):
    achado = re.match(r"^(\d+)(\s*mph)?$", tags.get("maxspeed", ""))
    if not achado:
        return ""
    return achado.group(1) + (" mph" if achado.group(2) else " km/h")


def e_nome_de_ferrovia(nome, na_rua=False):
    """`na_rua`: a via também é rua ou estrada, então o nome costuma ser o dela."""
    if not nome or any(r.match(nome) for r in (OBRA_DE_ARTE, NOME_DE_RUA, NOME_DE_VIA, NOME_GENERICO)):
        return False
    return not na_rua or bool(PALAVRA_DE_FERROVIA.search(nome))


def codigos(ref):
    """'EF-050;LMG-678' -> ['EF-050']. Só código de ferrovia; o de rodovia fica de fora."""
    achados = []
    for parte in re.split(r"[;/]", ref or ""):
        numero = CODIGO.match(parte.strip())
        codigo = f"EF-{numero.group(1)}" if numero else parte.strip()
        if (numero or SIGLA.match(codigo)) and codigo not in achados:
            achados.append(codigo)
    return achados


def nome_da_linha(tags, rotas=()):
    """Nome da ferrovia: o da própria via ou, se faltar, o da menor rota que passa por ela."""
    ref = tags.get("ref", "").split(";")[0]
    if len(ref) <= 6 or not PALAVRA_DE_FERROVIA.search(ref):
        ref = ""  # às vezes o nome do ramal está no lugar do código
    na_rua = "highway" in tags
    for nome in (tags.get("name"), tags.get("abandoned:name"), tags.get("railway:name"), ref,
                 tags.get("official_name")):
        nome = limpar(nome)
        if e_nome_de_ferrovia(nome, na_rua):
            return nome
    return next((r["nome"] for r in rotas if e_nome_de_ferrovia(r["nome"])), "")


def codigo_da_linha(tags, rotas=()):
    achados = codigos(tags.get("ref")) or codigos(tags.get("railway:ref"))
    if not achados:
        achados = list(dict.fromkeys(c for r in rotas for c in r["codigos"]))[:2]
    return " / ".join(sorted(achados))


def atributos(tags, rotas=()):
    return (nome_da_linha(tags, rotas), codigo_da_linha(tags, rotas), limpar(tags.get("operator")),
            bitola(tags), eletrificacao(tags), velocidade(tags), uso(tags))


def dados_da_rota(tags):
    """Nome e códigos de uma relação route=*, ou None se ela não for de ferrovia."""
    tipo = tags.get("route")
    if tags.get("type") != "route" or tipo not in ROTAS_DE_FERROVIA | ROTAS_DE_PASSAGEIROS:
        return None
    nome = re.sub(r" - duplicate$", "", limpar(tags.get("name")))
    passageiros = tipo in ROTAS_DE_PASSAGEIROS or \
        bool(re.match(r"(trem|trens|expresso|serra verde|maria fuma[çc]a)\b", nome, re.IGNORECASE))
    if tipo in ROTAS_DE_PASSAGEIROS:
        # 'Linha 7 - Rubi: Jundiaí ⇒ Brás' -> 'Linha 7 - Rubi'
        nome = re.split(r"\s*[:(]\s*", nome)[0]
        nome = re.sub(r"\s*(-->|=>|->|→|⇒)\s*", " - ", nome)
        nome = re.sub(r"^trem de passageiros d[aeo] ", "", nome, flags=re.IGNORECASE)
        if nome.lower() in ("norte", "sul", "leste", "oeste"):
            nome = limpar(tags.get("network"))
    return {"nome": nome, "codigos": codigos(tags.get("ref")), "passageiros": passageiros}


# --------------------------------------------------------------------- leitura

def ler(caminho):
    """Lê o extrato em três passagens, guardando na memória só o que é ferrovia."""
    rotas = []
    for obj in osmium.FileProcessor(str(caminho), osmium.osm.RELATION) \
            .with_filter(osmium.filter.KeyFilter("route")):
        rota = dados_da_rota({t.k: t.v for t in obj.tags})
        if rota:
            rotas.append((rota, {m.ref for m in obj.members if m.type == "w"}))

    vias, pontos, areas, posicoes = [], [], [], []
    filtro = osmium.filter.KeyFilter(*CHAVES, "historic")
    tipos = osmium.osm.NODE | osmium.osm.WAY
    for obj in osmium.FileProcessor(str(caminho), tipos).with_filter(filtro):
        tags = {t.k: t.v for t in obj.tags}
        if obj.is_node():
            tipo = classificar_ponto(tags)
            if not obj.location.valid():
                continue
            lugar = (obj.location.lat, obj.location.lon)
            if tipo is not None:
                pontos.append((obj.id, "n", tipo, tags, *lugar))
            elif tags.get("railway") == "stop" and tags.get("name"):
                posicoes.append((obj.id, "n", ESTACAO, tags, *lugar))
            continue
        nos = [n.ref for n in obj.nodes]
        classe = classificar(tags)
        if classe:
            if len(nos) >= 2:
                vias.append((obj.id, classe, tags, nos))
        else:
            tipo = classificar_ponto(tags)
            if tipo is not None:
                areas.append((obj.id, tipo, tags, nos))

    precisa = {n for v in vias for n in v[3]} | {n for a in areas for n in a[3]}
    coordenadas = {}
    if precisa:
        ids = osmium.filter.IdFilter(precisa)
        for no in osmium.FileProcessor(str(caminho), osmium.osm.NODE).with_filter(ids):
            if no.location.valid():
                coordenadas[no.id] = (no.location.lat, no.location.lon)

    for ident, tipo, tags, nos in areas:
        xy = [coordenadas[n] for n in dict.fromkeys(nos) if n in coordenadas]
        if xy:
            pontos.append((ident, "w", tipo, tags,
                           sum(p[0] for p in xy) / len(xy), sum(p[1] for p in xy) / len(xy)))

    # Estação que só existe no mapa como "posição de parada" na via (railway=stop):
    # entra se não houver nenhuma estação ativa a menos de 250 m.
    perto = defaultdict(list)
    for p in pontos:
        if p[2] in (ESTACAO, PARADA):
            perto[(int(p[4] * 100), int(p[5] * 100))].append((p[4], p[5]))
    for p in posicoes:
        y, x = int(p[4] * 100), int(p[5] * 100)
        vizinhas = (q for dy in (-1, 0, 1) for dx in (-1, 0, 1) for q in perto.get((y + dy, x + dx), ()))
        if all(distancia((p[4], p[5]), q) > 250 for q in vizinhas):
            pontos.append(p)
    return vias, pontos, coordenadas, rotas_por_via(rotas, vias, coordenadas)


def rotas_por_via(rotas, vias, coordenadas):
    """
    Via -> rotas que passam por ela. Primeiro as de ferrovia, depois as de passageiros; entre
    iguais, a mais curta, que é a mais específica ('Ramal de Suzano' antes de 'EF-116').
    """
    metros = {v[0]: comprimento([coordenadas[n] for n in v[3] if n in coordenadas]) for v in vias}
    indice = defaultdict(list)
    for rota, membros in sorted(
            rotas, key=lambda r: (r[0]["passageiros"], sum(metros.get(m, 0) for m in r[1]), r[0]["nome"])):
        for m in membros:
            if m in metros:
                indice[m].append(rota)
    return indice


def data_do_extrato(caminho):
    """Data dos dados, segundo o cabeçalho do arquivo (ou a do próprio arquivo)."""
    leitor = osmium.io.Reader(str(caminho))
    try:
        cabecalho = leitor.header()
        for chave in ("osmosis_replication_timestamp", "timestamp"):
            valor = cabecalho.get(chave, "")
            if re.match(r"^\d{4}-\d{2}-\d{2}", valor):
                return valor[:10]
    finally:
        leitor.close()
    return datetime.date.fromtimestamp(Path(caminho).stat().st_mtime).isoformat()


# ------------------------------------------------------------------- geometria

def distancia(a, b):
    k = math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(b[0] - a[0], (b[1] - a[1]) * k) * METROS_POR_GRAU


def comprimento(pontos):
    return sum(distancia(a, b) for a, b in zip(pontos, pontos[1:]))


def simplificar(pontos, tolerancia):
    """Douglas-Peucker, com tolerância em metros."""
    if len(pontos) < 3:
        return pontos
    k = math.cos(math.radians(pontos[0][0]))
    xy = [(p[1] * k * METROS_POR_GRAU, p[0] * METROS_POR_GRAU) for p in pontos]
    manter = [False] * len(xy)
    manter[0] = manter[-1] = True
    pilha = [(0, len(xy) - 1)]
    while pilha:
        i, j = pilha.pop()
        (x1, y1), (x2, y2) = xy[i], xy[j]
        dx, dy = x2 - x1, y2 - y1
        base = dx * dx + dy * dy
        pior, onde = 0.0, None
        for m in range(i + 1, j):
            x, y = xy[m]
            t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / base)) if base else 0.0
            d = math.hypot(x - x1 - t * dx, y - y1 - t * dy)
            if d > pior:
                pior, onde = d, m
        if onde is not None and pior > tolerancia:
            manter[onde] = True
            pilha += [(i, onde), (onde, j)]
    return [p for p, fica in zip(pontos, manter) if fica]


def codificar(pontos):
    """Formato 'encoded polyline' do Google, com 5 casas decimais (~1 m)."""
    saida, lat0, lon0 = [], 0, 0
    for lat, lon in pontos:
        lat1, lon1 = round(lat * 1e5), round(lon * 1e5)
        for valor in (lat1 - lat0, lon1 - lon0):
            valor = ~(valor << 1) if valor < 0 else valor << 1
            while valor >= 0x20:
                saida.append(chr((0x20 | (valor & 0x1F)) + 63))
                valor >>= 5
            saida.append(chr(valor + 63))
        lat0, lon0 = lat1, lon1
    return "".join(saida)


def decodificar(texto):
    pontos, valores, valor, passo = [], [], 0, 0
    for letra in texto:
        n = ord(letra) - 63
        valor |= (n & 0x1F) << passo
        passo += 5
        if n < 0x20:
            valores.append(~(valor >> 1) if valor & 1 else valor >> 1)
            valor = passo = 0
    lat = lon = 0
    for dlat, dlon in zip(valores[::2], valores[1::2]):
        lat, lon = lat + dlat, lon + dlon
        pontos.append((lat / 1e5, lon / 1e5))
    return pontos


def partes_com_coordenada(nos, coordenadas):
    """Divide a via onde faltam nós (borda do extrato), para não inventar retas."""
    parte = []
    for n in nos:
        if n in coordenadas:
            parte.append(n)
        else:
            if len(parte) >= 2:
                yield parte
            parte = []
    if len(parte) >= 2:
        yield parte


def encadear(vias, coordenadas):
    """
    Emenda vias que se tocam nas pontas, seguindo sempre a saída mais reta.
    Recebe [(peso, [nós])] e devolve [(peso_da_maior, [nós])].
    """
    pontas = defaultdict(list)
    for i, (_, nos) in enumerate(vias):
        if nos[0] != nos[-1]:
            pontas[nos[0]].append((i, 0))
            pontas[nos[-1]].append((i, 1))

    def rumo(i, lado):
        nos = vias[i][1]
        a, b = (nos[0], nos[1]) if lado == 0 else (nos[-1], nos[-2])
        (la, oa), (lb, ob) = coordenadas[a], coordenadas[b]
        return math.atan2(lb - la, (ob - oa) * math.cos(math.radians(la)))

    par = {}
    for ends in pontas.values():
        if len(ends) == 2 and ends[0][0] != ends[1][0]:
            par[ends[0]], par[ends[1]] = ends[1], ends[0]
        elif len(ends) > 2:
            opcoes = []
            for x in range(len(ends)):
                for y in range(x + 1, len(ends)):
                    if ends[x][0] != ends[y][0]:
                        d = abs(rumo(*ends[x]) - rumo(*ends[y])) % (2 * math.pi)
                        desvio = abs(math.pi - min(d, 2 * math.pi - d))
                        if desvio < math.radians(60):
                            opcoes.append((desvio, ends[x], ends[y]))
            for _, a, b in sorted(opcoes):
                if a not in par and b not in par:
                    par[a], par[b] = b, a

    usada = [False] * len(vias)
    resultado = []
    for i in range(len(vias)):
        if usada[i]:
            continue
        usada[i] = True
        peso, cadeia = vias[i][0], list(vias[i][1])
        for lado in (1, 0):
            atual = (i, lado)
            while atual in par:
                j, entrada = par[atual]
                if usada[j]:
                    break
                usada[j] = True
                nos = vias[j][1] if entrada == 0 else vias[j][1][::-1]
                if lado == 1:
                    cadeia += nos[1:]
                else:
                    cadeia = nos[:0:-1] + cadeia
                peso = max(peso, vias[j][0])
                atual = (j, 1 - entrada)
        resultado.append((peso, cadeia))
    return resultado


def sem_paralelas(linhas, celula):
    """
    Em mapa afastado, via dupla vira um traço só: descarta a linha que corre
    quase toda (85%) por onde já passa outra da mesma categoria.
    """
    ocupado = defaultdict(set)
    mantidas = []
    for linha in sorted(linhas, key=lambda x: -x["metros"]):
        passo = celula / 2
        celulas = []
        for a, b in zip(linha["pontos"], linha["pontos"][1:]):
            n = max(1, int(distancia(a, b) / passo))
            for s in range(n + 1):
                lat = a[0] + (b[0] - a[0]) * s / n
                lon = a[1] + (b[1] - a[1]) * s / n
                k = math.cos(math.radians(round(lat)))  # igual para todas as linhas da faixa
                celulas.append((int(lat * METROS_POR_GRAU // celula),
                                int(lon * METROS_POR_GRAU * k // celula)))
        cobertas = ocupado[linha["cat"]]
        if sum(c in cobertas for c in celulas) >= 0.85 * len(celulas):
            continue
        for (y, x) in celulas:
            cobertas.update((y + dy, x + dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1))
        mantidas.append(linha)
    return mantidas


# --------------------------------------------------------------------- montagem

class Textos:
    """Tabela de textos: cada nome aparece uma vez só no arquivo."""

    def __init__(self):
        self.lista, self.indice = [""], {"": 0}

    def __call__(self, texto):
        if texto not in self.indice:
            self.indice[texto] = len(self.lista)
            self.lista.append(texto)
        return self.indice[texto]


def grade(linhas, celula):
    """Índice espacial: célula 'lat_lon' -> posições das linhas que passam nela."""
    indice = defaultdict(set)
    for i, pontos in enumerate(linhas):
        for a, b in zip(pontos, pontos[1:]):
            n = max(1, math.ceil(max(abs(b[0] - a[0]), abs(b[1] - a[1])) / (celula / 4)))
            for s in range(n + 1):
                y = math.floor((a[0] + (b[0] - a[0]) * s / n) / celula)
                x = math.floor((a[1] + (b[1] - a[1]) * s / n) / celula)
                indice[f"{y}_{x}"].add(i)
    return {c: sorted(v) for c, v in sorted(indice.items())}


def nivel_detalhe(vias, coordenadas, textos, rotas):
    grupos = defaultdict(list)
    for ident, classe, tags, nos in vias:
        for parte in partes_com_coordenada(nos, coordenadas):
            grupos[(classe, atributos(tags, rotas.get(ident, ())))].append(((len(parte), ident), parte))
    linhas, geometrias = [], []
    for (classe, attr), partes in grupos.items():
        for (_, ident), nos in encadear(partes, coordenadas):
            pontos = simplificar([coordenadas[n] for n in nos], 2)
            linhas.append([ident, classe[0], int(classe[1]), *map(textos, attr), codificar(pontos)])
            geometrias.append(pontos)
    ordem = sorted(range(len(linhas)), key=lambda i: linhas[i][0])
    linhas = [linhas[i] for i in ordem]
    geometrias = [geometrias[i] for i in ordem]
    return {"celula": 0.1, "linhas": linhas, "grade": grade(geometrias, 0.1)}


def nivel_resumido(vias, coordenadas, textos, tolerancia, minimo, celula, categorias):
    grupos = defaultdict(list)
    for ident, (cat, secundaria), tags, nos in vias:
        if secundaria or cat not in categorias:
            continue
        for parte in partes_com_coordenada(nos, coordenadas):
            grupos[(cat, bitola(tags))].append(((len(parte), ident), parte))
    linhas = []
    for (cat, bit), partes in grupos.items():
        for (_, ident), nos in encadear(partes, coordenadas):
            pontos = [coordenadas[n] for n in nos]
            metros = comprimento(pontos)
            if metros >= minimo:
                linhas.append({"id": ident, "cat": cat, "bitola": bit, "metros": metros,
                               "pontos": simplificar(pontos, tolerancia)})
    linhas = sorted(sem_paralelas(linhas, tolerancia * 2), key=lambda x: x["id"])
    return {
        "celula": celula,
        "linhas": [[x["id"], x["cat"], textos(x["bitola"]), round(x["metros"] / 1000, 1),
                    codificar(x["pontos"])] for x in linhas],
        "grade": grade([x["pontos"] for x in linhas], celula),
    }


def sem_acento(texto):
    base = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in base if not unicodedata.combining(c))


def montar_pontos(pontos, vias, coordenadas, textos):
    brutos = []
    for ident, origem, tipo, tags, lat, lon in pontos:
        nome = limpar(tags.get("name") or tags.get("old_name"))
        if not nome and tipo not in ESTACOES:
            continue
        altitude = re.match(r"^-?\d+([.,]\d+)?", tags.get("ele", ""))
        brutos.append([ident, origem, tipo, nome, limpar(tags.get("operator") or tags.get("network")),
                       altitude.group().replace(".", ",") if altitude else "",
                       limpar(tags.get("railway:position") or tags.get("railway:position:exact")),
                       lat, lon])

    for ident, _, tags, nos in vias:
        for chave, tipo in (("bridge", PONTE), ("tunnel", TUNEL)):
            if tags.get(chave, "no") == "no":
                continue
            nome = limpar(tags.get(f"{chave}:name"))
            if not nome and OBRA_DE_ARTE.match(tags.get("name", "")):
                nome = limpar(tags["name"])
            meio = coordenadas.get(nos[len(nos) // 2])
            if nome and meio:
                brutos.append([ident, "w", tipo, nome, "", "", "", *meio])

    # O mesmo lugar costuma estar no mapa duas vezes (ponto e prédio, ou duas vias
    # na mesma ponte): fica só o primeiro num raio de 300 m.
    vistos, saida = defaultdict(list), []
    for p in sorted(brutos, key=lambda p: (p[1] != "n", p[0])):
        familia = ESTACAO if p[2] == PARADA else p[2]
        chave = (familia, PREFIXO_ESTACAO.sub("", sem_acento(p[3])))
        if any(distancia((p[7], p[8]), q) < 300 for q in vistos[chave]):
            continue
        vistos[chave].append((p[7], p[8]))
        saida.append([p[0], p[1], p[2], *map(textos, p[3:7]), round(p[7], 5), round(p[8], 5)])
    return saida


def gerar(caminho, regiao, demonstracao=False, data=None):
    vias, pontos, coordenadas, rotas = ler(caminho)
    vias = [v for v in vias if any(True for _ in partes_com_coordenada(v[3], coordenadas))]
    if not vias:
        sys.exit("Nenhuma ferrovia encontrada nesse arquivo.")

    textos = Textos()
    todas = set(range(7))
    niveis = {
        "geral": nivel_resumido(vias, coordenadas, textos, 300, 1000, 5,
                                todas - {METRO, VLT}),
        "medio": nivel_resumido(vias, coordenadas, textos, 40, 200, 0.5, todas),
        "detalhe": nivel_detalhe(vias, coordenadas, textos, rotas),
    }
    usados = [coordenadas[n] for v in vias for n in v[3] if n in coordenadas]
    lats, lons = [p[0] for p in usados], [p[1] for p in usados]

    km = [0.0] * 7
    for _, (cat, _), _, nos in vias:
        for parte in partes_com_coordenada(nos, coordenadas):
            km[cat] += comprimento([coordenadas[n] for n in parte]) / 1000

    return {
        "versao": VERSAO,
        "regiao": regiao,
        "data": data or data_do_extrato(caminho),
        "demonstracao": demonstracao,
        "limites": [round(min(lats), 4), round(min(lons), 4), round(max(lats), 4), round(max(lons), 4)],
        "km": [round(x, 1) for x in km],
        "niveis": niveis,
        "pontos": montar_pontos(pontos, vias, coordenadas, textos),
        "textos": textos.lista,
    }


def cobertura(dados):
    """Quanto da rede em operação tem nome e código, para acompanhar pelo registro."""
    linhas = [x for x in dados["niveis"]["detalhe"]["linhas"] if x[1] == OPERACAO and not x[2]]
    metros = [comprimento(decodificar(x[10])) for x in linhas]
    total = sum(metros) or 1
    parte = lambda serve: 100 * sum(m for x, m in zip(linhas, metros) if serve(x)) / total
    return (f"em operação: {parte(lambda x: x[3]):.0f}% com nome, {parte(lambda x: x[4]):.0f}% com código, "
            f"{parte(lambda x: not x[3] and not x[4]):.0f}% sem nenhum")


def conferir(novo, anterior):
    """Barra um extrato incompleto: a malha não encolhe 10% de uma semana para outra."""
    antes, agora = sum(anterior["km"]), sum(novo["km"])
    if agora < antes * 0.9:
        sys.exit(f"A malha caiu de {antes:.0f} para {agora:.0f} km. Não vou substituir os dados.")


def main():
    ap = argparse.ArgumentParser(description="Extrai as ferrovias de um arquivo do OpenStreetMap.")
    ap.add_argument("arquivo", type=Path, help="extrato do OpenStreetMap (.osm.pbf)")
    ap.add_argument("--regiao", default="Brasil", help="nome mostrado no app (padrão: Brasil)")
    ap.add_argument("--pasta", type=Path, default=Path("."), help="onde gravar (padrão: aqui)")
    ap.add_argument("--data", help="data dos dados (AAAA-MM-DD), se o arquivo não informar")
    ap.add_argument("--demonstracao", action="store_true", help="marca o arquivo como amostra")
    args = ap.parse_args()
    if not args.arquivo.exists():
        sys.exit(f"Arquivo não encontrado: {args.arquivo}")

    print(f"Lendo {args.arquivo.name} ({args.arquivo.stat().st_size / 1e6:.0f} MB)...", flush=True)
    dados = gerar(args.arquivo, args.regiao, args.demonstracao, args.data)
    resumo = {c: dados[c] for c in ("versao", "regiao", "data", "km")}

    print(f"\n{args.regiao}, dados de {dados['data']}")
    for nome, km in zip(NOMES_CATEGORIA, dados["km"]):
        if km:
            print(f"  {nome:<22}{km:>10} km de via")
    for nome, nivel in dados["niveis"].items():
        print(f"  nível {nome:<16}{len(nivel['linhas']):>10} linhas")
    print(f"  {'estações e outros':<22}{len(dados['pontos']):>10}")
    print("  " + cobertura(dados))

    args.pasta.mkdir(parents=True, exist_ok=True)
    saida = args.pasta / f"ferrovias-v{VERSAO}.trilhos"
    arquivo_resumo = args.pasta / f"versao-v{VERSAO}.json"
    if arquivo_resumo.exists():
        conferir(resumo, json.loads(arquivo_resumo.read_text(encoding="utf-8")))
    saida.write_text(json.dumps(dados, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    arquivo_resumo.write_text(json.dumps(resumo, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nPronto: {saida} ({saida.stat().st_size / 1e6:.2f} MB)")


if __name__ == "__main__":
    main()
