import json
import math
import re
import struct
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import generar_banco as gb  # noqa: E402


class TestDatasetYGenerador(unittest.TestCase):
    def test_dataset_real_es_valido(self):
        with open(gb.DATASET_PATH, "r", encoding="utf-8") as f:
            dataset = json.load(f)
        gb.validar_dataset(dataset)
        self.assertEqual(len(dataset["pares_minimos"]), 40)
        self.assertEqual(len(dataset["frases_cotidianas"]), 24)

    def test_validar_dataset_rechaza_errores(self):
        base = {
            "voces_disponibles": [{"id": "es-ES-AlvaroNeural"}],
            "pares_minimos": [
                {
                    "id": "pm_01",
                    "categoria": "Test",
                    "objetivo": "pasa",
                    "opciones": ["pasa", "tasa"],
                    "texto_tts": "pasa",
                    "voz": "es-ES-AlvaroNeural",
                }
            ],
            "frases_cotidianas": [],
        }

        # Objetivo fuera de opciones
        bad1 = json.loads(json.dumps(base))
        bad1["pares_minimos"][0]["objetivo"] = "casa"
        with self.assertRaises(ValueError):
            gb.validar_dataset(bad1)

        # ID duplicado
        bad2 = json.loads(json.dumps(base))
        bad2["pares_minimos"].append(dict(bad2["pares_minimos"][0]))
        with self.assertRaises(ValueError):
            gb.validar_dataset(bad2)

        # Voz inexistente
        bad3 = json.loads(json.dumps(base))
        bad3["pares_minimos"][0]["voz"] = "voz-falsa"
        with self.assertRaises(ValueError):
            gb.validar_dataset(bad3)

    def test_recortar_y_normalizar_rms_a_menos_20_dbfs(self):
        sr = gb.SAMPLE_RATE
        silencio = np.zeros(int(sr * 0.2), dtype=np.float64)
        t = np.arange(int(sr * 0.6)) / sr
        tono = 0.25 * np.sin(2 * math.pi * 440.0 * t)
        entrada = np.concatenate([silencio, tono, silencio])

        salida = gb.recortar_y_normalizar_rms(entrada, target_dbfs=-20.0)
        energia = salida[np.abs(salida) > 0.005]
        rms = float(np.sqrt(np.mean(energia ** 2)))
        rms_db = 20.0 * math.log10(rms)

        self.assertAlmostEqual(rms_db, -20.0, places=1)
        self.assertLessEqual(float(np.max(np.abs(salida))), 0.98)

    def test_recortar_rechaza_silencio_o_vacio(self):
        with self.assertRaises(ValueError):
            gb.recortar_y_normalizar_rms(np.array([], dtype=np.float64))
        with self.assertRaises(ValueError):
            gb.recortar_y_normalizar_rms(np.zeros(4410, dtype=np.float64))

    def test_escribir_icono_png_valido(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "icon.png"
            gb.escribir_icono_png(out, 64)
            raw = out.read_bytes()
            self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))
            w, h = struct.unpack("!II", raw[16:24])
            self.assertEqual((w, h), (64, 64))


class TestIntegridadProyecto(unittest.TestCase):
    def test_manifest_y_archivos_sincronizados(self):
        with open(gb.DATASET_PATH, "r", encoding="utf-8") as f:
            dataset = json.load(f)
        with open(gb.MANIFEST_PATH, "r", encoding="utf-8") as f:
            manifest = json.load(f)

        banco = manifest["banco"]
        esperados = len(dataset["pares_minimos"]) + len(dataset["frases_cotidianas"])
        self.assertEqual(banco["total_audios"], esperados)

        for item in (*banco["pares_minimos"], *banco["frases_cotidianas"]):
            mp3_path = BASE_DIR / item["archivo"]
            self.assertTrue(mp3_path.exists(), f"Falta {item['archivo']}")
            self.assertGreater(mp3_path.stat().st_size, 1000)
            self.assertGreater(item["rms_dbfs"], -22.5)
            self.assertLess(item["rms_dbfs"], -18.0)

        self.assertTrue(banco.get("babble_archivo"))
        self.assertTrue((BASE_DIR / banco["babble_archivo"]).exists())

        for icon in manifest.get("icons", []):
            if not icon["src"].startswith("data:"):
                self.assertTrue((BASE_DIR / icon["src"]).exists(), f"Falta icono {icon['src']}")

    def test_html_dom_ids_y_pwa(self):
        html = (BASE_DIR / "index.html").read_text(encoding="utf-8")
        self.assertTrue((BASE_DIR / "sw.js").exists())
        self.assertIn('navigator.serviceWorker.register("./sw.js")', html)

        # Verificar que todos los document.getElementById("...") existen en el HTML
        ids_usados = set(re.findall(r'document\.getElementById\("([^"]+)"\)', html))
        self.assertGreater(len(ids_usados), 25)
        for dom_id in ids_usados:
            self.assertIn(f'id="{dom_id}"', html, f"Falta id='{dom_id}' en index.html")


if __name__ == "__main__":
    unittest.main()
