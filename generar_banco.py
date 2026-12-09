#!/usr/bin/env python3
"""
OídoClaro v2 — Generador de Banco de Audios Neuronales y Normalización RMS (-20.0 dBFS)

Genera voces neuronales en español mediante edge-tts, recorta silencios muertos para medir
el RMS real del habla activa, normaliza exactamente a -20.0 dBFS con protección anti-clipping,
añade márgenes limpios para Bluetooth/MP3 y genera manifest.json (compatible con PWA).
"""

import argparse
import asyncio
import base64
import datetime
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
import zlib
from pathlib import Path

import edge_tts
import numpy as np

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
DATASET_PATH = BASE_DIR / "dataset.json"
MANIFEST_PATH = BASE_DIR / "manifest.json"
AUDIOS_DIR = BASE_DIR / "audios"
ICONS_DIR = BASE_DIR / "icons"
BABBLE_FILENAME = "babble_real.mp3"

SAMPLE_RATE = 44100
TARGET_RMS_DBFS = -20.0
SILENCE_THRESHOLD = 0.0015  # ~ -56 dBFS para preservar colas suaves y respiración natural
PAD_START_MS = 80
PAD_END_MS = 120
COLLAR_MS = 60
MAX_CONCURRENCY = 6

BABBLE_VOCES_FONDO = [
    ("es-MX-JorgeNeural", "+2%", "Pues fíjate que el otro día estuvimos comentando el viaje de la semana pasada y nos fue fenomenal."),
    ("es-MX-DaliaNeural", "-2%", "Yo prefiero pedir el menú del día porque la sopa de verduras siempre sale muy rica y calentita."),
    ("es-AR-TomasNeural", "+4%", "Me dijo mi hermano que pasemos temprano por la estación antes de que empiece a llover fuerte."),
    ("es-AR-ElenaNeural", "+0%", "No te olvides de llevar las llaves de repuesto por si acaso volvemos más tarde de lo previsto."),
    ("es-CO-GonzaloNeural", "-3%", "Estuve buscando aquel libro antiguo en la librería del centro pero me dijeron que llega el martes."),
    ("es-CO-SalomeNeural", "+3%", "Qué alegría verte por aquí después de tanto tiempo, tenemos que sentarnos a tomar un café tranquilo."),
    ("es-CL-LorenzoNeural", "+1%", "Ayer arreglaron el reloj de la plaza y ahora suena mucho más claro cuando dan las campanadas."),
    ("es-CL-CatalinaNeural", "-1%", "Recuerda apuntar en la lista todo lo que falta para la cena del sábado con toda la familia."),
]


def validar_dataset(dataset: dict) -> None:
    """Valida integridad estructural, voces, unicidad de IDs y opciones del dataset."""
    voces = {v["id"] for v in dataset.get("voces_disponibles", []) if "id" in v}
    if not voces:
        raise ValueError("dataset.json no define 'voces_disponibles'.")

    vistos = set()
    pares = dataset.get("pares_minimos", [])
    frases = dataset.get("frases_cotidianas", [])
    if not pares and not frases:
        raise ValueError("dataset.json no contiene ni 'pares_minimos' ni 'frases_cotidianas'.")

    for seccion, items in (("pares_minimos", pares), ("frases_cotidianas", frases)):
        for idx, item in enumerate(items):
            item_id = item.get("id")
            if not item_id or not isinstance(item_id, str):
                raise ValueError(f"{seccion}[{idx}] carece de 'id' válido.")
            if item_id in vistos:
                raise ValueError(f"ID duplicado en dataset.json: {item_id}")
            vistos.add(item_id)

            for campo in ("categoria", "objetivo", "texto_tts", "voz"):
                if not item.get(campo):
                    raise ValueError(f"Ítem '{item_id}' sin campo obligatorio '{campo}'.")

            if item["voz"] not in voces:
                raise ValueError(f"Ítem '{item_id}' usa voz desconocida: {item['voz']}")

            opciones = item.get("opciones", [])
            if not isinstance(opciones, list) or len(opciones) < 2:
                raise ValueError(f"Ítem '{item_id}' debe tener al menos 2 opciones.")
            if len(set(opciones)) != len(opciones):
                raise ValueError(f"Ítem '{item_id}' contiene opciones repetidas: {opciones}")
            if item["objetivo"] not in opciones:
                raise ValueError(
                    f"Ítem '{item_id}': objetivo '{item['objetivo']}' no está en opciones {opciones}"
                )

            if seccion == "frases_cotidianas" and not item.get("pregunta"):
                raise ValueError(f"Frase '{item_id}' sin campo 'pregunta'.")


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    chunk = chunk_type + data
    return struct.pack("!I", len(data)) + chunk + struct.pack("!I", zlib.crc32(chunk) & 0xFFFFFFFF)


