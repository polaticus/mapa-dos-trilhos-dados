"""Testes do gerador. Rode com:  python -m unittest"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gerar as g  # noqa: E402

MAPA = """<?xml version="1.0"?><osm version="0.6">
{nos}
<way id="1"><nd ref="1"/><nd ref="2"/><nd ref="3"/>{t}<tag k="name" v="Tronco"/></way>
<way id="2"><nd ref="5"/><nd ref="4"/><nd ref="3"/>{t}<tag k="name" v="Tronco"/><tag k="bridge" v="yes"/><tag k="bridge:name" v="Viaduto 13"/></way>
<way id="3"><nd ref="15"/><nd ref="14"/><nd ref="13"/><nd ref="12"/><nd ref="11"/>{t}<tag k="name" v="Tronco"/></way>
<way id="4"><nd ref="3"/><nd ref="20"/>{t}<tag k="service" v="siding"/></way>
<way id="5"><nd ref="1"/><nd ref="999"/><nd ref="21"/><nd ref="22"/><tag k="railway" v="abandoned"/></way>
<way id="6"><nd ref="1"/><nd ref="2"/><tag k="highway" v="residential"/></way>
<relation id="7"><member type="way" ref="1" role=""/><member type="way" ref="2" role=""/><member type="way" ref="3" role=""/><member type="way" ref="5" role=""/><tag k="type" v="route"/><tag k="route" v="railway"/><tag k="ref" v="EF-116"/><tag k="name" v="Linha Comprida"/></relation>
<relation id="8"><member type="way" ref="5" role=""/><member type="way" ref="6" role=""/><tag k="type" v="route"/><tag k="route" v="tracks"/><tag k="name" v="Ramal Curto"/></relation>
</osm>"""


def mapa():
    pos = {n: (-20 - 0.02 * i, -45.0) for i, n in enumerate((1, 2, 3, 4, 5))}
    pos |= {n: (-20 - 0.02 * i, -45.00004) for i, n in enumerate((11, 12, 13, 14, 15))}  # via dupla
    pos |= {20: (-20.05, -45.01), 21: (-20.3, -45), 22: (-20.32, -45)}
    nos = [f'<node id="{n}" lat="{a}" lon="{o}"/>' for n, (a, o) in pos.items()]
    for ident, lat, tipo, nome in ((101, -20.04, "station", "Estação de Sabará"), (102, -20.041, "stop", "Sabará"),
                                   (103, -20.08, "stop", "Só parada")):
        nos.append(f'<node id="{ident}" lat="{lat}" lon="-45"><tag k="railway" v="{tipo}"/><tag k="name" v="{nome}"/></node>')
    trem = '<tag k="railway" v="rail"/><tag k="gauge" v="1600;1000"/><tag k="operator" v="MRS;VLI"/>'
    return MAPA.format(nos="\n".join(nos), t=trem)


class Geracao(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as pasta:
            arquivo = Path(pasta) / "mapa.osm"
            arquivo.write_text(mapa(), encoding="utf-8")
            cls.dados = g.gerar(arquivo, "Teste", data="2026-01-01")
        cls.textos = cls.dados["textos"]

    def test_emenda_vias_e_separa_desvio(self):
        linhas = self.dados["niveis"]["detalhe"]["linhas"]
        troncos = [x for x in linhas if self.textos[x[3]] == "Tronco"]
        self.assertEqual(len(troncos), 2)  # as duas vias da via dupla, cada uma inteira
        self.assertEqual([x[2] for x in linhas if self.textos[x[3]] == ""], [1])
        self.assertEqual(self.textos[troncos[0][6]], "1000;1600")
        self.assertEqual(self.textos[troncos[0][5]], "MRS / VLI")

    def test_nome_e_codigo_que_so_a_rota_tem(self):
        linhas = {self.textos[x[3]]: self.textos[x[4]] for x in self.dados["niveis"]["detalhe"]["linhas"]}
        # A via 5 está nas duas rotas: fica com o nome da mais curta e com o único código que há.
        self.assertEqual(linhas, {"Tronco": "EF-116", "Ramal Curto": "EF-116", "": ""})

    def test_via_dupla_vira_um_traco_de_longe(self):
        for nivel in ("geral", "medio"):
            ativas = [x for x in self.dados["niveis"][nivel]["linhas"] if x[1] == g.OPERACAO]
            self.assertEqual(len(ativas), 1, nivel)

    def test_no_que_falta_nao_vira_reta(self):
        # A via 5 perde um nó: sobra só o pedaço de 2,2 km, sem ligação com o nó 1.
        self.assertAlmostEqual(self.dados["km"][g.ABANDONADA], 2.2, delta=0.1)

    def test_pontos_sem_repeticao(self):
        nomes = {(p[2], self.textos[p[3]]) for p in self.dados["pontos"]}
        self.assertEqual(nomes, {(g.ESTACAO, "Estação de Sabará"), (g.ESTACAO, "Só parada"), (g.PONTE, "Viaduto 13")})


class Conferencia(unittest.TestCase):
    def test_barra_extrato_incompleto(self):
        g.conferir({"km": [95, 0]}, {"km": [80, 20]})
        with self.assertRaises(SystemExit):
            g.conferir({"km": [60, 20]}, {"km": [80, 20]})


class NomesECodigos(unittest.TestCase):
    def nome(self, rotas=(), **tags):
        return g.nome_da_linha({k.replace("_", ":"): v for k, v in tags.items()}, rotas)

    def test_nome_da_propria_via(self):
        rota = {"nome": "Linha do Centro", "codigos": []}
        self.assertEqual(self.nome([rota], name="Ferrovia do Aço"), "Ferrovia do Aço")
        self.assertEqual(self.nome([rota], name="Ponte Seca"), "Linha do Centro")
        self.assertEqual(self.nome([rota], name="Via A"), "Linha do Centro")
        self.assertEqual(self.nome([rota], name="Linha Férrea Abandonada"), "Linha do Centro")
        self.assertEqual(self.nome([rota]), "Linha do Centro")
        self.assertEqual(self.nome(ref="Ramal de Passos"), "Ramal de Passos")
        self.assertEqual(self.nome(name="Contorno Ferroviário"), "Contorno Ferroviário")

    def test_leito_que_virou_rua(self):
        self.assertEqual(self.nome(highway="residential", name="Rua Beira Linha"), "")
        self.assertEqual(self.nome(highway="residential", name="Bela Vista"), "")
        self.assertEqual(self.nome(highway="track", name="Antigo leito da E. F. Sorocabana"),
                         "Antigo leito da E. F. Sorocabana")
        self.assertEqual(self.nome(highway="tertiary", name="Avenida Brasil", abandoned_name="Ramal de Jataí"),
                         "Ramal de Jataí")
        self.assertEqual(self.nome(highway="track", name="Estrada de Ferro Mauá"), "Estrada de Ferro Mauá")

    def test_codigo(self):
        rotas = [{"nome": "", "codigos": ["EF-265"]}, {"nome": "", "codigos": ["EF-116", "EF-265"]}]
        self.assertEqual(g.codigo_da_linha({"ref": "EF050;EF-265"}), "EF-050 / EF-265")
        self.assertEqual(g.codigo_da_linha({"ref": "EFVM"}, rotas), "EFVM")
        self.assertEqual(g.codigo_da_linha({"ref": "LMG-678"}), "")
        self.assertEqual(g.codigo_da_linha({"ref": "3B"}, rotas), "EF-116 / EF-265")

    def test_rotas(self):
        def rota(tipo, nome, **tags):
            dados = g.dados_da_rota({"type": "route", "route": tipo, "name": nome, **tags})
            return dados and (dados["nome"], dados["passageiros"])
        self.assertEqual(rota("train", "Linha 7 - Rubi: Jundiaí ⇒ Brás"), ("Linha 7 - Rubi", True))
        self.assertEqual(rota("subway", "Metrô Rio Linha 1 (Uruguai --> General Osório)"), ("Metrô Rio Linha 1", True))
        self.assertEqual(rota("subway", "Sul: Novo Hamburgo - Mercado", network="Trensurb"), ("Trensurb", True))
        self.assertEqual(rota("railway", "Linha Boa Vista - Guaianã"), ("Linha Boa Vista - Guaianã", False))
        self.assertEqual(rota("railway", "Trem do Pantanal"), ("Trem do Pantanal", True))
        self.assertIsNone(rota("bus", "Linha 107"))


class Etiquetas(unittest.TestCase):
    def test_categorias(self):
        casos = {
            (("railway", "rail"),): (g.OPERACAO, False),
            (("railway", "rail"), ("service", "yard")): (g.OPERACAO, True),
            (("railway", "narrow_gauge"), ("usage", "tourism")): (g.TURISTICA, False),
            (("railway", "disused"),): (g.DESATIVADA, False),
            (("abandoned:railway", "rail"), ("highway", "track")): (g.ABANDONADA, False),
            (("railway", "construction"), ("construction", "subway")): (g.OBRA, False),
            (("railway", "construction"), ("construction", "station")): None,
            (("railway", "platform"),): None,
        }
        for tags, esperado in casos.items():
            self.assertEqual(g.classificar(dict(tags)), esperado, tags)

    def test_eletrificacao(self):
        self.assertEqual(g.eletrificacao({"electrified": "contact_line", "voltage": "3000", "frequency": "0"}),
                         "3.000 V CC, rede aérea")
        self.assertEqual(g.eletrificacao({"electrified": "contact_line", "voltage": "25000", "frequency": "60"}),
                         "25.000 V CA, rede aérea")
        self.assertEqual(g.eletrificacao({"electrified": "rail"}), "Terceiro trilho")
        self.assertEqual(g.eletrificacao({"electrified": "no"}), "Não")


if __name__ == "__main__":
    unittest.main()
