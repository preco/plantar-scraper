"""Dashboard diário do scraper Plantar Agronomia (Monte Castelo + Rio Tubarão).

Gera uma página HTML estática (docs/index.html) com os números do dia,
a partir do Neon, na mesma conexão que o scraper já usa para gravar a
medição — ou seja, sem nenhuma consulta extra fora da execução que já
existe. Isso importa no plano gratuito do Neon (100 CU-horas/mês por
projeto, scale-to-zero após 5 min sem uso): cada consulta que acorda o
banco custa no mínimo 5 minutos de computação, então um dashboard que
consultasse o banco a cada visita comeria a cota. Aqui o custo extra é
praticamente zero: umas poucas consultas pequenas na conexão já aberta.

A página é publicada pelo GitHub Pages a partir da pasta docs/ da
branch main. O workflow commita a página 1x por hora (ver scrape.yml);
o conteúdo é recalculado a cada execução do scraper.

"O dia" aqui é o dia de calendário em America/Sao_Paulo, aplicado ao
measured_at (que o banco guarda em UTC ingênuo). A chuva do dia é a
última linha de daily_measurements (o total diário da própria estação,
atualizado a cada ciclo). A contagem esperada é 72 medições/dia (uma
a cada 20 minutos).
"""
import base64
import logging
import math
import os
import time as _time
import urllib.parse
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("plantar-scraper")

LOCAL_TZ = ZoneInfo("America/Sao_Paulo")
EXPECTED_PER_DAY = 72  # uma medição a cada 20 minutos
WEEKDAYS_PT = [
    "segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
    "sexta-feira", "sábado", "domingo",
]


def _day_bounds_utc(day: date) -> tuple[datetime, datetime]:
    """Janela UTC ingênua correspondente a um dia de calendário local."""
    start_local = datetime.combine(day, time.min, tzinfo=LOCAL_TZ)
    start_utc = start_local.astimezone(timezone.utc).replace(tzinfo=None)
    return start_utc, start_utc + timedelta(days=1)