def escribir_icono_png(path: Path, size: int) -> None:
    """Genera un icono PNG RGBA limpio sin dependencias externas (Pillow)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cx = cy = (size - 1) / 2.0
    r_outer = size * 0.44
    r_inner = size * 0.31
    corner_r = size * 0.21
    half = size / 2.0

    rows = bytearray()
    for y in range(size):
        rows.append(0)  # filter type 0
        dy = y - cy
        ay = abs(dy)
        for x in range(size):
            dx = x - cx
            ax = abs(dx)

            # Fondo redondeado
            qx = max(ax - (half - corner_r), 0.0)
            qy = max(ay - (half - corner_r), 0.0)
            in_rounded = (qx * qx + qy * qy) <= (corner_r * corner_r)
            if not in_rounded:
                rows.extend((0, 0, 0, 0))
                continue

            dist = math.hypot(dx, dy)
            # Color base #0b4f6c
            r, g, b, a = 11, 79, 108, 255

            # Círculo interior #14749b
            if dist <= r_outer:
                r, g, b = 20, 116, 155

            # Anillo central blanco (representando oído/onda)
            if r_inner * 0.62 <= dist <= r_inner * 0.86 and dx <= size * 0.12:
                r, g, b = 255, 255, 255

            # Ondas sonoras doradas (#ffd166) a la derecha
            for wave_r in (size * 0.20, size * 0.29):
                if abs(dist - wave_r) <= size * 0.028 and dx >= size * 0.05 and abs(dy) <= wave_r * 0.72:
                    r, g, b = 255, 209, 102

            rows.extend((r, g, b, a))

    ihdr = struct.pack("!IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=9)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )
    path.write_bytes(png_bytes)


def crear_icono_pwa_data_uri() -> str:
    """Genera un icono SVG limpio en Data URI para el manifiesto PWA."""
    svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <rect width="512" height="512" rx="112" fill="#0b4f6c"/>
  <circle cx="256" cy="256" r="168" fill="#14749b"/>
  <path d="M225 148c-46 0-82 38-82 86 0 24 9 43 22 61 11 15 18 28 21 47 3 22 18 38 40 38 22 0 38-15 41-35 2-12-7-22-19-22-10 0-17 7-20 15-2 6-5 9-9 9-5 0-9-4-10-12-4-23-13-41-27-60-10-14-16-26-16-41 0-29 22-52 49-52s49 23 49 52c0 16-6 31-17 44-8 9-7 23 2 30 9 8 23 7 31-2 17-20 26-44 26-72 0-48-36-86-82-86z" fill="#ffffff"/>
  <path d="M342 192c-8-7-21-6-28 2-7 8-6 21 2 28 16 14 25 34 25 56s-9 42-25 56c-8 7-9 20-2 28 4 5 10 7 15 7 5 0 10-2 13-5 24-21 38-52 38-86s-14-65-38-86z" fill="#ffd166"/>
</svg>"""
    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


def verificar_ffmpeg() -> str:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError(
            "No se encontró 'ffmpeg' en el PATH del sistema. Instálalo para procesar audio."
        )
    return ffmpeg_bin


