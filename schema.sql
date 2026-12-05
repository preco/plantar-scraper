-- ============================================================
-- NÃO RODE — AS TABELAS JÁ EXISTEM. ISTO É SÓ REFERÊNCIA.
-- ============================================================
-- Esquema REAL do Neon do Thiago (projeto weather-app-2,
-- Postgres 15, database weather-app-2, branch main), obtido via
-- API do Neon em 2026-12-05. O dump completo está em
-- neon_schema_actual.sql (inclui neon_auth.* e schema_migrations,
-- que NÃO são do scraper e não devem ser tocados).
--
-- As tabelas abaixo já existem no Neon. Este arquivo existe só
-- para documentar o que o scraper espera encontrar — ele NÃO é
-- executado pelo scraper e NÃO precisa ser rodado. Se rodar mesmo
-- assim, os CREATE TABLE IF NOT EXISTS não alteram nada que já
-- existe. A única tabela que o scraper cria sozinho é alert_state
-- (interna, nova, para o cooldown do alerta de OCR).
--
-- O que NÃO existe (e o scraper NÃO cria):
--   - nenhuma coluna para solar, UV, raw_json, station, sensor_time,
--     chuva mensal/semanal, feels_like, dew_point, indoor, rajada.
--     Esses campos do JSON Ecowitt são descartados na gravação.
--   - nenhuma tabela para o Wunderground (ILAGUNI7): a fonte é
--     ignorada e nem é buscada.
--   - nenhum UNIQUE em measurements além do id: a deduplicação é
--     um SELECT por measured_at antes do INSERT (ver scraper.py).
-- ============================================================

-- Clima (Monte Castelo, ITWH 1090) + nível do rio, JUNTOS, uma
-- linha por ciclo. measured_at = timestamp do sensor Ecowitt
-- (SUPOSIÇÃO 1 — confirmar com o Thiago). river_level é NULL
-- quando o OCR falha ou diverge: o valor suspeito nunca é gravado
-- como se fosse válido, mas a linha do clima é gravada mesmo assim.
CREATE TABLE IF NOT EXISTS public.measurements (
  id bigint NOT NULL DEFAULT nextval('public.measurements_id_seq'::regclass),
  temperature double precision,
  humidity double precision,
  atmospheric_pressure double precision,
  wind_speed double precision,
  wind_direction character varying(255),
  river_level double precision,
  inserted_at timestamp(0) without time zone NOT NULL,
  updated_at timestamp(0) without time zone NOT NULL,
  measured_at timestamp(0) without time zone DEFAULT now(),
  CONSTRAINT measurements_pkey PRIMARY KEY (id)
);

-- Chuva do dia. CONFIRMADO pelo Thiago em 2026-12-05: UMA linha
-- por dia de calendário UTC, atualizada a cada ciclo com o
-- precipitation_of_the_day mais recente — nunca uma linha nova
-- por execução. UPDATE se já existir linha com inserted_at no
-- dia (atualizando também updated_at), senão INSERT.
CREATE TABLE IF NOT EXISTS public.daily_measurements (
  id bigint NOT NULL DEFAULT nextval('public.daily_measurements_id_seq'::regclass),
  precipitation_of_the_day double precision,
  inserted_at timestamp(0) without time zone NOT NULL,
  updated_at timestamp(0) without time zone NOT NULL,
  CONSTRAINT daily_measurements_pkey PRIMARY KEY (id)
);

-- Estado do alerta de OCR (cooldown de 2h). Única tabela criada
-- pelo scraper (CREATE TABLE IF NOT EXISTS em scraper.py).
CREATE TABLE IF NOT EXISTS alert_state (
  alert_key text PRIMARY KEY,         -- 'river_ocr'
  last_alert_at timestamptz,
  last_failure_at timestamptz,
  in_failure boolean NOT NULL DEFAULT false,
  last_reason text,
  updated_at timestamptz NOT NULL DEFAULT now()
);
