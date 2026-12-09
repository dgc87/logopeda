# OídoClaro v2 — Entrenamiento Auditivo de Habla en Ruido

Aplicación web progresiva (PWA) orientada al entrenamiento auditivo en español para adultos mayores (+60) y usuarios de audífonos retroauriculares (BTE) Bluetooth.

## Características principales

- **Motor Web Audio API nativo**:
  - Calibración de habla activa a `-20.0 dBFS` y limitador maestro de seguridad (`-2 dBFS`, ratio `12:1`).
  - Canal *keep-alive* Bluetooth inaudible (`-86 dBFS`) y pre-roll de ruido (`0.65 s`) para evitar recortes en el inicio de las palabras con audífonos A2DP/ASHA.
  - Perfil **BTE Neutro** (sin ecualización artificial) y perfil **Refuerzo +Agudos** (realce suave en `2.1–4 kHz` para escucha sin audífonos).
  - Control de volumen independiente para **Voz** (`40%–180%`) y **Murmullo / Ruido** (`0%–200%`) ajustable en vivo, más prueba estéreo **Oído Izq. / Der.**.
- **Ruido clínico y habla real**:
  - Murmullo multihablante real (`audios/babble_real.mp3`, con respaldo matemático si no está disponible), ruido LTASS, ruido rosa y ambiente urbano.
  - Algoritmo adaptativo **2-down / 1-up** en pasos de `3 dB` (rango `+12 dB` a `-6 dB` SNR) o niveles fijos.
- **Banco clínico en español**:
  - **40 pares mínimos** (oclusivas iniciales/sonoras-sordas, fricativas `/s/` vs `/f/` y `/θ/` vs `/s/`, africada `/ch/`, contrastes intervocálicos, líquidas/vibrantes, nasales, grupos consonánticos y acentuación/prosodia).
  - **24 frases cotidianas** en 3 voces neuronales (`Álvaro`, `Elvira`, `Ximena`).
- **Seguimiento clínico, perfiles locales y uso offline**:
  - **Perfiles locales en el dispositivo** (crear, renombrar, cambiar y eliminar perfiles sin servidor) con ranking de constancia entre perfiles y copia de seguridad/restauración en **JSON**.
  - Modos adicionales: **Reto Rápido del Día** (5 ejercicios diarios), **Duelo ¿Iguales o distintas?**, **Reforzar mi punto débil** y **Segunda oportunidad con pista**.
  - Escenarios desbloqueables por SNR, récords personales (auto-ranking), meta semanal de constancia, 8 medallas, gráfica SVG de evolución, barra de progreso por ejercicio y álbum de categorías dominadas.
  - Filtros por categoría y voz, historial por perfil en `localStorage` (hasta 50 sesiones con desglose por ítem), exportación a **CSV** e **informe imprimible / PDF**.
  - Soporte PWA instalable mediante [manifest.json](manifest.json) y [sw.js](sw.js).

## Ejecución rápida de la aplicación web

La aplicación necesita servirse por HTTP local (no mediante `file://`) para cargar `manifest.json`, los archivos MP3 y registrar el Service Worker:

```bash
python -m http.server 8000
```

Después abre `http://localhost:8000` en Chrome, Edge o Safari.

## Regenerar o ampliar el banco de audios

Requisitos:
- Python 3.10+
- `ffmpeg` accesible en el `PATH` del sistema
- Dependencias Python:

```bash
pip install -r requirements.txt
```

Comandos disponibles en `generar_banco.py`:

```bash
# Validar dataset.json y verificar qué MP3 faltan
python generar_banco.py --validate-only

# Generar solo los audios que falten y actualizar manifest.json e iconos PWA
python generar_banco.py

# Regenerar únicamente IDs concretos
python generar_banco.py --only pm_25 fr_17

# Re-sintetizar todo desde cero y limpiar MP3 huérfanos
python generar_banco.py --force --clean
```

## Pruebas automatizadas

```bash
python -m unittest discover -s tests -v
```
