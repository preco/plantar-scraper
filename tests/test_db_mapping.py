"""Testes do mapeamento do banco real (Neon weather-app-2) com um
banco simulado — nenhum acesso ao Neon de verdade, nenhum e-mail.

Roda com (a partir de ~/workspace/plantar-scraper/):
    python -m unittest discover -s tests -v

O que é verificado:
  - insert_measurement grava UMA linha em measurements (clima + rio),
    só com colunas que existem no Neon real, sem ON CONFLICT;
  - deduplicação por measured_at (SELECT antes do INSERT);
  - river_level NULL quando o OCR falha ou diverge (o valor
    suspeito nunca é gravado), mas a linha do clima é gravada;
  - linha só com rio quando a Ecowitt falha (measured_at = hora
    da execução);
  - upsert_daily_measurement: UPDATE na linha do dia quando ela
    existe (CONFIRMADO pelo Thiago em 2026-12-05), INSERT quando
    não existe, e nada quando não há chuva do dia;
  - inserted_at / updated_at sempre fornecidos, em UTC ingênuo.
"""
import sys
import unittest
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import scraper  # noqa: E402
from scraper import RiverResult  # noqa: E402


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

    @property
    def rowcount(self):
        if not self._conn.executes:
            return 0
        sql = self._conn.executes[-1][0].strip().upper()
        return 1 if sql.startswith(("INSERT", "UPDATE")) else 0


class FakeConn:
    def __init__(self, fetchone_results=()):
        self.executes = []
        self.fetchone_queue = deque(fetchone_results)

    def cursor(self):
        return FakeCursor(self)


def make_row(sensor_time=None):
    return {
        "station": "ITWH 1090",
        "station_name": "Monte Castelo - Tubarão",
        "sensor_time": sensor_time or datetime(2026, 12, 5, 12, 11, tzinfo=timezone.utc),
        "temperature_c": 28.0,
        "humidity_pct": 60,
        "pressure_relative_hpa": 1023.0,
        "wind_speed_kmh": 10.1,
        "wind_direction_cardinal": "SE",
        "rain_daily_mm": 0.0,
        "uvi": 11,
        "solar_w_m2": 1227.0,
        "raw_json": {"data": {}},
    }


def make_river(status="ok", value=0.86):
    return RiverResult(
        value_m=value if status == "ok" else value,
        category="Normal",
        colour="green",
        ocr_raw="0.86",
        confidence=95.0,
        box={"x": 729, "y": 200, "w": 70, "h": 30},
        y_estimate_m=0.77,
        image_hash="abc123",
        fetched_at=datetime(2026, 12, 5, 12, 11, 30, tzinfo=timezone.utc),
        status=status,
        reason="" if status == "ok" else "OCR falhou",
    )


