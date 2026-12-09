#!/usr/bin/env python3
"""
Scraper — Plantar Agronomia / Climatologia Agrícola
====================================================
Escopo (só isto, nada mais):
  1. Tabela "Monte Castelo" — estação Ecowitt de Tubarão, ITWH 1090
     GET https://plantaragronomia.eng.br/ecowiit-realtime?region=tubarao
  2. Última medição do nível do Rio Tubarão — só existe como imagem
     GET https://plantaragronomia.eng.br/grafico.jpg  (800x400, ~5 min)

Não faz parte do escopo: Laguna / Mar Grosso, nem a série completa
do gráfico (só a última medição).

Fonte NÃO usada (sem tabela no Neon real):
  GET https://plantaragronomia.eng.br/wunderground-station (ILAGUNI7)
  Além de instável em 2026-12-05, não há onde gravá-la — o banco
  real não tem tabela para ela. O scraper nem a busca mais.

Unidades do JSON Ecowitt são imperiais e precisam de conversão:
  °F -> °C, inHg -> hPa, mph -> km/h, polegadas -> mm.

OCR do gráfico — NÃO use um recorte fixo verde:
  as caixas mudam de cor E de posição vertical conforme o nível.
  Legenda: Baixo=azul, Normal=verde, Atenção=amarelo,
  Alerta=vermelho, Emergência=roxo.
  O código detecta retângulos saturados em toda a área do gráfico,
  ordena por X e pega a última (mais à direita). O texto é branco
  sobre fundo saturado: a máscara é feita por saturação/valor (HSV),
  nunca só por threshold em escala de cinza — branco sobre amarelo
  quase não tem contraste em cinza, mas tem no canal azul / saturação.

Alerta por e-mail (Resend) quando o OCR falha / diverge / o
download falha. Com cooldown de 2h guardado no Neon (tabela
alert_state), para não mandar 72 e-mails por dia.

Segredos só por variáveis de ambiente — nunca no código:
  DATABASE_URL, RESEND_API_KEY, ALERT_EMAIL_TO, EMAIL_FROM

BANCO EXISTENTE — ESQUEMA REAL (Neon, obtido via API em 2026-12-05,
ver neon_schema_actual.sql e schema.sql):
  Projeto weather-app-2, Postgres 15, database weather-app-2.
  - public.measurements: id (sequence), temperature, humidity,
    atmospheric_pressure, wind_speed, wind_direction (varchar),
    river_level, inserted_at NOT NULL, updated_at NOT NULL,
    measured_at DEFAULT now(). Clima E rio numa só linha.
  - public.daily_measurements: id (sequence),
    precipitation_of_the_day, inserted_at NOT NULL, updated_at NOT NULL.
  - NÃO existem colunas para solar, UV, raw_json, station,
    sensor_time, chuva mensal/semanal, feels_like, dew_point,
    indoor, etc. Esses campos são lidos do JSON, alguns vão para
    o log, e são DESCARTADOS na gravação — não invente colunas.
  - NÃO existe tabela para o Wunderground (ILAGUNI7): a fonte é
    ignorada, nunca gravada.
  - measurements NÃO tem UNIQUE além do id: a deduplicação é um
    SELECT por measured_at antes do INSERT (não ON CONFLICT).
  - inserted_at / updated_at são NOT NULL sem default: o INSERT
    precisa fornecê-los (agora UTC, sem fuso).
  - Por padrão o scraper NÃO cria tabelas de dados (DB_CREATE_TABLES
    é false, e hoje é ignorado para as tabelas de dados — elas já
    existem). Ele só garante a tabela interna alert_state, que é nova.

  SUPOSIÇÃO (ainda não confirmada — ver README):
  1. measured_at = timestamp do sensor Ecowitt (o "Última
     atualização" da página). Se a Ecowitt falhar e só o rio vier,
     measured_at = hora da execução.

  CONFIRMADO pelo Thiago em 2026-12-05:
  - daily_measurements pega a última medição e atualiza: UMA linha
    por dia (calendário UTC), atualizada a cada ciclo com o
    precipitation_of_the_day mais recente — nunca uma linha nova
    por execução. Se já existir linha com inserted_at no dia, faz
    UPDATE da chuva do dia e de updated_at; senão, INSERT.

Uso:
  python scraper.py                      # execução normal
  python scraper.py --dry-run            # sem banco, sem e-mail
  python scraper.py --image grafico.jpg  # testa OCR num arquivo local
  python scraper.py --no-alert           # sem e-mail mesmo com falha
  python scraper.py --db-mapping db_mapping.json
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

# ---------------------------------------------------------------- config
ECOWITT_URL = "https://plantaragronomia.eng.br/ecowiit-realtime"
GRAFICO_URL = "https://plantaragronomia.eng.br/grafico.jpg"
STATION = "ITWH 1090"
STATION_NAME = "Monte Castelo - Tubarão"
TIMEOUT = 30
USER_AGENT = "plantar-scraper/1.0 (+https://plantaragronomia.eng.br/climatologia-agricola)"

# Calibração do eixo Y do gráfico (imagem 800x400, "Leitura em Metros" 0-8 m).
# Medido na imagem de 2026-12-05: a linha dos pontos fica em y≈247 para
# 0,86 m, com 0 m em y≈270 e 8 m em y≈30 (≈30 px por metro).
# É uma estimativa de validação, não a fonte do valor — o valor é o OCR.
# Ajuste por variável de ambiente se o site mudar o layout do gráfico.
AXIS_Y_0 = int(os.environ.get("RIVER_AXIS_Y0", "270"))   # pixel do 0 m
AXIS_Y_8 = int(os.environ.get("RIVER_AXIS_Y8", "30"))    # pixel do 8 m
DIVERGENCE_M = float(os.environ.get("RIVER_DIVERGENCE_M", "0.15"))
ALERT_COOLDOWN_SECONDS = 2 * 60 * 60  # 2 horas

# Cores da legenda (aproximadas, em BGR para OpenCV).
LEGEND = {
    "Baixo": (255, 0, 0),        # azul
    "Normal": (0, 128, 0),       # verde
    "Atenção": (0, 255, 255),    # amarelo
    "Alerta": (0, 0, 255),       # vermelho
    "Emergência": (128, 0, 128), # roxo
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("plantar-scraper")


@dataclass
class Config:
    database_url: str = field(default_factory=lambda: os.environ.get("DATABASE_URL", ""))
    resend_api_key: str = field(default_factory=lambda: os.environ.get("RESEND_API_KEY", ""))
    alert_email_to: str = field(
        default_factory=lambda: os.environ.get("ALERT_EMAIL_TO", "perereco@gmail.com")
    )
    email_from: str = field(
        default_factory=lambda: os.environ.get(
            "EMAIL_FROM", "Alerta Rio <onboarding@resend.dev>"
        )
    )
    dry_run: bool = False
    no_alert: bool = False
    image_path: str = ""
    ecowitt_file: str = ""
    db_mapping_file: str = field(
        default_factory=lambda: os.environ.get("DB_MAPPING_FILE", "")
    )
    create_tables: bool = field(
        default_factory=lambda: os.environ.get("DB_CREATE_TABLES", "false").lower() == "true"
    )


# ---------------------------------------------------------------- mapeamento do banco
# Esquema REAL do Neon (weather-app-2), obtido via API em 2026-12-05.
# Clima + rio numa só linha de public.measurements; chuva do dia em
# public.daily_measurements. Um campo mapeado para null NÃO é gravado:
# é assim que os campos Ecowitt sem coluna no Neon (solar, UV,
# raw_json, station, chuva mensal/semanal, feels_like, dew_point,
# indoor, rajada, etc.) são descartados — eles existem no dict do
# parse_ecowitt e no log, mas nunca chegam ao INSERT.
# "dedup" em measurements é só documentação: não há UNIQUE além do
# id, então a deduplicação é um SELECT por measured_at antes do
# INSERT (ver measurement_exists), não ON CONFLICT.
DEFAULT_MAPPING: dict = {
    "measurements": {
        "table": "measurements",
        "dedup": ["measured_at"],
        "columns": {
            "temperature_c": "temperature",
            "humidity_pct": "humidity",
            "atmospheric_pressure": "atmospheric_pressure",
            "wind_speed_kmh": "wind_speed",
            "wind_direction_cardinal": "wind_direction",
            "river_level": "river_level",
            "sensor_time": "measured_at",
            "inserted_at": "inserted_at",
            "updated_at": "updated_at",
            # Sem coluna no Neon real — descartados na gravação:
            "station": None, "station_name": None,
            "feels_like_c": None, "app_temp_c": None, "dew_point_c": None,
            "vpd_inhg": None,
            "indoor_temperature_c": None, "indoor_humidity_pct": None,
            "pressure_absolute_hpa": None,
            "wind_gust_kmh": None, "wind_direction_deg": None,
            "rain_rate_mm_hr": None, "rain_daily_mm": None,
            "rain_24h_mm": None, "rain_event_mm": None, "rain_1h_mm": None,
            "rain_weekly_mm": None, "rain_monthly_mm": None,
            "rain_yearly_mm": None,
            "solar_w_m2": None, "uvi": None, "raw_json": None,
        },
    },
    "daily_measurements": {
        "table": "daily_measurements",
        "columns": {
            "precipitation_of_the_day": "precipitation_of_the_day",
            "inserted_at": "inserted_at",
            "updated_at": "updated_at",
        },
    },
    "alert_state": {
        "table": "alert_state",
        "conflict": ["alert_key"],
        "columns": {
            "alert_key": "alert_key", "last_alert_at": "last_alert_at",
            "last_failure_at": "last_failure_at", "in_failure": "in_failure",
            "last_reason": "last_reason",
        },
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in base.items()}
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_mapping(cfg: Config) -> dict:
    """Carrega o mapeamento: arquivo > variáveis de ambiente > padrão."""
    mapping = _deep_merge(DEFAULT_MAPPING, {})
    path = cfg.db_mapping_file or os.environ.get("DB_MAPPING_FILE", "")
    if not path and Path("db_mapping.json").exists():
        path = "db_mapping.json"
    if path:
        try:
            mapping = _deep_merge(mapping, json.loads(Path(path).read_text()))
            log.info("Mapeamento do banco carregado de %s", path)
        except Exception as exc:  # noqa: BLE001
            log.error("Não foi possível ler %s (%s) — usando padrão", path, exc)
    # Overrides rápidos por variável de ambiente (só o nome da tabela).
    for key, env in (
        ("measurements", "TABLE_MEASUREMENTS"),
        ("daily_measurements", "TABLE_DAILY_MEASUREMENTS"),
        ("alert_state", "TABLE_ALERT_STATE"),
    ):
        if os.environ.get(env):
            mapping[key]["table"] = os.environ[env]
    return mapping


# Mapeamento global, carregado no main() antes de qualquer acesso ao banco.
DB_MAPPING: dict = _deep_merge(DEFAULT_MAPPING, {})


def _table(name: str) -> str:
    return DB_MAPPING[name]["table"]


def _col(table: str, field: str) -> str | None:
    return DB_MAPPING[table]["columns"].get(field)


def _ident(name: str) -> str:
    """Identificador SQL entre aspas duplas (evita palavra reservada)."""
    return '"' + name.replace('"', '""') + '"'


# ---------------------------------------------------------------- conversões
def f_to_c(f: float) -> float:
    return round((f - 32) * 5 / 9, 1)


def inhg_to_hpa(v: float) -> float:
    return round(v * 33.8639, 1)


def mph_to_kmh(v: float) -> float:
    return round(v * 1.60934, 1)


def in_to_mm(v: float) -> float:
    return round(v * 25.4, 1)


CARDINALS_16 = [
    "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
    "S", "SSO", "SO", "OSO", "O", "ONO", "NO", "NNO",
]


def deg_to_cardinal(deg: float) -> str:
    return CARDINALS_16[int((deg % 360) / 22.5 + 0.5) % 16]


def _f(data: dict, *path, default=None):
    """Navega em dicts aninhados; devolve default se faltar."""
    cur = data
    for key in path:
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


def _num(data: dict, *path):
    v = _f(data, *path)
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _epoch_to_dt(epoch) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(epoch), tz=timezone.utc)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- Ecowitt
def parse_ecowitt(payload: dict) -> dict:
    """Converte o JSON imperial da Ecowitt para unidades do site."""
    data = payload.get("data", payload)
    outdoor = data.get("outdoor", {})
    indoor = data.get("indoor", {})
    wind = data.get("wind", {})
    pressure = data.get("pressure", {})
    rain = data.get("rainfall", {})
    solar_uvi = data.get("solar_and_uvi", {})

    sensor_time = _epoch_to_dt(_f(outdoor, "temperature", "time"))
    wind_deg = _num(wind, "wind_direction", "value")

    return {
        "station": STATION,
        "station_name": STATION_NAME,
        "sensor_time": sensor_time,
        # ATENÇÃO: o timestamp "Última atualização" da página é este
        # timestamp da estação — NÃO é o timestamp do sensor do rio.
        "temperature_c": f_to_c(_num(outdoor, "temperature", "value")) if _num(outdoor, "temperature", "value") is not None else None,
        "feels_like_c": f_to_c(_num(outdoor, "feels_like", "value")) if _num(outdoor, "feels_like", "value") is not None else None,
        "app_temp_c": f_to_c(_num(outdoor, "app_temp", "value")) if _num(outdoor, "app_temp", "value") is not None else None,
        "dew_point_c": f_to_c(_num(outdoor, "dew_point", "value")) if _num(outdoor, "dew_point", "value") is not None else None,
        "humidity_pct": _num(outdoor, "humidity", "value"),
        "vpd_inhg": _num(outdoor, "vpd", "value"),
        "indoor_temperature_c": f_to_c(_num(indoor, "temperature", "value")) if _num(indoor, "temperature", "value") is not None else None,
        "indoor_humidity_pct": _num(indoor, "humidity", "value"),
        "pressure_relative_hpa": inhg_to_hpa(_num(pressure, "relative", "value")) if _num(pressure, "relative", "value") is not None else None,
        "pressure_absolute_hpa": inhg_to_hpa(_num(pressure, "absolute", "value")) if _num(pressure, "absolute", "value") is not None else None,
        "wind_speed_kmh": mph_to_kmh(_num(wind, "wind_speed", "value")) if _num(wind, "wind_speed", "value") is not None else None,
        "wind_gust_kmh": mph_to_kmh(_num(wind, "wind_gust", "value")) if _num(wind, "wind_gust", "value") is not None else None,
        "wind_direction_deg": wind_deg,
        "wind_direction_cardinal": deg_to_cardinal(wind_deg) if wind_deg is not None else None,
        "rain_rate_mm_hr": in_to_mm(_num(rain, "rain_rate", "value")) if _num(rain, "rain_rate", "value") is not None else None,
        "rain_daily_mm": in_to_mm(_num(rain, "daily", "value")) if _num(rain, "daily", "value") is not None else None,
        # Tubarão NÃO tem rainfall.24_hours (verificado em 2026-12-05).
        "rain_24h_mm": in_to_mm(_num(rain, "24_hours", "value")) if _num(rain, "24_hours", "value") is not None else None,
        "rain_event_mm": in_to_mm(_num(rain, "event", "value")) if _num(rain, "event", "value") is not None else None,
        "rain_1h_mm": in_to_mm(_num(rain, "1_hour", "value")) if _num(rain, "1_hour", "value") is not None else None,
        "rain_weekly_mm": in_to_mm(_num(rain, "weekly", "value")) if _num(rain, "weekly", "value") is not None else None,
        "rain_monthly_mm": in_to_mm(_num(rain, "monthly", "value")) if _num(rain, "monthly", "value") is not None else None,
        "rain_yearly_mm": in_to_mm(_num(rain, "yearly", "value")) if _num(rain, "yearly", "value") is not None else None,
        "solar_w_m2": _num(solar_uvi, "solar", "value"),
        "uvi": _num(solar_uvi, "uvi", "value"),
        # "app_tempin" é um erro de digitação do JSON original — mantido
        # aqui só no raw_json, não como campo convertido. O raw_json
        # é descartado na gravação: não há coluna para ele no Neon.
        "raw_json": payload,
    }


def fetch_ecowitt(session: requests.Session) -> dict:
    r = session.get(ECOWITT_URL, params={"region": "tubarao"}, timeout=TIMEOUT)
    r.raise_for_status()
    payload = r.json()
    if payload.get("code") not in (0, "0", None):
        raise ValueError(f"Ecowitt retornou code={payload.get('code')}: {payload.get('msg')}")
    return parse_ecowitt(payload)


# ---------------------------------------------------------------- OCR do rio
@dataclass
class RiverResult:
    value_m: float | None = None
    category: str | None = None
    colour: str | None = None
    ocr_raw: str = ""
    confidence: float | None = None
    box: dict | None = None
    y_estimate_m: float | None = None
    image_hash: str = ""
    fetched_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    status: str = "failed"  # ok | divergente | failed
    reason: str = ""


VALUE_RE = re.compile(r"(\d(?:[.,]\d{1,2})?)")


def _load_image_rgb(image_bytes: bytes):
    """Carrega a imagem e compõe transparência sobre branco.

    O grafico.jpg chega como PNG RGBA com fundo transparente apesar
    da extensão .jpg — sem compor sobre branco, o fundo vira preto
    e o OCR / a detecção de cor quebram.
    """
    from PIL import Image
    import io

    im = Image.open(io.BytesIO(image_bytes))
    if im.mode in ("RGBA", "LA", "PA"):
        bg = Image.new("RGB", im.size, "white")
        alpha = im.split()[-1] if im.mode in ("RGBA", "LA") else None
        bg.paste(im.convert("RGBA"), mask=alpha)
        return bg
    return im.convert("RGB")


def _classify_colour_hue(hue_deg: float) -> tuple[str, str]:
    """Classifica a cor da caixa pela matiz (OpenCV H 0-179 -> graus)."""
    h = hue_deg % 360
    if 200 <= h <= 260:
        return "Baixo", "blue"
    if 80 <= h <= 170:
        return "Normal", "green"
    if 40 <= h < 80:
        return "Atenção", "yellow"
    if h < 15 or h >= 345:
        return "Alerta", "red"
    if 260 <= h < 345:
        return "Emergência", "purple"
    return "desconhecida", "unknown"


def detect_boxes(image_rgb) -> list[dict]:
    """Detecta retângulos saturados (caixas de valor) em toda a imagem.

    Retorna lista ordenada por X. Cada item: x, y, w, h, hue, category, colour.
    A legenda (y≈330+) e o rodapé são excluídos pelo filtro de y.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        log.warning("OpenCV não disponível — detecção de caixas indisponível")
        return []
    img = np.array(image_rgb)
    bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    # Saturado e com brilho: exclui fundo branco, texto cinza e grade.
    mask = cv2.inRange(hsv, (0, 80, 80), (179, 255, 255))
    # NÃO use MORPH_CLOSE aqui: a base das caixas fica a ~2 px da linha
    # do gráfico, e o fechamento funde caixas com a linha num só
    # contorno gigante (testado em 2026-12-05: 10 caixas viraram 7).
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes = []
    for cnt in contours:
        x, y, w, h = cv2.boundingRect(cnt)
        area = cv2.contourArea(cnt)
        # Caixa de valor: ~60-90 px de largura, ~25-45 de altura na imagem 800x400.
        # A linha do gráfico e a legenda têm proporções muito diferentes.
        if not (35 <= w <= 130 and 18 <= h <= 55):
            continue
        if area < 800 or not (1.2 <= w / max(h, 1) <= 3.8):
            continue
        if y > 320:  # legenda / rodapé
            continue
        if x < 40:  # rótulos do eixo Y
            continue
        roi = hsv[y : y + h, x : x + w]
        # Amostra a borda da caixa (fundo), não o texto branco do meio.
        border = np.concatenate([roi[0:3, :].reshape(-1, 3), roi[-3:, :].reshape(-1, 3)])
        hue = float(np.median(border[:, 0])) * 2  # OpenCV H 0-179 -> graus
        category, colour = _classify_colour_hue(hue)
        boxes.append({"x": int(x), "y": int(y), "w": int(w), "h": int(h),
                      "hue_deg": hue, "category": category, "colour": colour})
    boxes.sort(key=lambda b: b["x"])
    return boxes