def leer_wav_float(wav_path: Path) -> np.ndarray:
    with wave.open(str(wav_path), "rb") as wf:
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)

    if sampwidth != 2:
        raise ValueError(f"Se esperaba PCM 16-bit, recibido {sampwidth * 8}-bit")
    data = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
    if n_channels > 1:
        data = data.reshape(-1, n_channels).mean(axis=1)
    if framerate != SAMPLE_RATE:
        raise ValueError(f"Frecuencia esperada {SAMPLE_RATE} Hz, recibida {framerate} Hz")
    return data


def escribir_wav_float(wav_path: Path, samples: np.ndarray) -> None:
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).round().astype(np.int16)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())


def recortar_y_normalizar_rms(samples: np.ndarray, target_dbfs: float = TARGET_RMS_DBFS):
    """
    Recorta silencios extremos manteniendo un collar natural para no amputar
    consonantes suaves (/s/, /f/, /p/), normaliza el habla activa exactamente a
    `target_dbfs` y añade márgenes limpios al principio y final.
    """
    if samples.size == 0:
        raise ValueError("El audio generado está vacío.")

    # Eliminar posible offset DC
    samples = samples - np.mean(samples)

    activos = np.where(np.abs(samples) > SILENCE_THRESHOLD)[0]
    collar_samples = int(SAMPLE_RATE * COLLAR_MS / 1000.0)

    if activos.size > 0:
        inicio = max(0, int(activos[0]) - collar_samples)
        fin = min(samples.size, int(activos[-1]) + collar_samples + 1)
        nucleo = samples[inicio:fin].copy()
    else:
        nucleo = samples.copy()

    # Calcular RMS solo sobre las muestras con energía real del habla (umbral -45 dBFS)
    # para evitar que las micropausas entre palabras distorsionen la calibración SNR.
    energia = nucleo[np.abs(nucleo) > 0.005]
    if energia.size < int(SAMPLE_RATE * 0.05):
        energia = nucleo

    rms_actual = float(np.sqrt(np.mean(energia ** 2)))
    if rms_actual < 1e-7:
        raise ValueError("RMS demasiado bajo; la síntesis no contiene voz audible.")

    rms_objetivo = 10.0 ** (target_dbfs / 20.0)
    ganancia = rms_objetivo / rms_actual
    nucleo_norm = nucleo * ganancia

    # Limitador suave de seguridad si algún transitorio extremo roza 0.96 (-0.35 dBFS)
    pico = float(np.max(np.abs(nucleo_norm)))
    if pico > 0.96:
        nucleo_norm = np.tanh(nucleo_norm * 0.9) / math.tanh(0.9) * 0.95
        # Reajustar finamente al RMS objetivo tras la compresión suave
        energia2 = nucleo_norm[np.abs(nucleo_norm) > (0.005 * ganancia)]
        if energia2.size > 0:
            rms2 = float(np.sqrt(np.mean(energia2 ** 2)))
            if rms2 > 1e-7:
                nucleo_norm = nucleo_norm * (rms_objetivo / rms2)
                nucleo_norm = np.clip(nucleo_norm, -0.98, 0.98)

    # Micro fundido de 12 ms en los extremos del núcleo para evitar clics y cortes bruscos
    fade_len = min(int(SAMPLE_RATE * 0.012), nucleo_norm.size // 4)
    if fade_len > 1:
        rampa = np.linspace(0.0, 1.0, fade_len)
        nucleo_norm[:fade_len] *= rampa
        nucleo_norm[-fade_len:] *= rampa[::-1]

    pad_inicio = np.zeros(int(SAMPLE_RATE * PAD_START_MS / 1000.0), dtype=np.float64)
    pad_fin = np.zeros(int(SAMPLE_RATE * PAD_END_MS / 1000.0), dtype=np.float64)
    final = np.concatenate([pad_inicio, nucleo_norm, pad_fin])

    return final


def medir_metricas_mp3(ffmpeg_bin: str, mp3_path: Path, tmp_dir: Path) -> dict:
    """Decodifica el MP3 final para verificar RMS real del habla activa y duración."""
    verify_wav = tmp_dir / f"verify_{mp3_path.stem}.wav"
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(mp3_path),
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-sample_fmt",
            "s16",
            str(verify_wav),
        ],
        check=True,
    )
    samples = leer_wav_float(verify_wav)
    duracion_ms = int(round((samples.size / SAMPLE_RATE) * 1000.0))
    energia = samples[np.abs(samples) > 0.005]
    if energia.size == 0:
        energia = samples
    rms = float(np.sqrt(np.mean(energia ** 2)))
    pico = float(np.max(np.abs(samples)))
    rms_db = round(20.0 * math.log10(max(rms, 1e-9)), 2)
    pico_db = round(20.0 * math.log10(max(pico, 1e-9)), 2)
    return {
        "duracion_ms": duracion_ms,
        "rms_dbfs": rms_db,
        "pico_dbfs": pico_db,
    }