class TestRealMapping(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Carrega o db_mapping.json REAL do projeto, como o main faz.
        cfg = scraper.Config(db_mapping_file=str(PROJECT_ROOT / "db_mapping.json"))
        scraper.DB_MAPPING = scraper.load_mapping(cfg)

    def test_mapping_uses_only_real_columns(self):
        real_measurements = {
            "temperature", "humidity", "atmospheric_pressure", "wind_speed",
            "wind_direction", "river_level", "measured_at", "inserted_at",
            "updated_at",
        }
        cols = scraper.DB_MAPPING["measurements"]["columns"]
        self.assertTrue(
            {v for v in cols.values() if v is not None} <= real_measurements,
            f"colunas fora do schema real: {set(cols.values()) - real_measurements}",
        )
        self.assertEqual(scraper.DB_MAPPING["measurements"]["table"], "measurements")
        self.assertEqual(
            set(scraper.DB_MAPPING["daily_measurements"]["columns"].values()),
            {"precipitation_of_the_day", "inserted_at", "updated_at"},
        )
        self.assertEqual(scraper.DB_MAPPING["daily_measurements"]["table"],
                         "daily_measurements")

    def test_insert_measurement_combined_ok(self):
        conn = FakeConn(fetchone_results=[None])  # não existe ainda
        self.assertTrue(scraper.insert_measurement(conn, make_row(), make_river()))
        sqls = [s for s, _ in conn.executes]
        self.assertTrue(any("SELECT 1 FROM" in s and "measured_at" in s for s in sqls))
        inserts = [(s, p) for s, p in conn.executes if s.startswith("INSERT")]
        self.assertEqual(len(inserts), 1)
        sql, params = inserts[0]
        self.assertIn('"measurements"', sql)
        self.assertNotIn("ON CONFLICT", sql)
        for col in ('"temperature"', '"humidity"', '"atmospheric_pressure"',
                    '"wind_speed"', '"wind_direction"', '"river_level"',
                    '"measured_at"', '"inserted_at"', '"updated_at"'):
            self.assertIn(col, sql)
        self.assertNotIn("solar", sql)
        self.assertNotIn("uvi", sql)
        self.assertNotIn("raw_json", sql)
        # ordem dos parâmetros acompanha as colunas do INSERT
        self.assertEqual(params[0], 28.0)    # temperature
        self.assertEqual(params[1], 60)      # humidity
        self.assertEqual(params[2], 1023.0)  # atmospheric_pressure
        self.assertEqual(params[3], 10.1)    # wind_speed
        self.assertEqual(params[4], "SE")    # wind_direction
        self.assertEqual(params[5], 0.86)    # river_level
        self.assertEqual(params[6], datetime(2026, 12, 5, 12, 11))  # measured_at, UTC ingênuo
        self.assertIsNone(params[6].tzinfo)
        self.assertIsNone(params[7].tzinfo)  # inserted_at
        self.assertIsNone(params[8].tzinfo)  # updated_at

    def test_insert_measurement_duplicate_skips(self):
        conn = FakeConn(fetchone_results=[(1,)])  # já existe
        self.assertFalse(scraper.insert_measurement(conn, make_row(), make_river()))
        self.assertFalse(any(s.startswith("INSERT") for s, _ in conn.executes))

    def test_insert_measurement_ocr_failed_keeps_weather(self):
        conn = FakeConn(fetchone_results=[None])
        river = make_river(status="failed", value=None)
        self.assertTrue(scraper.insert_measurement(conn, make_row(), river))
        _, params = [x for x in conn.executes if x[0].startswith("INSERT")][0]
        self.assertIsNone(params[5])  # river_level NULL
        self.assertEqual(params[0], 28.0)  # clima gravado mesmo assim

    def test_insert_measurement_divergent_not_stored(self):
        conn = FakeConn(fetchone_results=[None])
        river = make_river(status="divergente", value=0.90)
        self.assertTrue(scraper.insert_measurement(conn, make_row(), river))
        _, params = [x for x in conn.executes if x[0].startswith("INSERT")][0]
        self.assertIsNone(params[5])  # valor divergente não é gravado

    def test_insert_measurement_river_only(self):
        conn = FakeConn(fetchone_results=[None])
        self.assertTrue(scraper.insert_measurement(conn, None, make_river()))
        _, params = [x for x in conn.executes if x[0].startswith("INSERT")][0]
        self.assertIsNone(params[0])  # sem clima
        self.assertEqual(params[5], 0.86)
        self.assertEqual(params[6], datetime(2026, 12, 5, 12, 11, 30))  # fetched_at

    def test_daily_upsert_updates_existing_row(self):
        conn = FakeConn(fetchone_results=[(42,)])
        now = datetime(2026, 12, 5, 12, 11, tzinfo=timezone.utc)
        self.assertEqual(scraper.upsert_daily_measurement(conn, 2.3, now), "updated")
        updates = [(s, p) for s, p in conn.executes if s.startswith("UPDATE")]
        self.assertEqual(len(updates), 1)
        sql, params = updates[0]
        self.assertIn('"daily_measurements"', sql)
        self.assertIn('"precipitation_of_the_day"', sql)
        self.assertIn('"updated_at"', sql)
        self.assertEqual(params, (2.3, datetime(2026, 12, 5, 12, 11), 42))
        self.assertFalse(any(s.startswith("INSERT") for s, _ in conn.executes))

    def test_daily_upsert_inserts_when_no_row_today(self):
        conn = FakeConn(fetchone_results=[None])
        now = datetime(2026, 12, 5, 12, 11, tzinfo=timezone.utc)
        self.assertEqual(scraper.upsert_daily_measurement(conn, 2.3, now), "inserted")
        inserts = [(s, p) for s, p in conn.executes if s.startswith("INSERT")]
        self.assertEqual(len(inserts), 1)
        self.assertIn('"daily_measurements"', inserts[0][0])
        self.assertEqual(inserts[0][1][0], 2.3)

    def test_daily_upsert_skipped_without_rain(self):
        conn = FakeConn()
        self.assertEqual(scraper.upsert_daily_measurement(conn, None), "skipped")
        self.assertEqual(conn.executes, [])

    def test_no_on_conflict_in_data_writes(self):
        conn = FakeConn(fetchone_results=[None, None])
        scraper.insert_measurement(conn, make_row(), make_river())
        scraper.upsert_daily_measurement(conn, 0.0, datetime(2026, 12, 5, 12, 11, tzinfo=timezone.utc))
        for sql, _ in conn.executes:
            self.assertNotIn("ON CONFLICT", sql)

    def test_last_valid_river_reads_measurements(self):
        conn = FakeConn(fetchone_results=[(0.86,)])
        self.assertEqual(scraper.last_valid_river(conn), 0.86)
        sql, _ = conn.executes[0]
        self.assertIn('"measurements"', sql)
        self.assertIn('"river_level"', sql)
        self.assertIn("IS NOT NULL", sql)

    def test_naive_utc(self):
        self.assertEqual(
            scraper._naive_utc(datetime(2026, 12, 5, 12, 11, 30, tzinfo=timezone.utc)),
            datetime(2026, 12, 5, 12, 11, 30),
        )
        self.assertIsNone(scraper._naive_utc(None))


if __name__ == "__main__":
    unittest.main()
