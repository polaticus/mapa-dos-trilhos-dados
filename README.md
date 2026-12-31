# Ferrovias do Brasil, do OpenStreetMap

Linhas, estações, pátios, pontes e túneis ferroviários do Brasil, extraídos do OpenStreetMap e atualizados toda segunda-feira. É a fonte de dados do app Mapa dos Trilhos.

**Baixar a versão mais nova**

- [`ferrovias-v2.trilhos`](../../releases/latest/download/ferrovias-v2.trilhos): as ferrovias, em JSON.
- [`versao-v2.json`](../../releases/latest/download/versao-v2.json): a data e os quilômetros por tipo.

## Achou um erro no mapa?

Corrija direto em <https://www.openstreetmap.org>. A correção chega aqui na atualização seguinte.

## Como funciona

O GitHub baixa o extrato do Brasil publicado pela [Geofabrik](https://download.geofabrik.de/south-america/brazil.html) e roda o `gerar.py`, que separa as ferrovias, emenda os trechos e simplifica o traçado para três faixas de zoom. O nome e o código (EF-xxx) vêm da própria via ou, se faltarem nela, da rota ferroviária do OpenStreetMap que passa por ali; nomes de rua e códigos de rodovia em leitos antigos ficam de fora. Se a malha encolher mais de 10% de uma vez, ele não publica, porque é sinal de arquivo incompleto.

Para gerar no seu computador:

```
pip install osmium
python gerar.py brazil-latest.osm.pbf
```

A descrição dos campos está no próprio `gerar.py`, em `nivel_detalhe`, `nivel_resumido` e `montar_pontos`.

## Licença dos dados

© colaboradores do [OpenStreetMap](https://www.openstreetmap.org/copyright), sob a licença [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Quem usar precisa dar o crédito e, se distribuir uma versão modificada dos dados, manter a mesma licença.