async def procesar_item(
    sem: asyncio.Semaphore,
    ffmpeg_bin: str,
    item: dict,
    tipo: str,
    voces_map: dict,
    tmp_dir: Path,
    forzar: bool = False,
) -> dict:
    item_id = item["id"]
    texto = item["texto_tts"]
    voz = item.get("voz", "es-ES-ElviraNeural")
    rate = item.get("rate", "+0%")
    texto_sintesis = (
        texto
        if (tipo != "par_minimo" or any(c in texto for c in ".?!"))
        else f"{texto}."
    )

    raw_mp3 = tmp_dir / f"{item_id}_raw.mp3"
    raw_wav = tmp_dir / f"{item_id}_raw.wav"
    norm_wav = tmp_dir / f"{item_id}_norm.wav"
    out_mp3 = AUDIOS_DIR / f"{item_id}.mp3"

    reutilizado = False
    async with sem:
        if not forzar and out_mp3.exists() and out_mp3.stat().st_size > 256:
            reutilizado = True
        else:
            # 1. Síntesis neuronal con reintento automático ante cortes transitorios
            for intento in range(3):
                try:
                    communicate = edge_tts.Communicate(text=texto_sintesis, voice=voz, rate=rate)
                    await communicate.save(str(raw_mp3))
                    if raw_mp3.exists() and raw_mp3.stat().st_size > 256:
                        break
                except Exception as err:
                    if intento == 2:
                        raise RuntimeError(f"Error TTS en {item_id} ({texto}): {err}") from err
                    await asyncio.sleep(1.0 + intento)

            # 2. Decodificar a WAV mono 44.1 kHz para medición RMS exacta
            subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(raw_mp3),
                    "-ac",
                    "1",
                    "-ar",
                    str(SAMPLE_RATE),
                    "-sample_fmt",
                    "s16",
                    str(raw_wav),
                ],
                check=True,
            )

            # 3. Normalización RMS a -20.0 dBFS
            samples = leer_wav_float(raw_wav)
            samples_norm = recortar_y_normalizar_rms(samples, TARGET_RMS_DBFS)
            escribir_wav_float(norm_wav, samples_norm)

            # 4. Codificar a MP3 final limpio (128 kbps CBR, mono, 44.1 kHz)
            subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(norm_wav),
                    "-codec:a",
                    "libmp3lame",
                    "-b:a",
                    "128k",
                    "-ar",
                    str(SAMPLE_RATE),
                    "-ac",
                    "1",
                    str(out_mp3),
                ],
                check=True,
            )

        # 5. Verificación acústica post-codificación
        metricas = medir_metricas_mp3(ffmpeg_bin, out_mp3, tmp_dir)
        voz_info = voces_map.get(voz, {"nombre": voz, "genero": "neutra"})

        enriquecido = dict(item)
        enriquecido["tipo"] = tipo
        enriquecido["archivo"] = f"audios/{item_id}.mp3"
        enriquecido["voz_nombre"] = voz_info["nombre"]
        enriquecido["voz_genero"] = voz_info["genero"]
        enriquecido["duracion_ms"] = metricas["duracion_ms"]
        enriquecido["rms_dbfs"] = metricas["rms_dbfs"]
        enriquecido["pico_dbfs"] = metricas["pico_dbfs"]

        estado = "REUS" if reutilizado else "OK  "
        print(
            f"  [{estado}] {item_id:<6} | {voz_info['nombre']:<7} | "
            f"RMS: {metricas['rms_dbfs']:>6.2f} dBFS | "
            f"Pico: {metricas['pico_dbfs']:>6.2f} dBFS | "
            f"{metricas['duracion_ms']:>4} ms | {texto}"
        )
        return enriquecido


