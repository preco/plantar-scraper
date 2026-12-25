"""Testes do dashboard diário — agregados do dia e página HTML.

O dashboard lê os agregados no Neon (na mesma conexão do scraper) e
gera docs/index.html, publicado pelo GitHub Pages. Aqui tudo roda com
um banco simulado — nenhum acesso ao Neon de verdade.

Roda com (a partir de ~/workspace/plantar-scraper/):
    python -m unittest discover -s tests -v

O que é verificado:
  - o "dia" é o dia de calendário em America/Sao_Paulo aplicado ao
    measured_at (que o banco guarda em UTC ingênuo): a janela de
    2026-12-08 local vai de 03:00 UTC de 08/12 a 03:00 UTC de 09/12;
  - agregados de hoje e de ontem, mínima/máxima com horário, vento
    máximo com direção, último nível do rio, chuva do dia e as
    últimas medições;
  - a página traz os números em pt-BR (vírgula decimal), a contagem
    "n / 72" e "—" quando não há dado;
  - update_dashboard grava o arquivo e nunca levanta exceção (um
    erro no dashboard não pode quebrar a coleta).
"""
import sys
import unittest
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import scraper  # noqa: E402
import dashboard  # noqa: E402


class FakeCursor:
    def __init__(self, conn):
        self._conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self._conn.executes.append((sql, params))
        return None

    def fetchone(self):
        return self._conn.fetchone_queue.popleft() if self._conn.fetchone_queue else None

    def fetchall(self):
        return self._conn.fetchall_queue.popleft() if self._conn.fetchall_queue else []


class FakeConn:
    def __init__(self, fetchone_results=(), fetchall_results=()):
        self.executes = []
        self.fetchone_queue = deque(fetchone_results)
        self.fetchall_queue = deque(fetchall_results)

    def cursor(self):
        return FakeCursor(self)


class RaisingConn:
    def cursor(self):
        raise RuntimeError("banco fora do ar")


def _stats_conn():
    # Ordem das consultas em fetch_stats: agg hoje, tmin, tmax, vento,
    # agg ontem, rio, chuva (fetchone) e recentes (fetchall).
    return FakeConn(
        fetchone_results=[
            (5, 18.5, 28.3, 23.4, 60, 90, 75, 1010.0, 1020.0,
             datetime(2026, 12, 8, 10, 47)),
            (18.5, datetime(2026, 12, 8, 8, 7)),
            (28.3, datetime(2026, 12, 8, 17, 27)),
            (25.5, "NE", datetime(2026, 12, 8, 15, 7)),
            (72, 17.0, 27.5, 22.0, 55, 88, 70, 1008.0, 1021.0,
             datetime(2026, 12, 7, 23, 47)),
            (0.76, datetime(2026, 12, 8, 10, 47)),
            (2.5, datetime(2026, 12, 8, 10, 47)),
        ],
        fetchall_results=[
            [
                (datetime(2026, 12, 8, 10, 47), 24.1, 84, 1010.5, 6.4, "SSE", 0.76),
                (datetime(2026, 12, 8, 10, 27), 24.3, 83, 1010.7, 5.1, "SE", 0.76),
            ],
            # Pares temperatura/umidade/vento do dia p/ sensação térmica.
            [
                (datetime(2026, 12, 8, 8, 7), 18.5, 90, 3.0, "S"),
                (datetime(2026, 12, 8, 10, 47), 24.1, 84, 6.4, "SSE"),
                (datetime(2026, 12, 8, 17, 27), 28.3, 60, 12.0, "NE"),
            ],
        ],
    )