def _to_local(dt: datetime | None) -> datetime | None:
    """Timestamp UTC ingênuo do banco -> datetime em America/Sao_Paulo."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(LOCAL_TZ)


def _fmt_num(value, decimals: int = 1) -> str:
    """Número em pt-BR (vírgula decimal) ou '—' quando não há dado."""
    if value is None:
        return "—"
    return f"{float(value):.{decimals}f}".replace(".", ",")


def _fmt_time(dt: datetime | None) -> str:
    local = _to_local(dt)
    return local.strftime("%H:%M") if local else "—"


def _fmt_day(d: date) -> str:
    return f"{WEEKDAYS_PT[d.weekday()]}, {d.strftime('%d/%m/%Y')}"


def heat_index_c(temp_c, humidity_pct):
    """Sensação térmica (índice de calor) em °C, a partir de temperatura
    e umidade relativa — regressão de Rothfusz usada pelo NOAA (EUA).

    O corpo esfria evaporando suor; com o ar úmido a evaporação cai e a
    sensação fica acima da temperatura do ar. A fórmula pressupõe sombra
    e vento fraco: sol direto aumenta a sensação real, vento diminui.
    Abaixo de ~27 °C o efeito é pequeno e vale a fórmula simples de
    Steadman; acima, o polinômio de Rothfusz (em °F), com os ajustes do
    NOAA para umidade muito baixa ou muito alta.
    """
    if temp_c is None or humidity_pct is None:
        return None
    t = float(temp_c) * 9 / 5 + 32  # °F
    rh = float(humidity_pct)
    simple = 0.5 * (t + 61.0 + (t - 68.0) * 1.2 + rh * 0.094)
    hi = (simple + t) / 2
    if hi >= 80:
        hi = (-42.379 + 2.04901523 * t + 10.14333127 * rh
              - 0.22475541 * t * rh - 0.00683783 * t * t
              - 0.05481717 * rh * rh + 0.00122874 * t * t * rh
              + 0.00085282 * t * rh * rh - 0.00000199 * t * t * rh * rh)
        if rh < 13 and 80 <= t <= 112:
            hi -= ((13 - rh) / 4) * ((17 - abs(t - 95)) / 17) ** 0.5
        elif rh > 85 and 80 <= t <= 87:
            hi += ((rh - 85) / 10) * ((87 - t) / 5)
    return (hi - 32) * 5 / 9


def fetch_stats(conn, now: datetime | None = None) -> dict:
    """Lê os agregados do dia (e de ontem) no Neon. Não grava nada."""
    import scraper

    now_utc = now
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    if now_utc.tzinfo is not None:
        now_utc = now_utc.astimezone(timezone.utc).replace(tzinfo=None)
    today = now_utc.replace(tzinfo=timezone.utc).astimezone(LOCAL_TZ).date()
    yesterday = today - timedelta(days=1)

    m = scraper.DB_MAPPING["measurements"]["columns"]
    t = scraper._ident(scraper._table("measurements"))
    d = scraper.DB_MAPPING["daily_measurements"]["columns"]
    dt = scraper._ident(scraper._table("daily_measurements"))

    def ident(field: str) -> str:
        return scraper._ident(m[field])

    def agg(day: date):
        start, end = _day_bounds_utc(day)
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT COUNT(*), MIN({ident('temperature_c')}), "
                f"MAX({ident('temperature_c')}), AVG({ident('temperature_c')}), "
                f"MIN({ident('humidity_pct')}), MAX({ident('humidity_pct')}), "
                f"AVG({ident('humidity_pct')}), "
                f"MIN({ident('atmospheric_pressure')}), "
                f"MAX({ident('atmospheric_pressure')}), "
                f"MAX({ident('sensor_time')}) "
                f"FROM {t} WHERE {ident('sensor_time')} >= %s "
                f"AND {ident('sensor_time')} < %s",
                (start, end),
            )
            row = cur.fetchone()
        (n, tmin, tmax, tavg, hmin, hmax, havg, pmin, pmax, last_at) = row
        return {"n": n or 0, "tmin": tmin, "tmax": tmax, "tavg": tavg,
                "hmin": hmin, "hmax": hmax, "havg": havg,
                "pmin": pmin, "pmax": pmax, "last_at": last_at}

    def extreme(day: date, column: str, ascending: bool):
        start, end = _day_bounds_utc(day)
        direction = "ASC" if ascending else "DESC"
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {ident(column)}, {ident('sensor_time')} FROM {t} "
                f"WHERE {ident('sensor_time')} >= %s "
                f"AND {ident('sensor_time')} < %s "
                f"AND {ident(column)} IS NOT NULL "
                f"ORDER BY {ident(column)} {direction}, "
                f"{ident('sensor_time')} ASC LIMIT 1",
                (start, end),
            )
            row = cur.fetchone()
        if not row:
            return {"value": None, "at": None}
        return {"value": row[0], "at": row[1]}

    def max_wind(day: date):
        start, end = _day_bounds_utc(day)
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {ident('wind_speed_kmh')}, "
                f"{ident('wind_direction_cardinal')}, {ident('sensor_time')} "
                f"FROM {t} WHERE {ident('sensor_time')} >= %s "
                f"AND {ident('sensor_time')} < %s "
                f"AND {ident('wind_speed_kmh')} IS NOT NULL "
                f"ORDER BY {ident('wind_speed_kmh')} DESC, "
                f"{ident('sensor_time')} ASC LIMIT 1",
                (start, end),
            )
            row = cur.fetchone()
        if not row:
            return {"speed": None, "direction": None, "at": None}
        return {"speed": row[0], "direction": row[1], "at": row[2]}

    stats: dict = {"today": today, "yesterday": yesterday,
                   "generated_at": now_utc}
    stats["day"] = agg(today)
    stats["tmin"] = extreme(today, "temperature_c", ascending=True)
    stats["tmax"] = extreme(today, "temperature_c", ascending=False)
    stats["wind_max"] = max_wind(today)
    stats["prev"] = agg(yesterday)

    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {ident('river_level')}, {ident('sensor_time')} FROM {t} "
            f"WHERE {ident('river_level')} IS NOT NULL "
            f"ORDER BY {ident('sensor_time')} DESC, "
            f"{ident('inserted_at')} DESC LIMIT 1"
        )
        row = cur.fetchone()
    stats["river"] = {"value": row[0], "at": row[1]} if row else {"value": None, "at": None}

    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {scraper._ident(d['precipitation_of_the_day'])}, "
            f"{scraper._ident(d['updated_at'])} FROM {dt} "
            f"ORDER BY {scraper._ident(d['updated_at'])} DESC LIMIT 1"
        )
        row = cur.fetchone()
    stats["rain"] = {"value": row[0], "at": row[1]} if row else {"value": None, "at": None}

    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {ident('sensor_time')}, {ident('temperature_c')}, "
            f"{ident('humidity_pct')}, {ident('atmospheric_pressure')}, "
            f"{ident('wind_speed_kmh')}, {ident('wind_direction_cardinal')}, "
            f"{ident('river_level')} FROM {t} "
            f"ORDER BY {ident('sensor_time')} DESC LIMIT 8"
        )
        stats["recent"] = cur.fetchall()

    # Umidade "agora" = última medição (o card mostra também a média
    # do dia, que sozinha confundia: de manhã a média ainda carrega a
    # umidade alta da madrugada).
    if stats["recent"]:
        stats["humidity_now"] = {"value": stats["recent"][0][2],
                                 "at": stats["recent"][0][0]}
    else:
        stats["humidity_now"] = {"value": None, "at": None}

    # Sensação térmica: calculada medição a medição (temperatura +
    # umidade do mesmo instante), então busca os pares do dia inteiro
    # — no máximo 72 linhas — e tira a atual e a máxima em Python.
    start, end = _day_bounds_utc(today)
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {ident('sensor_time')}, {ident('temperature_c')}, "
            f"{ident('humidity_pct')}, {ident('wind_speed_kmh')}, "
            f"{ident('wind_direction_cardinal')} FROM {t} "
            f"WHERE {ident('sensor_time')} >= %s "
            f"AND {ident('sensor_time')} < %s "
            f"AND {ident('temperature_c')} IS NOT NULL "
            f"AND {ident('humidity_pct')} IS NOT NULL "
            f"ORDER BY {ident('sensor_time')} ASC",
            (start, end),
        )
        heat_rows = cur.fetchall()
    heat = {"current": None, "current_at": None, "current_temp": None,
            "current_hum": None, "current_wind": None, "current_wdir": None,
            "max": None, "max_at": None, "max_temp": None, "max_hum": None}
    for at, temp, hum, wspd, wdir in heat_rows:
        value = heat_index_c(temp, hum)
        if value is None:
            continue
        heat.update(current=value, current_at=at, current_temp=temp,
                    current_hum=hum, current_wind=wspd, current_wdir=wdir)
        if heat["max"] is None or value > heat["max"]:
            heat.update(max=value, max_at=at, max_temp=temp, max_hum=hum)
    if heat["current"] is None and stats["recent"]:
        # Ainda sem medição hoje (madrugada): usa a última registrada.
        at, temp, hum, _press, wspd, wdir = stats["recent"][0][:6]
        heat["current"] = heat_index_c(temp, hum)
        if heat["current"] is not None:
            heat.update(current_at=at, current_temp=temp, current_hum=hum,
                        current_wind=wspd, current_wdir=wdir)
    stats["heat"] = heat

    return stats


_CSS = """
body { font-family: system-ui, -apple-system, sans-serif; margin: 0;
  background: #f4f6f8; color: #1c2733; }
.wrap { max-width: 720px; margin: 0 auto; padding: 16px; }
h1 { font-size: 22px; margin: 4px 0 2px; }
.sub { color: #5a6b7a; margin: 0 0 16px; font-size: 14px; }
.grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 12px; }
.card { background: #fff; border-radius: 12px; padding: 14px 16px;
  box-shadow: 0 1px 3px rgba(0,0,0,.08); }
.card .label { font-size: 12px; text-transform: uppercase; letter-spacing: .05em;
  color: #5a6b7a; }
.card .big { font-size: 30px; font-weight: 700; margin-top: 4px; }
.card .small { font-size: 13px; color: #5a6b7a; margin-top: 2px; }
.wide { grid-column: 1 / -1; }
h2 { font-size: 16px; margin: 20px 0 8px; }
table { width: 100%; border-collapse: collapse; background: #fff;
  border-radius: 12px; overflow: hidden; font-size: 14px;
  box-shadow: 0 1px 3px rgba(0,0,0,.08); }
th, td { padding: 8px 10px; text-align: right; }
th:first-child, td:first-child { text-align: left; }
thead th { background: #e8eef3; font-size: 12px; text-transform: uppercase;
  letter-spacing: .04em; color: #5a6b7a; }
tbody tr + tr td { border-top: 1px solid #eef1f4; }
.foot { color: #5a6b7a; font-size: 12px; margin: 20px 0 8px; line-height: 1.5; }
.labelrow { display: flex; align-items: center; gap: 6px; }
.hint { width: 18px; height: 18px; border-radius: 50%; flex: none;
  border: 1px solid #b9c6d2; background: #eef3f7; color: #5a6b7a;
  font-size: 12px; line-height: 1; cursor: pointer; padding: 0; }
.hint-body { margin-top: 10px; font-size: 13px; color: #3c4c5a;
  line-height: 1.55; border-top: 1px solid #eef1f4; padding-top: 10px; }
.hint-body p { margin: 0 0 8px; }
.hint-body code { display: block; background: #eef3f7; border-radius: 6px;
  padding: 8px 10px; font-size: 11.5px; line-height: 1.5;
  overflow-x: auto; white-space: nowrap; }
[hidden] { display: none; }
@media (max-width: 480px) { .card .big { font-size: 24px; } }
"""


def _heat_hint_html(heat: dict) -> str:
    """Explicação do cálculo da sensação térmica, com os dados reais da
    medição atual e da máxima do dia (atrás do botão '?')."""
    def fahr(temp_c) -> str:
        return _fmt_num(float(temp_c) * 9 / 5 + 32) if temp_c is not None else "—"

    lines = [
        "<p><strong>Como é calculado:</strong> índice de calor (regressão "
        "de Rothfusz, usada pelo NOAA), a partir da temperatura e da "
        "umidade relativa do mesmo instante. O corpo esfria evaporando "
        "suor; com o ar úmido a evaporação cai e a sensação fica acima "
        "da temperatura do ar.</p>"
    ]
    if heat.get("current") is not None:
        lines.append(
            f"<p><strong>Agora</strong> (medição das "
            f"{_fmt_time(heat.get('current_at'))}): "
            f"{_fmt_num(heat.get('current_temp'))} °C × "
            f"{_fmt_num(heat.get('current_hum'), 0)}% de umidade → "
            f"sensação de <strong>{_fmt_num(heat.get('current'))} °C</strong>. "
            f"Na fórmula: {_fmt_num(heat.get('current_temp'))} °C = "
            f"{fahr(heat.get('current_temp'))} °F, e o polinômio abaixo "
            f"devolve {fahr(heat.get('current'))} °F.</p>"
        )
    if heat.get("max") is not None:
        lines.append(
            f"<p><strong>Máxima do dia</strong> (às "
            f"{_fmt_time(heat.get('max_at'))}): "
            f"{_fmt_num(heat.get('max_temp'))} °C × "
            f"{_fmt_num(heat.get('max_hum'), 0)}% de umidade → "
            f"<strong>{_fmt_num(heat.get('max'))} °C</strong> de sensação.</p>"
        )
    wind_note = ""
    if heat.get("current_wind") is not None:
        wind_note = (
            f" O vento agora é de {_fmt_num(heat.get('current_wind'), 0)} "
            f"km/h {_fmt_dir(heat.get('current_wdir'))} e não entra na "
            f"conta: com vento forte a sensação real tende a ser menor; "
            f"no sol direto, maior."
        )
    lines.append(
        "<p>A fórmula pressupõe sombra e vento fraco." + wind_note + "</p>"
        "<p>Polinômio de Rothfusz (T em °F, UR em %; coeficientes "
        "arredondados aqui; abaixo de ~27 °C vale uma fórmula simples, "
        "de Steadman):</p>"
        "<code>HI = −42,379 + 2,049·T + 10,143·UR − 0,225·T·UR "
        "− 0,00684·T² − 0,0548·UR² + 0,00123·T²·UR "
        "+ 0,000853·T·UR² − 0,00000199·T²·UR²</code>"
    )
    return "".join(lines)


def render_html(stats: dict) -> str:
    """Monta a página a partir dos agregados (números já em pt-BR)."""
    day = stats["day"]
    prev = stats["prev"]
    river = stats["river"]
    rain = stats["rain"]
    wind = stats["wind_max"]
    heat = stats.get("heat") or {}
    hum_now = stats.get("humidity_now") or {}
    epagri = stats.get("epagri")
    generated = _to_local(stats["generated_at"])
    gen_str = generated.strftime("%H:%M") if generated else "—"

    rows = ""
    for r in stats["recent"]:
        (at, temp, hum, press, wspd, wdir, river_v) = r
        rows += (
            f"<tr><td>{_fmt_time(at)}</td><td>{_fmt_num(temp)}</td>"
            f"<td>{_fmt_num(hum, 0)}</td><td>{_fmt_num(press, 0)}</td>"
            f"<td>{_fmt_num(wspd, 0)} {_fmt_dir(wdir)}</td>"
            f"<td>{_fmt_num(river_v, 2)}</td></tr>"
        )
    if not rows:
        rows = '<tr><td colspan="6">Sem medições registradas.</td></tr>'

    epagri_card = ""
    epagri_foot = ""
    if epagri:
        ours = ""
        if heat.get("current_temp") is not None:
            ours = (f" • nossa estação às {_fmt_time(heat.get('current_at'))}: "
                    f"{_fmt_num(heat.get('current_temp'))} °C • "
                    f"{_fmt_num(heat.get('current_hum'), 0)} %")
        epagri_card = f"""
<div class="card wide"><div class="label">Referência oficial — Epagri/Ciram, Tubarão (Cetuba)</div>
<div class="big">{_fmt_num(epagri['temp'])} °C • {_fmt_num(epagri['hum'], 0)} %</div>
<div class="small">sensação calculada {_fmt_num(epagri['sensation'])} °C • leitura das {epagri['at'].strftime('%H:%M')}{ours}</div></div>"""
        epagri_foot = (" Referência oficial: Epagri/Ciram (Agroconnect), "
                       "estação Tubarão – Cetuba.")

    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="1200">
<title>Monte Castelo • Rio Tubarão — {_fmt_day(stats['today'])}</title>
<style>{_CSS}</style>
</head>
<body>
<div class="wrap">
<h1>Monte Castelo • Rio Tubarão</h1>
<p class="sub">Dashboard diário — {_fmt_day(stats['today'])}<br>
Atualizado às {gen_str} (horário de Brasília) • dados coletados a cada 20 min, página republicada a cada hora</p>
<div class="grid">
<div class="card"><div class="label">Medições hoje</div>
<div class="big">{day['n']} / {EXPECTED_PER_DAY}</div>
<div class="small">última às {_fmt_time(day['last_at'])}</div></div>
<div class="card"><div class="label">Nível do rio</div>
<div class="big">{_fmt_num(river['value'], 2)} m</div>
<div class="small">última leitura às {_fmt_time(river['at'])}</div></div>
<div class="card"><div class="label">Temperatura mínima</div>
<div class="big">{_fmt_num(stats['tmin']['value'])} °C</div>
<div class="small">às {_fmt_time(stats['tmin']['at'])}</div></div>
<div class="card"><div class="label">Temperatura máxima</div>
<div class="big">{_fmt_num(stats['tmax']['value'])} °C</div>
<div class="small">às {_fmt_time(stats['tmax']['at'])}</div></div>
<div class="card"><div class="label">Temperatura média</div>
<div class="big">{_fmt_num(day['tavg'])} °C</div>
<div class="small">média das {day['n']} medições do dia</div></div>
<div class="card"><div class="label">Chuva do dia</div>
<div class="big">{_fmt_num(rain['value'])} mm</div>
<div class="small">acumulado da estação</div></div>
<div class="card wide"><div class="labelrow"><span class="label">Sensação térmica</span><button type="button" class="hint" data-target="heat-hint" aria-label="Como a sensação térmica é calculada">?</button></div>
<div class="big">{_fmt_num(heat.get('current'))} °C</div>
<div class="small">agora, às {_fmt_time(heat.get('current_at'))} • máxima do dia {_fmt_num(heat.get('max'))} °C às {_fmt_time(heat.get('max_at'))}</div>
<div class="hint-body" id="heat-hint" hidden>{_heat_hint_html(heat)}</div></div>{epagri_card}
<div class="card"><div class="label">Umidade</div>
<div class="big">{_fmt_num(hum_now.get('value'), 0)} %</div>
<div class="small">agora, às {_fmt_time(hum_now.get('at'))} • média do dia {_fmt_num(day['havg'], 0)} % • mín {_fmt_num(day['hmin'], 0)} % • máx {_fmt_num(day['hmax'], 0)} %</div></div>
<div class="card"><div class="label">Vento máximo</div>
<div class="big">{_fmt_num(wind['speed'])} km/h</div>
<div class="small">{_fmt_dir(wind['direction'])} às {_fmt_time(wind['at'])}</div></div>
<div class="card wide"><div class="label">Pressão atmosférica</div>
<div class="big">{_fmt_num(day['pmin'], 0)} – {_fmt_num(day['pmax'], 0)} hPa</div>
<div class="small">mínima e máxima do dia</div></div>
<div class="card wide"><div class="label">Ontem ({_fmt_day(stats['yesterday'])})</div>
<div class="small">{prev['n']} medições • mín {_fmt_num(prev['tmin'])} °C • máx {_fmt_num(prev['tmax'])} °C • média {_fmt_num(prev['tavg'])} °C</div></div>
</div>
<h2>Últimas medições</h2>
<table>
<thead><tr><th>Hora</th><th>Temp °C</th><th>Umid %</th><th>Pressão hPa</th>
<th>Vento</th><th>Rio m</th></tr></thead>
<tbody>{rows}</tbody>
</table>
<p class="foot">Fonte: plantaragronomia.eng.br — estação Ecowitt ITWH 1090
(Monte Castelo, Tubarão) e gráfico do nível do Rio Tubarão.{epagri_foot} Página gerada
automaticamente pelo scraper; os dados são coletados a cada 20 minutos e
a página é republicada a cada hora.</p>
</div>
<script>
document.querySelectorAll('.hint').forEach(function (b) {{
  b.addEventListener('click', function () {{
    var body = document.getElementById(b.dataset.target);
    if (body) body.hidden = !body.hidden;
  }});
}});
</script>
</body>
</html>
"""


def _fmt_dir(direction) -> str:
    return direction if direction else ""


# --- Referência oficial Epagri/Ciram (Agroconnect) -------------------------
# Endpoint interno do mapa do Agroconnect, sem login, descoberto por
# engenharia reversa em 24/12/2026 (detalhes em epagri-endpoint.md).
# Não é API documentada: pode mudar sem aviso. Por isso é fonte
# complementar — qualquer falha aqui só faz o card sumir da página.
_EPAGRI_BASE = "https://ciram.epagri.sc.gov.br/agroconnect/busca.jsp"
_EPAGRI_LPTYA = "CbkYTPgEQbNLja"
_EPAGRI_KEY_PREFIX = "1A853d23"
_EPAGRI_STATION = "1047"  # Tubarão – Cetuba/Epagri
_EPAGRI_TEMP = (192, 3)   # (cd_variavel, grupo) temperatura instantânea
_EPAGRI_HUM = (212, 3)    # umidade relativa instantânea


def _epagri_query(cd_variavel: int, grupo: int, now_ms: int | None = None):
    """Query string + ka (chave de decodificação) como o mapa monta."""
    if now_ms is None:
        now_ms = int(_time.time() * 1000)
    today = datetime.now(LOCAL_TZ)
    data = today.strftime("%d-%m-%Y")
    parte1 = int(math.pow(1, 3) * today.year * (today.month * 12)
                 * (30 * today.day))
    ka = str(now_ms)[:-5]
    params = [("cd_estacao", 0), ("cd_cultura", 0), ("produto", "horario"),
              ("cd_variavel", cd_variavel), ("grupo", grupo), ("data", data),
              ("nhoras", 1), ("estado_", "0"), ("tipoEstacao_", "todas"),
              ("dt", now_ms), ("date", f"{parte1}0"), ("idestacao", ": 0"),
              ("ka", ka)]
    return urllib.parse.urlencode(params, quote_via=urllib.parse.quote), ka


def _epagri_decode(resp: str, ka: str) -> str:
    """Desfaz a ofuscação da resposta (marcador final + base64 + XOR)."""
    resp = resp.replace("\r", "").replace("\n", "")
    marker, j = "", 0
    for i in range(0, len(_EPAGRI_LPTYA), 2):
        marker += ka[j] + _EPAGRI_LPTYA[i:i + 2]
        j += 1
    marker += str(j)
    payload = resp[:resp.rfind(marker)]
    s = base64.b64decode(payload).decode("utf-8")
    key = _EPAGRI_KEY_PREFIX + ka
    chars, n, j = list(s), len(s), 0
    for i in range(n // 2):
        if j >= len(key):
            j = 0
        k = ord(key[j])
        chars[i], chars[n - 1 - i] = (chr(ord(chars[n - 1 - i]) ^ k),
                                      chr(ord(chars[i]) ^ k))
        j += 1
    return "".join(chars)


def _epagri_parse(decoded: str, cd_estacao: str = _EPAGRI_STATION):
    """Extrai (valor, 'DD/MM/YYYY HH:MM') da estação, ou None."""
    if decoded.strip() == "Tente Novamente":
        return None
    for rec in decoded.split(";;"):
        f = rec.replace("\\n", "").split(",")
        if len(f) >= 7 and f[0].strip() == cd_estacao:
            return float(f[4]), f[6].strip()
    return None


def _epagri_value(cd_variavel: int, grupo: int, timeout: int = 45):
    qs, ka = _epagri_query(cd_variavel, grupo)
    req = urllib.request.Request(
        _EPAGRI_BASE + "?" + qs, data=b"", method="POST", headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) "
                          "AppleWebKit/537.36 Chrome/120 Safari/537.36",
            "Referer": "https://ciram.epagri.sc.gov.br/agroconnect/",
            "X-Requested-With": "XMLHttpRequest",
        })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", errors="replace")
    return _epagri_parse(_epagri_decode(raw, ka))


def fetch_epagri():
    """Temperatura/umidade oficiais da Epagri (Tubarão) ou None.

    Nunca levanta exceção: qualquer falha (rede, timeout, mudança no
    endpoint) devolve None e o dashboard segue sem o card.
    """
    try:
        temp = _epagri_value(*_EPAGRI_TEMP)
        hum = _epagri_value(*_EPAGRI_HUM)
        if not temp or not hum:
            return None
        at = datetime.strptime(temp[1], "%d/%m/%Y %H:%M")
        return {"temp": temp[0], "hum": hum[0], "at": at,
                "sensation": heat_index_c(temp[0], hum[0])}
    except Exception as exc:  # noqa: BLE001
        log.warning("Referência Epagri indisponível: %s", exc)
        return None


def update_dashboard(conn, out_path=None, now: datetime | None = None):
    """Calcula os agregados e grava docs/index.html. Nunca levanta exceção:
    devolve o caminho gravado, ou None se não foi possível (a coleta
    continua normalmente — o dashboard é só um extra)."""
    try:
        stats = fetch_stats(conn, now=now)
        # Referência Epagri: só na execução que publica a página
        # (minuto local < 20, a das :07), para não chamar o Agroconnect
        # a cada 20 min. EPAGRI_FORCE=1 força (teste/manual).
        local_now = datetime.now(LOCAL_TZ)
        if local_now.minute < 20 or os.environ.get("EPAGRI_FORCE") == "1":
            stats["epagri"] = fetch_epagri()
        html = render_html(stats)
        path = Path(out_path) if out_path else (
            Path(__file__).resolve().parent / "docs" / "index.html")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(html, encoding="utf-8")
        log.info("Dashboard atualizado em %s", path)
        return str(path)
    except Exception as exc:  # noqa: BLE001
        log.warning("Dashboard não atualizado: %s", exc)
        return None
