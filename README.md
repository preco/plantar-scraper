# Scraper — Plantar Agronomia

Scraper pessoal, gratuito, que roda a cada 20 minutos no GitHub Actions e grava no Neon (Postgres).

**Escopo — só isto:**
- Tabela **Monte Castelo** (estação Ecowitt de Tubarão, ITWH 1090): temperatura, umidade, pressão, vento e chuva do dia.
- **Última medição do nível do Rio Tubarão**, lida por OCR da imagem do gráfico. Não a série completa, não Laguna.
- Radiação solar e UV são lidos do JSON (e vão para o log), mas **não são gravados**: não há coluna para eles no Neon real.

Fontes (verificadas em 2026-12-05, sem login):
- `https://plantaragronomia.eng.br/ecowiit-realtime?region=tubarao`
- `https://plantaragronomia.eng.br/grafico.jpg`
- O Wunderground (`https://plantaragronomia.eng.br/wunderground-station`, ILAGUNI7) **não é buscado**: além de instável, não há tabela para ele no Neon real.

## Como funciona

1. O GitHub Actions acorda a cada 20 minutos (minutos 3, 23 e 43 — fora do topo da hora, porque o GitHub atrasa agendamentos no minuto 0).
2. `scraper.py` busca o JSON da Ecowitt, converte as unidades imperiais (°F → °C, inHg → hPa, mph → km/h, polegadas → mm), baixa o `grafico.jpg`, detecta as caixas coloridas de valor em toda a imagem (não é um recorte fixo verde), pega a última — a mais à direita — e faz OCR.
3. Grava **uma linha em `measurements`** com clima + nível do rio juntos, deduplicando por `measured_at` (um SELECT antes do INSERT — não há UNIQUE além do `id`). Se o OCR falhar ou divergir, o `river_level` fica NULL, mas a linha do clima é gravada mesmo assim.
4. Atualiza a chuva do dia em `daily_measurements`: **uma linha por dia, confirmada pelo Thiago em 2026-12-05** — se já existir linha com `inserted_at` no dia (calendário UTC), faz UPDATE com a chuva do dia mais recente (e atualiza `updated_at`); senão, INSERT.
5. Se o OCR falhar, divergir ou o download falhar, envia um alerta por e-mail via Resend, com a imagem anexada. O alerta tem cooldown de 2 horas guardado na tabela `alert_state`, e um e-mail de recuperação é enviado quando a leitura volta a funcionar.

### OCR — o ponto delicado

As caixas mudam de cor **e** de posição conforme o nível (Baixo azul, Normal verde, Atenção amarelo, Alerta vermelho, Emergência roxo). Por isso o código:

- detecta retângulos saturados com OpenCV em toda a área do gráfico e ordena por X;
- classifica a cor da caixa e guarda a categoria;
- faz a máscara do texto branco por saturação/valor em HSV e inverte — **não** usa só threshold em escala de cinza, porque branco sobre amarelo quase não tem contraste em cinza (mas tem no canal azul / na saturação);
- amplia 3x e roda o Tesseract com `--psm 7`;
- estima o nível pela posição Y do ponto logo abaixo da caixa (calibração em `RIVER_AXIS_Y0` / `RIVER_AXIS_Y8`, padrão 270 / 30 para a imagem 800×400) e marca como `divergente` se diferir mais de 0,15 m do OCR.

Detalhe: o arquivo `grafico.jpg` chega como PNG RGBA com fundo transparente, apesar da extensão. O código compõe a transparência sobre branco antes do OCR — sem isso o fundo vira preto.

**Armadilha do timestamp:** o “Última atualização” da página é o timestamp da estação de Tubarão, não do sensor do rio. O horário do rio é o do último ponto do gráfico; no banco, o rio divide o `measured_at` da linha com o clima (ver a suposição abaixo) e o hash da imagem identifica a medição nos logs.

## Mapeamento do banco real (Neon weather-app-2)

O esquema real foi obtido via API do Neon em 2026-12-05 (dump completo em `neon_schema_actual.sql`, referência em `schema.sql`). As tabelas **já existem** — o scraper nunca as cria (`DB_CREATE_TABLES` é ignorado para elas) e só garante a tabela interna `alert_state`. O mapeamento vive em `db_mapping.json` (o `db_mapping.example.json` é idêntico) e é carregado automaticamente; dá para passar outro com `--db-mapping` ou `DB_MAPPING_FILE`.

| Origem | Coluna em `measurements` |
|---|---|
| temperatura (°C) | `temperature` |
| umidade (%) | `humidity` |
| pressão relativa (hPa) | `atmospheric_pressure` |
| vento (km/h) | `wind_speed` |
| direção do vento (ex.: SE) | `wind_direction` |
| nível do rio, OCR ok (m) | `river_level` |
| timestamp do sensor Ecowitt | `measured_at` |
| hora da gravação | `inserted_at` / `updated_at` (sempre fornecidos, UTC sem fuso) |

| Origem | Coluna em `daily_measurements` |
|---|---|
| chuva do dia (mm) | `precipitation_of_the_day` |

**Descartados (sem coluna no Neon):** radiação solar, UV, sensação térmica, ponto de orvalho, temperatura/umidade interna, pressão absoluta, rajada, direção em graus, chuva por hora/evento/semana/mês/ano, taxa de chuva e o JSON bruto. Eles são lidos do JSON, alguns vão para o log, e não chegam ao INSERT — nada disso cria coluna nova.

