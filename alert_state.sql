-- Tabela interna do scraper Plantar Agronomia (alerta de OCR, cooldown de 2h).
-- Rodar UMA VEZ no Neon (SQL Editor), conectado como dono do banco (perereco),
-- no banco weather-app-2, schema public.
-- Depois de criar, o scraper NÃO precisa mais criar nada: o CREATE TABLE
-- IF NOT EXISTS dele vira no-op e ele só faz INSERT/UPDATE/SELECT.
-- As tabelas measurements e daily_measurements JÁ existem e NÃO são tocadas aqui.

CREATE TABLE IF NOT EXISTS public.alert_state (
  alert_key text PRIMARY KEY,         -- 'river_ocr'
  last_alert_at timestamptz,
  last_failure_at timestamptz,
  in_failure boolean NOT NULL DEFAULT false,
  last_reason text,
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- Se o usuário do DATABASE_URL for diferente do dono do banco, libere o
-- acesso a esta tabela para ele (troque <usuario_do_database_url> pelo
-- usuário da connection string). Se for o mesmo usuário, não precisa.
-- GRANT SELECT, INSERT, UPDATE ON public.alert_state TO <usuario_do_database_url>;