async def generar_babble_real(
    sem: asyncio.Semaphore,
    ffmpeg_bin: str,
    frases_ok: list,
    tmp_dir: Path,
    forzar: bool = False,
) -> str | None:
    """
    Construye un bucle continuo de 12 s de murmullo multihablante real ('babble')
    usando 8 voces distintas a las del locutor principal, con filtrado suave de
    distancia de sala (para no confundir su timbre con el interlocutor principal)
    y normalizado exactamente a -20.0 dBFS.
    """
    babble_path = AUDIOS_DIR / BABBLE_FILENAME
    if not forzar and babble_path.exists() and babble_path.stat().st_size > 1024:
        return f"audios/{BABBLE_FILENAME}"

    dur_sec = 12
    total_samples = SAMPLE_RATE * dur_sec
    mezcla = np.zeros(total_samples, dtype=np.float64)

    async def _sintetizar_fondo(idx: int, voz: str, rate: str, texto: str) -> Path | None:
        raw_mp3 = tmp_dir / f"babble_bg_{idx}.mp3"
        wav_tmp = tmp_dir / f"babble_bg_{idx}.wav"
        async with sem:
            for intento in range(3):
                try:
                    comm = edge_tts.Communicate(text=texto, voice=voz, rate=rate)
                    await comm.save(str(raw_mp3))
                    if raw_mp3.exists() and raw_mp3.stat().st_size > 256:
                        break
                except Exception:
                    if intento == 2:
                        return None
                    await asyncio.sleep(0.8 + intento)
        subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(raw_mp3),
                "-ac",
                "1",
                "-ar",
                str(SAMPLE_RATE),
                "-sample_fmt",
                "s16",
                str(wav_tmp),
            ],
            check=True,
        )
        return wav_tmp

    wavs_fondo = await asyncio.gather(
        *[_sintetizar_fondo(i, v, r, t) for i, (v, r, t) in enumerate(BABBLE_VOCES_FONDO)]
    )
    wavs_validos = [w for w in wavs_fondo if w is not None and w.exists()]

    # Respaldo con frases locales solo si falló la síntesis de fondo
    if len(wavs_validos) < 4 and len(frases_ok) >= 4:
        wavs_validos = []
        for idx, frase in enumerate(frases_ok[:6]):
            mp3_src = BASE_DIR / frase["archivo"]
            if not mp3_src.exists():
                continue
            wav_tmp = tmp_dir / f"babble_src_{idx}.wav"
            subprocess.run(
                [
                    ffmpeg_bin, "-y", "-loglevel", "error", "-i", str(mp3_src),
                    "-ac", "1", "-ar", str(SAMPLE_RATE), "-sample_fmt", "s16", str(wav_tmp),
                ],
                check=True,
            )
            wavs_validos.append(wav_tmp)

    if len(wavs_validos) < 4:
        return None

    offsets_sec = [0.0, 1.4, 2.9, 4.3, 5.8, 7.2, 8.7, 10.2]
    for idx, wav_tmp in enumerate(wavs_validos):
        samples = leer_wav_float(wav_tmp)
        if samples.size == 0:
            continue
        # Normalizar cada hablante de fondo antes de mezclar para que ninguno destaque
        rms_loc = float(np.sqrt(np.mean(samples ** 2))) or 1e-4
        samples = samples * (0.08 / rms_loc)
        offset = int(offsets_sec[idx % len(offsets_sec)] * SAMPLE_RATE)
        indices = (np.arange(samples.size) + offset) % total_samples
        np.add.at(mezcla, indices, samples)

    # Aplicar filtro suave de ambiente/distancia de cafetería y normalizar exactamente a -20.0 dBFS
    babble_pre_wav = tmp_dir / "babble_pre.wav"
    babble_room_wav = tmp_dir / "babble_room.wav"
    escribir_wav_float(babble_pre_wav, np.clip(mezcla, -0.95, 0.95))

    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(babble_pre_wav),
            "-af",
            "highpass=f=140,lowpass=f=3600,aecho=0.85:0.7:16|34:0.16|0.10",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-sample_fmt",
            "s16",
            str(babble_room_wav),
        ],
        check=True,
    )

    room_samples = leer_wav_float(babble_room_wav)
    rms = float(np.sqrt(np.mean(room_samples ** 2)))
    if rms < 1e-6:
        return None
    rms_objetivo = 10.0 ** (TARGET_RMS_DBFS / 20.0)
    room_samples = np.clip(room_samples * (rms_objetivo / rms), -0.95, 0.95)

    babble_wav = tmp_dir / "babble_real.wav"
    escribir_wav_float(babble_wav, room_samples)
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(babble_wav),
            "-codec:a",
            "libmp3lame",
            "-b:a",
            "128k",
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "1",
            str(babble_path),
        ],
        check=True,
    )
    metricas = medir_metricas_mp3(ffmpeg_bin, babble_path, tmp_dir)
    print(
        f"  [BABB] {BABBLE_FILENAME:<14} | "
        f"RMS: {metricas['rms_dbfs']:>6.2f} dBFS | {metricas['duracion_ms']} ms"
    )
    return f"audios/{BABBLE_FILENAME}"


