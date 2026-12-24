# Endpoint interno do Agroconnect (Epagri/Ciram) — engenharia reversa

Verificado em **24/12/2026, ~13:26 (America/Sao_Paulo)**. Endpoint público, sem login,
é o mesmo que o mapa do Agroconnect chama no navegador. Não é API documentada:
pode mudar sem aviso (ver "Fragilidades").

## Requisição

`POST https://ciram.epagri.sc.gov.br/agroconnect/busca.jsp?<query>` com corpo vazio
(todos os parâmetros vão na query string, como faz o `$.post(url)` do jQuery no site).

Parâmetros (valores do mapa com as opções padrão, variável meteorológica horária):

| Parâmetro | Valor | Observação |
|---|---|---|
| `cd_estacao` | `0` | `0` = todas as estações (é o que o mapa manda). Filtrar a 1047 no cliente. Testar `1047` direto deu timeout no servidor em 24/12 — não confirmado. |
| `cd_cultura` | `0` | Sem cultura selecionada. |
| `produto` | `horario` | Variáveis meteorológicas horárias. |
| `cd_variavel` | ver tabela abaixo | Código da variável. |
| `grupo` | ver tabela abaixo | Grupo da variável (vem junto no menu). |
| `data` | `DD-MM-YYYY` | Data selecionada; para "agora", a data de hoje. |
| `nhoras` | `1` | "Última Hora". Outras opções do site: 3, 6, 12, 24, 48, 72, 96, 168 (7 dias) etc. |
| `estado_` | `0` | `42` se filtrar só SC; `0` = todos. |
| `tipoEstacao_` | `todas` | Também aceita `epagri` / `outras` conforme os checkboxes do mapa. |
| `dt` | epoch em ms | `Date.now()` do cliente. |
| `date` | checksum | Ver fórmula abaixo. |
| `idestacao` | `: 0` | Formato `"<nome da estação clicada>: <cd_estacao>"`; sem clique, `: 0`. |
| `ka` | epoch ms sem os 5 últimos dígitos | `str(Date.now())[:-5]` (hoje, 8 dígitos). É a chave de decodificação da resposta — precisa ser o mesmo valor usado ao decodificar. |

Checksum `date` (função `encod()` do `js/main.js`):

```
parte1 = int(nhoras**3 * YYYY * (MM*12) * (30*DD))          # data = DD-MM-YYYY
parte2 = int(cd_cultura**3) * len(produto) * (cd_variavel+1) * (cd_estacao+1)
date   = str(parte1) + str(parte2)                            # concatenação de strings
```

Com `cd_cultura=0`, `parte2` é sempre `0`. Exemplo (24-12-2026, nhoras=1):
`date=2100556800`.

Headers usados no teste: `User-Agent` de navegador, `Referer: https://ciram.epagri.sc.gov.br/agroconnect/`,
`X-Requested-With: XMLHttpRequest`. Não foi testado se são obrigatórios.

### Códigos de variável (`produto=horario`)

Extraídos dos `data-var-meteor` do menu no HTML (`elem|cd_variavel|grupo|horario|idvar|-1`):

| Variável | `cd_variavel` | `grupo` |
|---|---|---|
| Temperatura máxima | 203 | 2 |
| Temperatura mínima | 201 | 1 |
| **Temperatura instantânea** | **192** | **3** |
| Temperatura mínima da relva | 571 | 1 |
| Temperatura solo 5 cm | 871 | 3 |
| Temperatura globo negro | 9681 | 3 |
| **Umidade relativa instantânea** | **212** | **3** |
| Umidade relativa máxima | 313 | 2 |
| Umidade relativa mínima | 311 | 1 |
| Pressão nível do mar | 29100 | 3 |
| Molhamento total | 301 | 4 |
| Radiação média (W/m²) | 322 | 3 |
| Brilho solar | 411 | 4 |
| Precipitação total (mm) | 271 | 4 |
| Vento médio | 491 | 3 |
| Direção vento médio | 492 | 0 |
| Vento máximo | 261 | 2 |
| Direção vento máximo | 263 | 2 |

(Pressão nível estação não apareceu no menu capturado; idvar 9 no array `varhora`.)

## Resposta

Texto ofuscado (~28–29 KB para uma variável, todas as estações). Decodificação
(funções `ack3uk`/`prrtyc`/`swtu258` do site):

1. Remover `\r` e `\n` da resposta.
2. Montar o marcador final: intercalar os dígitos de `ka` com pares da constante
   `lptya = "CbkYTPgEQbNLja"`:
   `ka[0]+"Cb"+ka[1]+"kY"+ka[2]+"TP"+ka[3]+"gE"+ka[4]+"Qb"+ka[5]+"NL"+ka[6]+"ja"+"7"`.
   Cortar a resposta no último índice desse marcador (descartar marcador e o que vem depois).
3. Base64-decodificar o restante como UTF-8.
4. XOR com troca simétrica: chave = `"1A853d23" + ka` (constante `cHkdr4` do `js/layout.js`).
   Para `i` de `0` a `len//2 - 1`, com `j` ciclando pela chave:
   `novo[i] = chr(ord(s[len-1-i]) ^ ord(chave[j]))` e
   `novo[len-1-i] = chr(ord(s[i]) ^ ord(chave[j]))`.
   (Caractere central de string ímpar fica como está.)

Se os parâmetros estiverem errados, a resposta decodificada é `Tente Novamente`
(o site mostra alerta de instabilidade nesse caso).

### Formato decodificado

Registros separados por `;;`, campos separados por `,`:

```
1047,Tubarão - Cetuba/Epagri,-49.01191,-28.43372,33.76,Tubarão,24/12/2026 13:00,4,Epagri;;
```

