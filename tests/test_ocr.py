"""Testes do OCR do nível do rio — caso da 1 casa decimal ("0.8").

O gráfico corta o zero do decimal: 0,80 aparece como "0.8" (caixa de
~44 px, em vez de ~56 px). Em 2026-12-05 21:47 a run #16 falhou com
ocr='' nessa caixa e a medição foi perdida; a correção foi rodar os
3 pré-processamentos também em upscale 4x (6 candidatos no total).
Em 2026-12-07 o Thiago avisou que a falha continuava em valores de
1 casa decimal, então os upscales 5x e 6x foram acrescentados (12
candidatos no total) e mais 2 resgates com --psm 6 na máscara m1
(14 candidatos no total) — validados no fixture real "0.8", na
imagem ao vivo e em 50 caixas sintéticas (ver /tmp/test_5x6x.py).

Roda com (a partir de ~/workspace/plantar-scraper/):
    python -m unittest discover -s tests -v

Os testes de imagem são pulados quando OpenCV/pytesseract ou o
binário `tesseract` não estão instalados (o workflow do GitHub
Actions instala os dois).
"""
import shutil
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import scraper  # noqa: E402
from scraper import _parse_value, read_river_level  # noqa: E402

FIXTURE_B64 = PROJECT_ROOT / "tests" / "fixtures" / "grafico_0_8.jpg.b64"
FIXTURE_JPG = PROJECT_ROOT / "tests" / "fixtures" / "grafico_0_8.jpg"

try:
    import cv2  # noqa: F401
    import pytesseract  # noqa: F401
    _OCR_AVAILABLE = shutil.which("tesseract") is not None
except ImportError:
    _OCR_AVAILABLE = False


class TestParseValue(unittest.TestCase):
    def test_single_decimal(self):
        # "0.8" é o valor que o gráfico mostra no lugar de "0.80".
        self.assertEqual(_parse_value("0.8"), 0.8)

    def test_trailing_comma(self):
        # O OCR às vezes traz uma vírgula no fim ("0.75,") — vista
        # nas runs #11 e #12 de 2026-12-05; o valor continua 0.75.
        self.assertEqual(_parse_value("0.75,"), 0.75)

    def test_two_decimals(self):
        self.assertEqual(_parse_value("0.77"), 0.77)

    def test_no_number(self):
        self.assertIsNone(_parse_value(""))
        self.assertIsNone(_parse_value("abc"))

    def test_out_of_range(self):
        self.assertIsNone(_parse_value("9.5"))


@unittest.skipUnless(_OCR_AVAILABLE, "OpenCV/pytesseract/tesseract ausentes")
class TestRiverLevelSingleDecimal(unittest.TestCase):
    def test_fixture_0_8(self):
        # Gráfico real de 2026-12-05 21:50, última caixa "0.8"
        # (21:41:20), série 0.76/0.77/0.77/0.76/0.77/0.77/0.79/0.8/
        # 0.79/0.8. Antes da correção (só upscale 3x) a run #16
        # falhou aqui com ocr=''. O fixture está em base64 (.b64)
        # porque o upload ao GitHub é feito por arquivo de texto;
        # o .jpg original, quando presente, é usado direto.
        import base64

        if FIXTURE_JPG.exists():
            image_bytes = FIXTURE_JPG.read_bytes()
        else:
            image_bytes = base64.b64decode(FIXTURE_B64.read_text())
        result = read_river_level(image_bytes)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.value_m, 0.8)
        self.assertEqual(result.category, "Normal")
        self.assertEqual(result.colour, "green")


if __name__ == "__main__":
    unittest.main()