def _ocr_candidates(crop_rgb) -> list[tuple[str, float | None]]:
    """Tenta 3 pré-processamentos × 2 upscales e devolve (texto, confiança).

    1. Máscara de branco por HSV (S baixo, V alto) invertida — funciona
       para TODAS as cores, inclusive branco sobre amarelo.
    2. Canal azul com threshold — branco tem B alto, amarelo tem B baixo.
    3. Escala de cinza + Otsu invertido — só como último recurso.
    Nunca use só o método 3: branco sobre amarelo some nele.
    Cada máscara roda em 3x, 4x, 5x e 6x (12 candidatos no total): a caixa
    de 1 casa decimal ("0.8", ~44 px de largura) é mais frágil no 3x —
    em 2026-12-05 21:47 a run #16 voltou ocr='' nos 3 pré-processamentos
    e a medição foi perdida, embora a caixa estivesse detectada e o
    y_est fosse 0.7. No 4x as 3 máscaras leram '0.8' nas 2 imagens reais
    testadas (20/20 caixas certas, sem releitura de '0' como '2').
    Em 2026-12-07 o Thiago avisou que o e-mail de falha continuava
    chegando em todo valor de 1 casa decimal, então o 5x e o 6x foram
    acrescentados: validados localmente em 2026-12-07 no fixture real
    "0.8", na imagem ao vivo "0.74" e em 50 caixas sintéticas de 1 e 2
    casas decimais (alturas 26-42 px) — cada variante de 5x/6x acertou
    49-50/50 e a m1-6x acertou 50/50; os erros observados continuam
    sendo só do ponto decimal ("08", "0.38"), nunca troca de dígito,
    então o consenso pela estimativa Y continua protegendo o valor.
    Por fim, 2 candidatos extras com --psm 6 (bloco uniforme de
    texto) na máscara m1 em 4x e 6x: o psm 6 às vezes lê caixas em que
    o psm 7 devolve vazio, e nas sondas locais acertou 49/50 caixas
    sintéticas e as 2 imagens reais. Total: 14 candidatos.
    """
    import cv2
    import numpy as np
    import pytesseract

    img = np.array(crop_rgb)
    bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    white_mask = cv2.inRange(hsv, (0, 0, 180), (179, 90, 255))
    m1 = cv2.bitwise_not(white_mask)  # texto preto, fundo branco
    _, m2 = cv2.threshold(bgr[:, :, 0], 180, 255, cv2.THRESH_BINARY_INV)
    _, m3 = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    config = "--psm 7 -c tessedit_char_whitelist=0123456789,."
    out = []
    for fx in (3, 4, 5, 6):
        for mask in (m1, m2, m3):
            big = cv2.resize(mask, None, fx=fx, fy=fx,
                             interpolation=cv2.INTER_CUBIC)
            # Borda branca: o Tesseract devolve vazio quando os glifos
            # encostam na borda da imagem. O crop da caixa já vem exato
            # (pad=0 em read_river_level), então a borda aqui é necessária.
            big = cv2.copyMakeBorder(big, 12, 12, 12, 12,
                                     cv2.BORDER_CONSTANT, value=255)
            try:
                text = pytesseract.image_to_string(big, lang="eng", config=config).strip()
            except Exception as exc:  # noqa: BLE001
                log.debug("Tesseract falhou num candidato: %s", exc)
                continue
            conf = None
            try:
                data = pytesseract.image_to_data(
                    big, lang="eng", config=config, output_type=pytesseract.Output.DATAFRAME
                )
                vals = [float(c) for c in data["conf"].dropna() if float(c) >= 0]
                conf = sum(vals) / len(vals) if vals else None
            except Exception:  # noqa: BLE001
                conf = None
            out.append((text, conf))
    # Resgate com --psm 6 (bloco uniforme de texto) na máscara m1:
    # em 2026-12-06 a run #77 voltou ocr='' nos 6 candidatos psm 7
    # numa caixa "0.8" (x=735 y=209 w=44 h=34, y_est 0.7) mesmo com
    # o fix 4x já implantado — ou seja, há variação de renderização
    # (ou de versão do Tesseract no runner) que o psm 7 não cobre.
    # O psm 6 lê algumas dessas caixas. São só 2 candidatos extras
    # e o consenso pela estimativa Y continua valendo, então o ruído
    # extra não vira valor errado: um '0.38' fica a 0.32 do y_est,
    # enquanto o '0.8' certo fica a 0.10.
    for fx in (4, 6):
        big = cv2.resize(m1, None, fx=fx, fy=fx,
                         interpolation=cv2.INTER_CUBIC)
        big = cv2.copyMakeBorder(big, 12, 12, 12, 12,
                                 cv2.BORDER_CONSTANT, value=255)
        try:
            text = pytesseract.image_to_string(
                big, lang="eng",
                config="--psm 6 -c tessedit_char_whitelist=0123456789,.").strip()
        except Exception as exc:  # noqa: BLE001
            log.debug("Tesseract falhou no candidato psm 6: %s", exc)
            continue
        out.append((text, None))
    # NÃO acrescentar candidato --psm 8: testado em 2026-12-05, ele lê
    # sistematicamente o '0' inicial como '2' ("0.82" -> "2.82",
    # "0.86" -> "2.86") nas mesmas imagens em que o psm 7 acerta.
    return out