**Suposição ainda não confirmada:** `measured_at` = timestamp do sensor Ecowitt (o “Última atualização” da página). Se a Ecowitt falhar e só o rio vier, `measured_at` = hora da execução. Se o Thiago disser que `measured_at` deveria ser outra coisa (ex.: hora da execução sempre), é só trocar em `insert_measurement` no `scraper.py`.

**Confirmado pelo Thiago em 2026-12-05:** `daily_measurements` pega a última medição e atualiza — uma linha por dia (calendário UTC), atualizada a cada ciclo com o `precipitation_of_the_day` mais recente, nunca uma linha nova por execução. É o que `upsert_daily_measurement` faz: SELECT pela data de `inserted_at` de hoje, UPDATE se existir (atualizando `updated_at`), INSERT se não existir.

## Setup

### 1. Neon
1. Pegue a connection string do seu projeto existente no Neon (Dashboard > Connection Details). Prefira a string do pooler, se disponível.
2. O mapeamento já está adaptado ao seu banco real (`db_mapping.json`, tabelas `measurements` e `daily_measurements`). Não rode o `schema.sql` — as tabelas já existem; o arquivo é só referência. A única coisa que falta confirmar é a suposição do `measured_at` (ver seção acima).

### 2. Resend
1. Crie a conta em resend.com com o e-mail que vai receber os alertas — no caso, `perereco@gmail.com`.
2. Em API Keys, crie uma chave com permissão **Sending access** (só enviar). Ela aparece só uma vez e começa com `re_`.
3. Sem domínio verificado, o remetente é `Alerta Rio <onboarding@resend.dev>` e só é possível enviar para o próprio e-mail da conta Resend. Isso já cobre este projeto. Se um dia quiser enviar para outro e-mail, verifique um domínio no Resend.

### 3. GitHub
1. Crie um repositório e suba estes arquivos (`git add .`, commit, push). **Não** suba o `.env` nem o `db_mapping.json` se ele contiver algo sensível — nomes de tabelas, em geral, não são sensíveis, mas confira antes.
2. Em **Settings > Secrets and variables > Actions > New repository secret**, crie exatamente estes 3 secrets:
   - `DATABASE_URL` — connection string do Neon
   - `RESEND_API_KEY` — chave do Resend (`re_...`)
   - `ALERT_EMAIL_TO` — `perereco@gmail.com`
3. Em **Actions > Scrape Plantar Agronomia > Run workflow**, rode manualmente uma vez para testar.
4. Confira os logs da execução e as tabelas no Neon. Se der erro de coluna/tabela inexistente, é o mapeamento — ajuste o `db_mapping.json` e rode de novo.

### Teste local (opcional)
```bash
cp .env.example .env   # preencha com valores reais — nunca commite o .env
sudo apt-get install -y tesseract-ocr tesseract-ocr-por
pip install -r requirements.txt
python scraper.py --dry-run        # sem banco, sem e-mail
python scraper.py                  # execução completa
python scraper.py --image grafico.jpg   # testa só o OCR num arquivo local
```

## Custos / limites (gratuitos)

- **GitHub Actions:** grátis e ilimitado em repositório público. Em repositório privado, o plano Free inclui cerca de 2.000 minutos/mês — a cada 20 minutos são ~2.160 execuções/mês, e cada execução curta conta 1 minuto, então um repositório privado pode estourar um pouco. Prefira repositório público (o código não tem segredos; os segredos ficam nos Secrets).
- **Neon (free):** 0,5 GB de armazenamento — sobra para este volume.
- **Resend (free):** 3.000 e-mails/mês, 100/dia. Com o cooldown de 2h, um dia inteiro de falha gera no máximo 12 alertas.

## Solução de problemas

| Sintoma | O que verificar |
|---|---|
| `Monte Castelo` não atualiza | Veja se `sensor_time` avançou no JSON; a estação pode estar parada. O script deduplica por `measured_at`, então não duplica. |
| Chuva do dia não muda | `daily_measurements` tem uma linha por dia (confirmado): o UPDATE só muda `precipitation_of_the_day` se a chuva do dia no JSON mudou. |
| `river_level` NULL numa linha | Esperado quando o OCR falhou ou divergiu: o valor suspeito não é gravado, mas o clima da linha é. O alerta por e-mail explica o motivo. |
| OCR falha só no amarelo | É o caso mais difícil (branco sobre amarelo). O código tenta 3 pré-processamentos; se todos falharem, o alerta chega com a imagem anexada para conferência manual. Não há imagem real de nível alto para calibrar — o amarelo é uma suposição a partir da legenda. |
| OCR diverge da posição Y | A calibração `RIVER_AXIS_Y0`/`RIVER_AXIS_Y8` pode estar desatualizada se o site mudar o gráfico. Ajuste as variáveis no workflow ou no `.env`. |
| E-mail não chega | Confira se `ALERT_EMAIL_TO` é o e-mail da conta Resend (obrigatório sem domínio verificado) e se a chave é “Sending access”. |
| Wunderground vazio | Esperado e irrelevante: o Wunderground (ILAGUNI7) nem é buscado — não há tabela para ele no Neon real. |
| Workflow não roda no horário | O GitHub pode atrasar agendamentos em horários de pico. Os minutos 3/23/43 reduzem isso, mas não garantem precisão de relógio. |
| `tesseract: command not found` local | O `pip install pytesseract` instala só o wrapper; o binário precisa ser instalado no sistema (`apt install tesseract-ocr`). No Actions isso já está no workflow. |