| Índice | Campo | Exemplo |
|---|---|---|
| 0 | código da estação | `1047` |
| 1 | nome da estação | `Tubarão - Cetuba/Epagri` |
| 2 | longitude | `-49.01191` |
| 3 | latitude | `-28.43372` |
| 4 | **valor da variável** | `33.76` |
| 5 | município | `Tubarão` |
| 6 | **data/hora da leitura** (horário local) | `24/12/2026 13:00` |
| 7 | altitude (m) | `4` |
| 8 | proprietário/rede | `Epagri` |

São 228 estações na resposta de temperatura e 222 na de umidade (só entram estações
com dado da variável no período). Filtrar pelo campo 0 == `1047`. Atenção: nomes de
estação podem conter vírgula? Nos registros vistos, não; mas o parse por `split(',')`
é o que o próprio site faz.

## Teste realizado (24/12/2026 ~13:26 BRT)

- Temperatura instantânea (192): estação 1047 = **33,76 °C às 13:00**.
- Umidade instantânea (212): estação 1047 = **82,5% às 13:00**.
- Coerente com a leitura manual do mapa às 12:00 do mesmo dia (33,17 °C / 84,5%).
- Tempo de resposta: ~5–16 s por chamada (servidor lento); uma chamada com
  `cd_estacao=1047` deu timeout de 60 s. Usar timeout generoso e tratar falha
  sem derrubar o dashboard.

## Código de referência (Python, sem dependências)

```python
import base64, math, time, urllib.parse, urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = "https://ciram.epagri.sc.gov.br/agroconnect/busca.jsp"
LPTYA = "CbkYTPgEQbNLja"
CHDR4 = "1A853d23"

def _query(cd_variavel, grupo):
    now_ms = int(time.time() * 1000)
    data = datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%d-%m-%Y")
    dd, mm, yyyy = (int(x) for x in data.split("-"))
    nhoras, produto = 1, "horario"
    parte1 = int(math.pow(nhoras, 3) * yyyy * (mm * 12) * (30 * dd))
    date_check = f"{parte1}0"  # cd_cultura=0 -> parte2=0
    ka = str(now_ms)[:-5]
    params = [("cd_estacao", 0), ("cd_cultura", 0), ("produto", produto),
              ("cd_variavel", cd_variavel), ("grupo", grupo), ("data", data),
              ("nhoras", nhoras), ("estado_", "0"), ("tipoEstacao_", "todas"),
              ("dt", now_ms), ("date", date_check), ("idestacao", ": 0"),
              ("ka", ka)]
    return urllib.parse.urlencode(params, quote_via=urllib.parse.quote), ka

def _decode(resp, ka):
    resp = resp.replace("\r", "").replace("\n", "")
    marker, j = "", 0
    for i in range(0, len(LPTYA), 2):
        marker += ka[j] + LPTYA[i:i+2]; j += 1
    marker += str(j)
    payload = resp[:resp.rfind(marker)]
    s = base64.b64decode(payload).decode("utf-8")
    key = CHDR4 + ka
    chars, n, j = list(s), len(s), 0
    for i in range(n // 2):
        if j >= len(key):
            j = 0
        k = ord(key[j])
        chars[i], chars[n-1-i] = chr(ord(chars[n-1-i]) ^ k), chr(ord(chars[i]) ^ k)
        j += 1
    return "".join(chars)

def epagri_valor(cd_variavel, grupo, cd_estacao="1047", timeout=60):
    """Retorna (valor_float, 'DD/MM/YYYY HH:MM') da estacao, ou None."""
    qs, ka = _query(cd_variavel, grupo)
    req = urllib.request.Request(BASE + "?" + qs, data=b"", method="POST", headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
        "Referer": "https://ciram.epagri.sc.gov.br/agroconnect/",
        "X-Requested-With": "XMLHttpRequest",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", errors="replace")
    decoded = _decode(raw, ka)
    if decoded.strip() == "Tente Novamente":
        return None
    for rec in decoded.split(";;"):
        f = rec.replace("\\n", "").split(",")
        if len(f) >= 7 and f[0].strip() == cd_estacao:
            return float(f[4]), f[6]
    return None

# temperatura instantanea: epagri_valor(192, 3)
# umidade instantanea:     epagri_valor(212, 3)
```

## Fragilidades e limitações

- **Não documentado**: é o endpoint interno do mapa, com JS ofuscado e resposta
  cifrada (XOR + base64). Qualquer mudança no site (constantes `lptya`/`cHkdr4`,
  checksum, parâmetros) quebra a integração sem aviso. Tratar como fonte
  complementar: se falhar, o dashboard deve seguir sem o card.
- **Duas chamadas** (temperatura e umidade são variáveis separadas), cada uma
  trazendo ~220 estações / ~29 KB. Para uso de hora em hora, é tráfego pequeno,
  mas convém não chamar com frequência maior que a do próprio mapa.
- **Servidor lento/instável**: respostas de 5–16 s e um timeout de 60 s no teste.
  Timeout generoso + falha silenciosa são obrigatórios.
- **Horário da leitura** vem no campo 6 (`DD/MM/YYYY HH:MM`, horário local) e pode
  estar defasado em relação ao relógio (estações transmitem de hora em hora).
  Exibir esse horário no card, não o horário da consulta.
- `ka`/`dt` dependem do relógio do cliente; relógio muito errado pode fazer o
  servidor recusar (resposta `Tente Novamente`). Não testado o quanto ele tolera.
- Uso programático de serviço público não documentado: manter volume baixo
  (1–2 chamadas/hora) e User-Agent identificável se for para produção.