def _parse_value(text: str) -> float | None:
    m = VALUE_RE.search(text.replace(" ", ""))
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", "."))
    except ValueError:
        return None
    return v if 0 <= v <= 8 else None


def estimate_from_y(image_rgb, box: dict) -> float | None:
    """Estima o nível pela posição do ponto logo abaixo da caixa.

    O ponto (bolinha) fica ~7 px abaixo da base da caixa, sobre a
    linha do gráfico. Usa a calibração AXIS_Y_0 / AXIS_Y_8.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    img = np.array(image_rgb)
    bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (0, 80, 80), (179, 255, 255))
    cx = box["x"] + box["w"] // 2
    strip = mask[box["y"] + box["h"] : box["y"] + box["h"] + 25, max(cx - 6, 0) : cx + 6]
    ys, _ = np.where(strip > 0)
    if len(ys) == 0:
        dot_y = box["y"] + box["h"] + 7
    else:
        dot_y = int(np.median(ys)) + box["y"] + box["h"]
    if AXIS_Y_0 == AXIS_Y_8:
        return None
    return round((AXIS_Y_0 - dot_y) / (AXIS_Y_0 - AXIS_Y_8) * 8, 2)


def read_river_level(image_bytes: bytes) -> RiverResult:
    result = RiverResult(image_hash=hashlib.sha256(image_bytes).hexdigest())
    try:
        image_rgb = _load_image_rgb(image_bytes)
    except Exception as exc:  # noqa: BLE001
        result.reason = f"não foi possível abrir a imagem: {exc}"
        return result

    boxes = detect_boxes(image_rgb)
    if not boxes:
        # Fallback: OCR na imagem inteira e pega o último número válido.
        log.warning("Nenhuma caixa detectada — tentando OCR na imagem inteira")
        try:
            import pytesseract

            text = pytesseract.image_to_string(
                image_rgb, lang="eng",
                config="--psm 6 -c tessedit_char_whitelist=0123456789,.",
            )
            result.ocr_raw = text.strip()
            result.value_m = _parse_value(text)
            if result.value_m is not None:
                result.status = "ok"
                result.reason = "fallback: OCR na imagem inteira (sem caixa detectada)"
            else:
                result.reason = f"OCR na imagem inteira não achou número: {result.ocr_raw!r}"
        except Exception as exc:  # noqa: BLE001
            result.reason = f"fallback de OCR falhou: {exc}"
        return result

    box = boxes[-1]  # última = mais à direita = medição mais recente
    result.box = box
    result.category = box["category"]
    result.colour = box["colour"]
    result.y_estimate_m = estimate_from_y(image_rgb, box)

    # Crop EXATO da caixa, sem pad: testado em 2026-12-05 em 2 imagens
    # (20 caixas), pad=0 acertou 20/20 — inclusive a série da manhã,
    # 0.87/0.87/0.87/0.85/0.86/0.86/0.87/0.87/0.86/0.86, igual ao
    # verificado visualmente. Com pad=3 o psm 7 devolve vazio ou lê o
    # '0' inicial como '2' ("0.86" -> "2.86") na maioria das caixas.
    pad = 0
    crop = image_rgb.crop((
        max(box["x"] - pad, 0), max(box["y"] - pad, 0),
        min(box["x"] + box["w"] + pad, image_rgb.width),
        min(box["y"] + box["h"] + pad, image_rgb.height),
    ))
    candidates = _ocr_candidates(crop)
    # NÃO pegar o primeiro candidato legível: em 2026-12-05 14:27 o
    # primeiro leu '2.86' quando o valor era 0,86 (o '0' virou '2') e
    # só a checagem de divergência salvou de gravar um valor errado.
    # Junta todos os valores legíveis e decide por consenso com a
    # estimativa pela posição Y: o valor escolhido é o mais próximo
    # do y_est; sem y_est, vale o valor mais repetido entre os
    # candidatos (desempate: o primeiro). Isso usa a redundância dos
    # 14 candidatos (3 pré-processamentos × 4 upscales + 2 resgates
    # psm 6) em vez de confiar num só.
    parsed = []
    for text, conf in candidates:
        v = _parse_value(text)
        if v is not None:
            parsed.append((v, text, conf))
    best_value, best_raw, best_conf = None, "", None
    if parsed:
        if result.y_estimate_m is not None:
            best_value, best_raw, best_conf = min(
                parsed, key=lambda vc: abs(vc[0] - result.y_estimate_m))
        else:
            from collections import Counter
            most_common = Counter(v for v, _, _ in parsed).most_common(1)[0][0]
            best_value, best_raw, best_conf = next(
                vc for vc in parsed if vc[0] == most_common)
    if best_value is None and candidates:
        best_raw = candidates[0][0]
        best_conf = candidates[0][1]
    result.value_m = best_value
    result.ocr_raw = best_raw
    result.confidence = best_conf

    if best_value is None:
        result.status = "failed"
        result.reason = (
            f"OCR não leu número na última caixa "
            f"(cor={result.colour}, categoria={result.category}, "
            f"caixa={box}, ocr_raw={best_raw!r})"
        )
        return result
    if result.y_estimate_m is not None and abs(best_value - result.y_estimate_m) > DIVERGENCE_M:
        result.status = "divergente"
        result.reason = (
            f"OCR={best_value} m diverge da estimativa pela posição Y "
            f"({result.y_estimate_m} m, diferença > {DIVERGENCE_M} m) — "
            f"candidatos: {[f'{v} ({r!r})' for v, r, _ in parsed]}"
        )
        return result
    result.status = "ok"
    return result


# ---------------------------------------------------------------- Neon (Postgres)
# Esquema REAL (ver schema.sql e neon_schema_actual.sql). As tabelas
# de dados JÁ existem — o scraper nunca as cria. A única tabela que
# ele garante é alert_state (interna), via ALERT_SCHEMA abaixo — e só
# se ela ainda não existir: o CREATE só roda após um SELECT em
# information_schema confirmar a ausência. Isso importa porque o
# usuário do DATABASE_URL não tem CREATE no schema public (falha
# 2026-12-05, runs 47543268792 e 47544273736): o Postgres verifica a
# permissão do CREATE TABLE IF NOT EXISTS mesmo quando a tabela já
# existe, então emitir o CREATE sempre quebra a conexão. Se a tabela
# não existir e o CREATE falhar por permissão, a coleta continua e os
# alertas passam a ser enviados sem cooldown (ver ALERT_STATE_AVAILABLE).
# DB_CREATE_TABLES=true é aceito mas IGNORADO para as tabelas de
# dados (só loga um aviso): não há nada para criar.
ALERT_STATE_AVAILABLE = True
ALERT_SCHEMA = """
CREATE TABLE IF NOT EXISTS {alert_table} (
  {alert_key} text PRIMARY KEY,
  {last_alert_at} timestamptz,
  {last_failure_at} timestamptz,
  {in_failure} boolean NOT NULL DEFAULT false,
  {last_reason} text,
  updated_at timestamptz NOT NULL DEFAULT now()
);
"""


def get_db(cfg: Config):
    if not cfg.database_url:
        raise RuntimeError("DATABASE_URL não configurada")
    import psycopg

    return psycopg.connect(cfg.database_url, autocommit=True)


def ensure_tables(conn, create_data_tables: bool = False) -> None:
    """Garante alert_state (tabela interna) só se ela ainda não existir.

    As tabelas de dados (measurements, daily_measurements) JÁ existem
    no Neon e nunca são criadas aqui. DB_CREATE_TABLES=true é ignorado.

    Primeiro verifica a existência com um SELECT em information_schema
    (só precisa de SELECT, que o usuário do banco tem). Se a tabela já
    existe, nenhum CREATE é emitido — o usuário sem permissão de CREATE
    não quebra. Se não existe, tenta criar; se o CREATE falhar por
    falta de permissão, marca ALERT_STATE_AVAILABLE=False e a coleta
    continua (alertas sem cooldown, sem travar a gravação).
    """
    global ALERT_STATE_AVAILABLE
    table = _table("alert_state")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = %s",
            (table,),
        )
        if cur.fetchone():
            log.info("alert_state já existe — nenhum CREATE emitido")
            ALERT_STATE_AVAILABLE = True
            if create_data_tables:
                log.warning(
                    "DB_CREATE_TABLES=true é ignorado: measurements e "
                    "daily_measurements já existem no Neon e nunca são criadas aqui"
                )
            return
    try:
        with conn.cursor() as cur:
            cols = DB_MAPPING["alert_state"]["columns"]
            cur.execute(ALERT_SCHEMA.format(
                alert_table=_ident(table),
                alert_key=_ident(cols["alert_key"]),
                last_alert_at=_ident(cols["last_alert_at"]),
                last_failure_at=_ident(cols["last_failure_at"]),
                in_failure=_ident(cols["in_failure"]),
                last_reason=_ident(cols["last_reason"]),
            ))
        log.info("alert_state criada")
        ALERT_STATE_AVAILABLE = True
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "Não foi possível criar alert_state (%s) — a coleta continua "
            "e os alertas serão enviados sem cooldown", exc)
        ALERT_STATE_AVAILABLE = False
    if create_data_tables:
        log.warning(
            "DB_CREATE_TABLES=true é ignorado: measurements e "
            "daily_measurements já existem no Neon e nunca são criadas aqui"
        )


def _naive_utc(dt: datetime | None) -> datetime | None:
    """timestamp(0) sem fuso no Neon: converte para UTC ingênuo, em segundos.

    Inserir um datetime com fuso numa coluna timestamp sem fuso faz o
    Postgres converter pelo TimeZone da sessão — por isso o scraper
    sempre grava UTC ingênuo, nunca aware.
    """
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.replace(microsecond=0)


def _insert_mapped(conn, table_key: str, values: dict) -> bool:
    """INSERT genérico guiado pelo mapeamento. Campos mapeados para
    null são omitidos. Não usa ON CONFLICT: as tabelas reais não têm
    UNIQUE além do id (ver measurement_exists / upsert diário)."""
    mapping = DB_MAPPING[table_key]["columns"]
    pairs = []
    params: list = []
    for field, value in values.items():
        col = mapping.get(field)
        if col is None:
            continue
        pairs.append(_ident(col))
        params.append(value)
    if not pairs:
        raise ValueError(f"mapeamento de {table_key} não tem nenhuma coluna válida")
    table = _ident(_table(table_key))
    sql = f"INSERT INTO {table} ({', '.join(pairs)}) VALUES ({', '.join(['%s'] * len(pairs))})"
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.rowcount == 1


def measurement_exists(conn, measured_at: datetime) -> bool:
    """Deduplicação: measurements não tem UNIQUE além do id, então
    verifica antes do INSERT se já existe linha com esse measured_at."""
    c = DB_MAPPING["measurements"]["columns"]
    t = _ident(_table("measurements"))
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT 1 FROM {t} WHERE {_ident(c['sensor_time'])} = %s LIMIT 1",
            (measured_at,),
        )
        return cur.fetchone() is not None


def insert_measurement(conn, row: dict | None, river: RiverResult | None) -> bool:
    """Uma linha em measurements com clima + rio juntos.

    - measured_at = timestamp do sensor Ecowitt (SUPOSIÇÃO 1). Se a
      Ecowitt falhar e só o rio vier, measured_at = hora da execução.
    - river_level só é gravado quando o OCR está ok. Se o OCR falhar
      ou divergir, river_level fica NULL — o valor suspeito NÃO é
      gravado como se fosse válido — mas a linha do clima é gravada
      mesmo assim, para não perder a medição do Monte Castelo.
    - inserted_at / updated_at são NOT NULL sem default: sempre
      fornecidos aqui, em UTC ingênuo.
    - Campos Ecowitt sem coluna no Neon (solar, UV, raw_json, etc.)
      são descartados pelo mapeamento (null) e não chegam ao INSERT.
    Devolve True se inseriu, False se já existia linha com o mesmo
    measured_at (deduplicado).
    """
    now = _naive_utc(datetime.now(timezone.utc))
    if row is not None and row.get("sensor_time") is not None:
        measured_at = _naive_utc(row["sensor_time"])
    elif river is not None:
        measured_at = _naive_utc(river.fetched_at)
    else:
        measured_at = now
    if measurement_exists(conn, measured_at):
        log.info("Medição com measured_at=%s já existe — deduplicada", measured_at)
        return False
    values = {
        "temperature_c": row["temperature_c"] if row else None,
        "humidity_pct": row["humidity_pct"] if row else None,
        "atmospheric_pressure": row["pressure_relative_hpa"] if row else None,
        "wind_speed_kmh": row["wind_speed_kmh"] if row else None,
        "wind_direction_cardinal": row["wind_direction_cardinal"] if row else None,
        "river_level": river.value_m if river is not None and river.status == "ok" else None,
        "sensor_time": measured_at,
        "inserted_at": now,
        "updated_at": now,
    }
    return _insert_mapped(conn, "measurements", values)


def upsert_daily_measurement(conn, rain_daily_mm: float | None,
                             now: datetime | None = None) -> str:
    """Chuva do dia em daily_measurements.

    CONFIRMADO pelo Thiago em 2026-12-05: daily_measurements pega
    a última medição e atualiza — UMA linha por dia de calendário
    UTC, atualizada a cada ciclo com o precipitation_of_the_day
    mais recente, nunca uma linha nova por execução. Se já existir
    linha com inserted_at no dia, faz UPDATE da chuva do dia e de
    updated_at; senão, INSERT. O dia é delimitado por inserted_at
    em UTC ingênuo (00:00 a 24:00).
    Devolve "inserted", "updated" ou "skipped" (sem chuva do dia).
    """
    if rain_daily_mm is None:
        return "skipped"
    now = _naive_utc(now or datetime.now(timezone.utc))
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    c = DB_MAPPING["daily_measurements"]["columns"]
    t = _ident(_table("daily_measurements"))
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {_ident('id')} FROM {t} "
            f"WHERE {_ident(c['inserted_at'])} >= %s "
            f"AND {_ident(c['inserted_at'])} < %s "
            f"ORDER BY {_ident(c['inserted_at'])} DESC LIMIT 1",
            (day_start, day_end),
        )
        found = cur.fetchone()
        if found:
            cur.execute(
                f"UPDATE {t} SET {_ident(c['precipitation_of_the_day'])} = %s, "
                f"{_ident(c['updated_at'])} = %s WHERE {_ident('id')} = %s",
                (rain_daily_mm, now, found[0]),
            )
            return "updated"
        _insert_mapped(conn, "daily_measurements", {
            "precipitation_of_the_day": rain_daily_mm,
            "inserted_at": now,
            "updated_at": now,
        })
        return "inserted"


# ---------------------------------------------------------------- alerta (Resend)
def _alert_state(conn, key: str = "river_ocr") -> dict:
    global ALERT_STATE_AVAILABLE
    if not ALERT_STATE_AVAILABLE:
        return {"last_alert_at": None, "last_failure_at": None, "in_failure": False}
    c = DB_MAPPING["alert_state"]["columns"]
    t = _ident(_table("alert_state"))
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_ident(c['last_alert_at'])}, {_ident(c['last_failure_at'])}, "
                f"{_ident(c['in_failure'])} FROM {t} WHERE {_ident(c['alert_key'])}=%s",
                (key,),
            )
            row = cur.fetchone()
    except Exception as exc:  # noqa: BLE001
        # Tabela ausente/sem acesso: alertas passam a ser sem cooldown.
        ALERT_STATE_AVAILABLE = False
        log.warning("Não foi possível ler alert_state (%s) — alertas sem cooldown", exc)
        return {"last_alert_at": None, "last_failure_at": None, "in_failure": False}
    if not row:
        return {"last_alert_at": None, "last_failure_at": None, "in_failure": False}
    return {"last_alert_at": row[0], "last_failure_at": row[1], "in_failure": row[2]}


def _set_alert_state(conn, key: str, *, in_failure: bool, alerted: bool,
                     reason: str | None = None) -> None:
    global ALERT_STATE_AVAILABLE
    if not ALERT_STATE_AVAILABLE:
        return
    c = DB_MAPPING["alert_state"]["columns"]
    t = _ident(_table("alert_state"))
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"""INSERT INTO {t} ({_ident(c['alert_key'])}, {_ident(c['last_alert_at'])},
                     {_ident(c['last_failure_at'])}, {_ident(c['in_failure'])}, {_ident(c['last_reason'])})
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT ({_ident(c['alert_key'])}) DO UPDATE SET
                     {_ident(c['last_alert_at'])} = CASE WHEN %s THEN now() ELSE {t}.{_ident(c['last_alert_at'])} END,
                     {_ident(c['last_failure_at'])} = CASE WHEN %s THEN now() ELSE {t}.{_ident(c['last_failure_at'])} END,
                     {_ident(c['in_failure'])} = EXCLUDED.{_ident(c['in_failure'])},
                     {_ident(c['last_reason'])} = EXCLUDED.{_ident(c['last_reason'])},
                     updated_at = now()""",
                (key, None, None, in_failure, reason, alerted, in_failure),
            )
    except Exception as exc:  # noqa: BLE001
        ALERT_STATE_AVAILABLE = False
        log.warning("Não foi possível gravar alert_state (%s) — alertas sem cooldown", exc)


def send_resend_email(cfg: Config, subject: str, text: str,
                      image_bytes: bytes | None = None) -> bool:
    if not cfg.resend_api_key:
        log.warning("RESEND_API_KEY não configurada — alerta NÃO enviado: %s", subject)
        return False
    try:
        import resend

        resend.api_key = cfg.resend_api_key
        params = {
            "from": cfg.email_from,
            "to": [cfg.alert_email_to],
            "subject": subject,
            "text": text,
        }
        if image_bytes:
            params["attachments"] = [{
                "filename": "grafico.jpg",
                "content": base64.b64encode(image_bytes).decode(),
            }]
        result = resend.Emails.send(params)
        log.info("Alerta enviado via Resend id=%s para %s", result.get("id"), cfg.alert_email_to)
        return True
    except Exception as exc:  # noqa: BLE001
        log.error("Falha ao enviar alerta via Resend: %s", exc)
        return False


def maybe_alert(cfg: Config, conn, river: RiverResult, image_bytes: bytes,
                last_valid: float | None) -> None:
    """Alerta na primeira falha, repete só após 2h, e avisa a recuperação."""
    if cfg.no_alert or cfg.dry_run:
        return
    key = "river_ocr"
    state = _alert_state(conn, key) if conn else {"last_alert_at": None, "in_failure": False}
    now = datetime.now(timezone.utc)

    if river.status == "ok":
        if state["in_failure"]:
            send_resend_email(
                cfg, "[Recuperado] Leitura do nível do Rio Tubarão voltou",
                f"A leitura do gráfico voltou a funcionar.\n\n"
                f"Valor atual: {river.value_m} m ({river.category})\n"
                f"Hora da execução: {river.fetched_at.isoformat()}\n",
                image_bytes,
            )
            _set_alert_state(conn, key, in_failure=False, alerted=False, reason="recuperado")
        return

    # Falha / divergência
    last_alert = state["last_alert_at"]
    should_send = last_alert is None or (now - last_alert).total_seconds() >= ALERT_COOLDOWN_SECONDS
    if not should_send:
        log.info("Falha no OCR, mas dentro do cooldown — alerta não repetido")
        _set_alert_state(conn, key, in_failure=True, alerted=False, reason=river.reason)
        return
    text = (
        f"O scraper não conseguiu ler o nível do Rio Tubarão.\n\n"
        f"Hora da execução: {river.fetched_at.isoformat()}\n"
        f"Status: {river.status}\n"
        f"Motivo: {river.reason}\n"
        f"Último valor válido conhecido: {last_valid} m\n"
        f"OCR bruto: {river.ocr_raw!r}\n"
        f"Confiança: {river.confidence}\n"
        f"Cor/categoria detectada: {river.colour} / {river.category}\n"
        f"Estimativa pela posição Y: {river.y_estimate_m} m\n"
        f"Hash da imagem: {river.image_hash}\n\n"
        f"A imagem baixada está anexada. Os dados do Monte Castelo "
        f"continuam sendo gravados normalmente (com river_level nulo "
        f"nesta medição).\n"
    )
    if send_resend_email(cfg, "[Falha] Não foi possível ler o nível do Rio Tubarão",
                         text, image_bytes):
        _set_alert_state(conn, key, in_failure=True, alerted=True, reason=river.reason)


def last_valid_river(conn) -> float | None:
    """Último river_level não nulo em measurements.

    Como valores com OCR falho/divergente são gravados como NULL
    (nunca como se fossem válidos), basta pegar o último não nulo.
    """
    if not conn:
        return None
    c = DB_MAPPING["measurements"]["columns"]
    t = _ident(_table("measurements"))
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {_ident(c['river_level'])} FROM {t} "
            f"WHERE {_ident(c['river_level'])} IS NOT NULL "
            f"ORDER BY {_ident(c['sensor_time'])} DESC, "
            f"{_ident(c['inserted_at'])} DESC LIMIT 1"
        )
        row = cur.fetchone()
    return float(row[0]) if row and row[0] is not None else None


# ---------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scraper Plantar Agronomia")
    parser.add_argument("--dry-run", action="store_true", help="não grava no banco nem envia e-mail")
    parser.add_argument("--no-alert", action="store_true")
    parser.add_argument("--image", default="", help="testa OCR num arquivo local")
    parser.add_argument("--ecowitt-file", default="", help="testa parse num JSON local")
    parser.add_argument("--db-mapping", default="", help="arquivo JSON com o mapeamento tabela/coluna")
    args = parser.parse_args(argv)

    cfg = Config(dry_run=args.dry_run, no_alert=args.no_alert,
                 image_path=args.image, ecowitt_file=args.ecowitt_file,
                 db_mapping_file=args.db_mapping)
    global DB_MAPPING
    DB_MAPPING = load_mapping(cfg)
    log.info("Tabelas: measurements=%s | daily_measurements=%s | alert_state=%s "
             "(DB_CREATE_TABLES=%s, ignorado p/ dados)",
             _table("measurements"), _table("daily_measurements"),
             _table("alert_state"), cfg.create_tables)
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    conn = None
    if not cfg.dry_run:
        try:
            conn = get_db(cfg)
            ensure_tables(conn, create_data_tables=cfg.create_tables)
        except Exception as exc:  # noqa: BLE001
            log.error("Não foi possível conectar no Neon: %s", exc)
            return 1

    exit_code = 0

    # 1) Monte Castelo (Ecowitt Tubarão) — só busca; a gravação é
    # combinada com o rio no passo 3, numa só linha de measurements.
    row = None
    try:
        if cfg.ecowitt_file:
            row = parse_ecowitt(json.loads(Path(cfg.ecowitt_file).read_text()))
        else:
            row = fetch_ecowitt(session)
        log.info("Monte Castelo: %.1f °C, %s%%, %.1f hPa, %.1f km/h %s, chuva dia %.1f mm, UV %s — sensor %s",
                 row["temperature_c"], row["humidity_pct"], row["pressure_relative_hpa"],
                 row["wind_speed_kmh"], row["wind_direction_cardinal"],
                 row["rain_daily_mm"], row["uvi"], row["sensor_time"])
    except Exception as exc:  # noqa: BLE001
        log.error("Falha ao buscar Monte Castelo: %s", exc)
        exit_code = 1

    # 2) Nível do rio (imagem + OCR). O Wunderground (ILAGUNI7) NÃO
    # é buscado: não há tabela para ele no Neon real.
    river = None
    image_bytes = b""
    try:
        if cfg.image_path:
            image_bytes = Path(cfg.image_path).read_bytes()
        else:
            r = session.get(GRAFICO_URL, timeout=TIMEOUT)
            r.raise_for_status()
            image_bytes = r.content
        river = read_river_level(image_bytes)
        log.info("Rio: status=%s valor=%s m categoria=%s cor=%s ocr=%r y_est=%s hash=%s",
                 river.status, river.value_m, river.category, river.colour,
                 river.ocr_raw, river.y_estimate_m, river.image_hash[:12])
        if river.status != "ok":
            log.warning("Rio: %s", river.reason)
        if river.status != "ok" and not cfg.image_path:
            # Segunda tentativa com imagem nova: o grafico.jpg é
            # regerado a cada ~5 min e o download pode pegar a imagem
            # no meio da regeneração (caixa detectada, OCR vazio —
            # foi o que aconteceu em 2026-12-05 14:23). Espera 15 s,
            # baixa de novo e fica com o melhor resultado.
            import time as _time
            _time.sleep(15)
            try:
                r2 = session.get(GRAFICO_URL, timeout=TIMEOUT)
                r2.raise_for_status()
                if r2.content != image_bytes:
                    river2 = read_river_level(r2.content)
                    log.info("Rio (2ª tentativa): status=%s valor=%s m ocr=%r hash=%s",
                             river2.status, river2.value_m, river2.ocr_raw,
                             river2.image_hash[:12])
                    if river2.status == "ok":
                        river, image_bytes = river2, r2.content
            except Exception as exc:  # noqa: BLE001
                log.warning("2ª tentativa do gráfico falhou: %s", exc)
    except Exception as exc:  # noqa: BLE001
        log.error("Falha ao buscar/processar o gráfico do rio: %s", exc)
        river = RiverResult(status="failed", reason=f"download/processamento falhou: {exc}")
        exit_code = 1

    # 3) Gravação combinada: UMA linha em measurements (clima + rio)
    # e o upsert da chuva do dia em daily_measurements.
    last_valid = last_valid_river(conn)
    if conn and (row is not None or river is not None):
        try:
            inserted = insert_measurement(conn, row, river)
            log.info("Medição %s no banco (measurements)",
                     "inserida" if inserted else "já existia (deduplicada por measured_at)")
            if row is not None and inserted:
                daily = upsert_daily_measurement(conn, row["rain_daily_mm"])
                log.info("Chuva do dia: %s em daily_measurements", daily)
        except Exception as exc:  # noqa: BLE001
            log.error("Falha ao gravar no Neon: %s", exc)
            exit_code = 1
    elif conn:
        log.warning("Sem dados de clima nem de rio nesta execução — nada gravado")

    # 4) Alerta de OCR (só com banco, para o cooldown; em dry-run
    # maybe_alert já retorna sem enviar).
    if river is not None:
        if conn:
            maybe_alert(cfg, conn, river, image_bytes, last_valid)
        elif river.status != "ok":
            log.warning("Sem banco: alerta não enviado (sem estado de cooldown)")

    # 5) Dashboard diário (docs/index.html): usa a mesma conexão, não
    # bloqueia a coleta se falhar; o workflow commita 1x por hora e o
    # GitHub Pages publica. update_dashboard nunca levanta exceção.
    if conn:
        try:
            import dashboard
            dashboard.update_dashboard(conn)
        except Exception as exc:  # noqa: BLE001
            log.warning("Dashboard não atualizado: %s", exc)

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