class TestDashboard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = scraper.Config(db_mapping_file=str(PROJECT_ROOT / "db_mapping.json"))
        scraper.DB_MAPPING = scraper.load_mapping(cfg)

    def test_day_bounds_utc(self):
        from datetime import date
        start, end = dashboard._day_bounds_utc(date(2026, 12, 8))
        self.assertEqual(start, datetime(2026, 12, 8, 3, 0))
        self.assertEqual(end, datetime(2026, 12, 9, 3, 0))
        self.assertIsNone(start.tzinfo)

    def test_fetch_stats(self):
        now = datetime(2026, 12, 8, 11, 0, tzinfo=timezone.utc)  # 08:00 local
        stats = dashboard.fetch_stats(_stats_conn(), now=now)
        self.assertEqual(stats["day"]["n"], 5)
        self.assertEqual(stats["day"]["tmin"], 18.5)
        self.assertEqual(stats["day"]["tmax"], 28.3)
        self.assertAlmostEqual(stats["day"]["tavg"], 23.4)
        self.assertEqual(stats["tmin"], {"value": 18.5, "at": datetime(2026, 12, 8, 8, 7)})
        self.assertEqual(stats["tmax"], {"value": 28.3, "at": datetime(2026, 12, 8, 17, 27)})
        self.assertEqual(stats["wind_max"]["speed"], 25.5)
        self.assertEqual(stats["wind_max"]["direction"], "NE")
        self.assertEqual(stats["river"], {"value": 0.76, "at": datetime(2026, 12, 8, 10, 47)})
        self.assertEqual(stats["rain"], {"value": 2.5, "at": datetime(2026, 12, 8, 10, 47)})
        self.assertEqual(stats["prev"]["n"], 72)
        self.assertEqual(len(stats["recent"]), 2)
        # Sensação térmica: atual e máxima vêm do par mais quente do dia
        # (28,3 °C com 60% -> ~29,9 °C de sensação).
        self.assertAlmostEqual(stats["heat"]["current"], 29.9, delta=1.0)
        self.assertEqual(stats["heat"]["current_at"], datetime(2026, 12, 8, 17, 27))
        self.assertAlmostEqual(stats["heat"]["max"], 29.9, delta=1.0)
        self.assertEqual(stats["heat"]["max_at"], datetime(2026, 12, 8, 17, 27))
        # A janela do dia pedida ao banco é a local (03:00 UTC a 03:00 UTC).
        conn = _stats_conn()
        dashboard.fetch_stats(conn, now=now)
        _, params = conn.executes[0]
        self.assertEqual(params, (datetime(2026, 12, 8, 3, 0),
                                  datetime(2026, 12, 9, 3, 0)))

    def test_render_html_pt_br(self):
        now = datetime(2026, 12, 8, 11, 0, tzinfo=timezone.utc)
        html = dashboard.render_html(dashboard.fetch_stats(_stats_conn(), now=now))
        self.assertIn("5 / 72", html)
        self.assertIn("18,5 °C", html)
        self.assertIn("às 05:07", html)   # mínima às 08:07 UTC = 05:07 local
        self.assertIn("28,3 °C", html)
        self.assertIn("às 14:27", html)   # máxima às 17:27 UTC = 14:27 local
        self.assertIn("23,4 °C", html)
        self.assertIn("0,76 m", html)
        self.assertIn("2,5 mm", html)
        self.assertIn("25,5 km/h", html)
        self.assertIn("NE", html)
        self.assertIn("72 medições • mín 17,0 °C", html)
        self.assertIn("Atualizado às 08:00", html)
        self.assertIn("terça-feira, 08/12/2026", html)
        self.assertIn("24,1", html)       # linha das últimas medições
        self.assertIn("Sensação térmica", html)
        # Botão '?' com a explicação usando os dados reais da medição
        # (28,3 °C × 60% de umidade, vento de 12 km/h NE fora da conta).
        self.assertIn('class="hint"', html)
        self.assertIn("28,3 °C × 60% de umidade", html)
        self.assertIn("vento agora é de 12 km/h NE", html)
        self.assertIn("Rothfusz", html)
        # Umidade: número grande é a última medição (84%), com a média
        # do dia (75%) rotulada na linha de baixo.
        self.assertIn("84 %", html)
        self.assertIn("média do dia 75 %", html)

    def test_heat_index_matches_noaa_chart(self):
        # Valores da tabela do NOAA (índice de calor), convertidos p/ °C.
        self.assertAlmostEqual(dashboard.heat_index_c(30, 70), 35.0, delta=0.6)
        self.assertAlmostEqual(dashboard.heat_index_c(32.2, 70), 40.6, delta=0.6)
        self.assertAlmostEqual(dashboard.heat_index_c(35, 60), 45.0, delta=0.6)
        # Abaixo de ~27 °C a sensação fica perto da temperatura do ar.
        self.assertAlmostEqual(dashboard.heat_index_c(25, 60), 25.1, delta=0.3)
        self.assertIsNone(dashboard.heat_index_c(None, 60))
        self.assertIsNone(dashboard.heat_index_c(30, None))

    def test_render_html_empty_day(self):
        conn = FakeConn(
            fetchone_results=[
                (0, None, None, None, None, None, None, None, None, None),
                None, None, None,
                (0, None, None, None, None, None, None, None, None, None),
                None, None,
            ],
            fetchall_results=[[]],
        )
        now = datetime(2026, 12, 8, 11, 0, tzinfo=timezone.utc)
        html = dashboard.render_html(dashboard.fetch_stats(conn, now=now))
        self.assertIn("0 / 72", html)
        self.assertIn("—", html)
        self.assertIn("Sem medições registradas.", html)

    def test_epagri_decode_parse_roundtrip(self):
        # Codifica como o servidor (XOR com troca simétrica + base64 +
        # marcador final) e confere que decode+parse recuperam o valor.
        import base64
        ka = "17665812"
        plain = ("9999,Outra,-49.0,-28.4,30.0,X,24/12/2026 13:00,4,Epagri;;"
                 "1047,Tubarão - Cetuba/Epagri,-49.01191,-28.43372,33.76,"
                 "Tubarão,24/12/2026 13:00,4,Epagri;;")
        key = dashboard._EPAGRI_KEY_PREFIX + ka
        chars, n, j = list(plain), len(plain), 0
        for i in range(n // 2):
            if j >= len(key):
                j = 0
            k = ord(key[j])
            chars[i], chars[n - 1 - i] = (chr(ord(chars[n - 1 - i]) ^ k),
                                          chr(ord(chars[i]) ^ k))
            j += 1
        marker, j = "", 0
        for i in range(0, len(dashboard._EPAGRI_LPTYA), 2):
            marker += ka[j] + dashboard._EPAGRI_LPTYA[i:i + 2]
            j += 1
        marker += str(j)
        resp = base64.b64encode("".join(chars).encode()).decode() + marker
        decoded = dashboard._epagri_decode(resp, ka)
        self.assertEqual(dashboard._epagri_parse(decoded),
                         (33.76, "24/12/2026 13:00"))
        self.assertIsNone(dashboard._epagri_parse("Tente Novamente"))
        self.assertIsNone(dashboard._epagri_parse("9999,X,0,0,1,Y,24/12/2026 13:00,4,Z;;"))

    def test_render_html_with_epagri_card(self):
        now = datetime(2026, 12, 8, 11, 0, tzinfo=timezone.utc)
        stats = dashboard.fetch_stats(_stats_conn(), now=now)
        # Sem referência: card não aparece.
        self.assertNotIn("Epagri/Ciram", dashboard.render_html(stats))
        stats["epagri"] = {"temp": 33.76, "hum": 82.5,
                           "at": datetime(2026, 12, 8, 8, 0),
                           "sensation": 52.6}
        html = dashboard.render_html(stats)
        self.assertIn("Referência oficial — Epagri/Ciram", html)
        self.assertIn("33,8 °C • 82 %", html)
        self.assertIn("sensação calculada 52,6 °C", html)
        self.assertIn("leitura das 08:00", html)
        self.assertIn("nossa estação às", html)

    def test_update_dashboard_writes_file(self):
        import tempfile
        now = datetime(2026, 12, 8, 11, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "index.html"
            result = dashboard.update_dashboard(_stats_conn(), out_path=out, now=now)
            self.assertEqual(result, str(out))
            self.assertIn("5 / 72", out.read_text(encoding="utf-8"))

    def test_update_dashboard_never_raises(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "index.html"
            self.assertIsNone(dashboard.update_dashboard(RaisingConn(), out_path=out))
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