def limpiar_audios_huerfanos(ids_validos: set[str]) -> int:
    """Elimina archivos .mp3 en audios/ cuyo ID ya no exista en dataset.json."""
    eliminados = 0
    if not AUDIOS_DIR.exists():
        return 0
    for mp3 in AUDIOS_DIR.glob("*.mp3"):
        if mp3.name == BABBLE_FILENAME:
            continue
        if mp3.stem not in ids_validos:
            mp3.unlink()
            eliminados += 1
            print(f"  [DEL] Huérfano eliminado: {mp3.name}")
    return eliminados


async def generar_todo(
    forzar: bool = False,
    solo_ids: set[str] | None = None,
    limpiar: bool = False,
    validate_only: bool = False,
) -> None:
    if not DATASET_PATH.exists():
        raise FileNotFoundError(f"No existe el dataset en {DATASET_PATH}")

    with open(DATASET_PATH, "r", encoding="utf-8") as f:
        dataset = json.load(f)

    validar_dataset(dataset)
    voces_map = {v["id"]: v for v in dataset.get("voces_disponibles", [])}
    pares = dataset.get("pares_minimos", [])
    frases = dataset.get("frases_cotidianas", [])
    ids_validos = {x["id"] for x in (*pares, *frases)}

    if validate_only:
        faltantes = [
            x["id"] for x in (*pares, *frases) if not (AUDIOS_DIR / f"{x['id']}.mp3").exists()
        ]
        print(f"Dataset válido: {len(pares)} pares mínimos, {len(frases)} frases.")
        if faltantes:
            print(f"Audios faltantes ({len(faltantes)}): {', '.join(faltantes)}")
        else:
            print("Todos los archivos MP3 existen en audios/.")
        return

    ffmpeg_bin = verificar_ffmpeg()
    AUDIOS_DIR.mkdir(parents=True, exist_ok=True)
    escribir_icono_png(ICONS_DIR / "icon-192.png", 192)
    escribir_icono_png(ICONS_DIR / "icon-512.png", 512)

    if limpiar:
        limpiar_audios_huerfanos(ids_validos)

    print("=========================================================================")
    print("  OídoClaro v2 — Generación de Voces Neuronales y Normalización -20 dBFS")
    print("=========================================================================")
    print(f"Pares mínimos: {len(pares)} | Frases cotidianas: {len(frases)}")
    print(f"Objetivo RMS habla activa: {TARGET_RMS_DBFS:.1f} dBFS | Muestreo: {SAMPLE_RATE} Hz\n")

    sem = asyncio.Semaphore(MAX_CONCURRENCY)

    with tempfile.TemporaryDirectory(prefix="oidoclaro_") as tmp:
        tmp_dir = Path(tmp)
        tareas_pares = [
            procesar_item(
                sem,
                ffmpeg_bin,
                item,
                "par_minimo",
                voces_map,
                tmp_dir,
                forzar=forzar or bool(solo_ids and item["id"] in solo_ids),
            )
            for item in pares
        ]
        tareas_frases = [
            procesar_item(
                sem,
                ffmpeg_bin,
                item,
                "frase_cotidiana",
                voces_map,
                tmp_dir,
                forzar=forzar or bool(solo_ids and item["id"] in solo_ids),
            )
            for item in frases
        ]

        pares_ok = await asyncio.gather(*tareas_pares)
        frases_ok = await asyncio.gather(*tareas_frases)
        babble_archivo = await generar_babble_real(
            sem, ffmpeg_bin, frases_ok, tmp_dir, forzar=forzar
        )

    # Construir manifest.json compatible simultáneamente con PWA y con la Web App
    rms_medios = [x["rms_dbfs"] for x in (*pares_ok, *frases_ok)]
    rms_promedio = round(sum(rms_medios) / max(1, len(rms_medios)), 2)

    manifest = {
        "name": "OídoClaro v2 — Entrenamiento Auditivo",
        "short_name": "OídoClaro v2",
        "description": "Entrenamiento auditivo de habla en ruido para adultos mayores y usuarios de audífonos retroauriculares (BTE).",
        "start_url": "./index.html",
        "scope": "./",
        "display": "standalone",
        "orientation": "portrait-primary",
        "background_color": "#f4f7f9",
        "theme_color": "#0b4f6c",
        "lang": "es-ES",
        "icons": [
            {
                "src": "icons/icon-192.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any maskable",
            },
            {
                "src": "icons/icon-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any maskable",
            },
            {
                "src": crear_icono_pwa_data_uri(),
                "sizes": "any",
                "type": "image/svg+xml",
                "purpose": "any",
            },
        ],
        "banco": {
            "version": dataset.get("version", "2.0"),
            "nombre": dataset.get("nombre", "OídoClaro v2"),
            "idioma": dataset.get("idioma", "es-ES"),
            "rms_referencia_dbfs": TARGET_RMS_DBFS,
            "rms_promedio_medido_dbfs": rms_promedio,
            "sample_rate": SAMPLE_RATE,
            "generado_en": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "total_audios": len(pares_ok) + len(frases_ok),
            "babble_archivo": babble_archivo,
            "voces_disponibles": dataset.get("voces_disponibles", []),
            "pares_minimos": pares_ok,
            "frases_cotidianas": frases_ok,
        },
    }

    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    print("\n-------------------------------------------------------------------------")
    print(f"Generación completada con éxito: {len(pares_ok) + len(frases_ok)} archivos MP3.")
    print(f"RMS promedio verificado en MP3: {rms_promedio:.2f} dBFS (objetivo: {TARGET_RMS_DBFS:.1f} dBFS)")
    print(f"Manifiesto guardado en: {MANIFEST_PATH}")
    print("-------------------------------------------------------------------------")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="OídoClaro v2 — Generador y validador del banco de audios."
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-sintetiza todos los audios aunque ya existan en audios/.",
    )
    parser.add_argument(
        "--only",
        nargs="+",
        metavar="ID",
        help="Fuerza la regeneración solo de los IDs indicados (ej: --only pm_25 fr_17).",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Elimina archivos .mp3 huérfanos en audios/ que no estén en dataset.json.",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Valida dataset.json y comprueba si faltan MP3 sin ejecutar TTS.",
    )
    args = parser.parse_args()
    solo_ids = set(args.only) if args.only else None
    asyncio.run(
        generar_todo(
            forzar=args.force,
            solo_ids=solo_ids,
            limpiar=args.clean,
            validate_only=args.validate_only,
        )
    )


if __name__ == "__main__":
    main()

