# AgroSense

AgroSense es un prototipo académico desarrollado para el curso **Interacción Persona-Máquina**. El proyecto explora cómo presentar mediciones de un cultivo de forma clara y útil para personas con distintos niveles de experiencia agrícola.

La aplicación combina mediciones de una ESP32 guardadas en Google Sheets con un pronóstico meteorológico. Su objetivo es resumir qué se midió, mostrar tendencias y explicar avisos orientativos. No controla el riego ni reemplaza la revisión de una persona productora.

## Qué hace la aplicación

- **Mi cultivo:** muestra la última lectura disponible, su antigüedad, la ubicación seleccionada en un mapa y el pronóstico de Open-Meteo.
- **Análisis y recomendaciones:** presenta resultados para riego, sequedad y calor. Cada tarjeta explica qué se detectó y qué acción orientativa sugiere.
- **Historial:** permite filtrar el período, explorar mediciones, ver tendencias, distribuciones y promedios por momento del día.
- **Calidad de datos:** resume problemas y permite consultar los registros del período y la interpretación del sensor.
- Actualiza las mediciones automáticamente cada minuto. El pronóstico se conserva en memoria durante 30 minutos.
- Si falla una actualización, conserva y señala la última consulta correcta. La aplicación **solo lee** Google Sheets; no modifica la hoja.

## Requisitos

- Windows y PowerShell.
- Python 3.11 o posterior.
- Acceso a la hoja privada de Google Sheets y a una cuenta de servicio autorizada para leerla.
- La Google Sheets API habilitada en el proyecto de Google Cloud de esa cuenta.

La hoja debe compartirse con el correo de la cuenta de servicio con permiso de **Lector**. La clave JSON es privada: no la agregues al repositorio, no la publiques ni la pegues en el README. Cada integrante debe configurar localmente una ruta autorizada a su credencial.

## Preparar y ejecutar en Windows

Abre PowerShell y entra a la carpeta del repositorio:

```powershell
cd D:\Repositorios\Proyecto_interaccion_personamaquina
```

Crea el entorno de Python e instala las dependencias:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### Configurar Google Sheets y la cuenta de servicio

La configuración local está excluida de Git para no mezclar datos privados con el código. Si aún no existe, crea una copia de la plantilla:

```powershell
if (-not (Test-Path config\sheets.local.toml)) {
    Copy-Item config\sheets.example.toml config\sheets.local.toml
}
```

Edita `config/sheets.local.toml` y completa la sección `[sheets]` con el ID de la hoja, la pestaña y un rango acotado que cubra las filas de datos. El formato del rango es, por ejemplo, `A1:F1000`; las seis columnas A–F deben incluir todos los registros que se quieran leer.

La aplicación busca la ruta del JSON en `GOOGLE_APPLICATION_CREDENTIALS`. En PowerShell puedes definirla para esta sesión antes de ejecutar:

```powershell
$env:GOOGLE_APPLICATION_CREDENTIALS = "C:\ruta\local\a\la\cuenta-de-servicio.json"
```

También puedes guardarla en el archivo local `config/sheets.local.toml` bajo `[local]`:

```toml
[local]
credentials_file = "C:/ruta/local/a/la/cuenta-de-servicio.json"
```

Si se especifican ambas opciones, la variable `GOOGLE_APPLICATION_CREDENTIALS` tiene prioridad. El JSON debe permanecer fuera del repositorio. La configuración local `sheets.local.toml` también está excluida de Git.

### Iniciar AgroSense

Desde la carpeta del proyecto, ejecuta:

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Abre la dirección local que muestra Streamlit, normalmente `http://127.0.0.1:8501`. Para detener la aplicación, vuelve a la ventana de PowerShell y presiona **Ctrl+C**. Si cambias código mientras está ejecutándose, detén y vuelve a iniciar Streamlit para cargar los cambios.

Al guardar una ubicación, AgroSense la conserva en `config/cultivos.local.json`, también excluido de Git. Esa ubicación sirve para el pronóstico; no cambia ni reubica las mediciones históricas de la ESP32.

## Cómo se generan «¿Qué está pasando?» y las recomendaciones

Los textos se construyen con reglas explícitas; no son diagnósticos generados por inteligencia artificial. Las mediciones provienen de la hoja y el pronóstico proviene de Open-Meteo. La tarjeta **«¿Qué está pasando con tu cultivo?»** resume la última lectura del cultivo seleccionado, sus problemas de calidad y su antigüedad. Si más de una fila comparte la fecha y hora más reciente, no se elige una arbitrariamente. Una lectura de más de cinco minutos se marca como antigua: sus valores describen ese momento, no necesariamente la condición actual.

En la aplicación, el botón **«ⓘ Criterios»** explica estos avisos en palabras sencillas. Cada tarjeta también permite desplegar el motivo de su estado. Los estados visibles son:

| Estado en pantalla | Qué significa |
| --- | --- |
| **Conviene revisar** | Una regla encontró una señal que merece atención. No confirma por sí sola que exista un problema en el cultivo. |
| **Sin aviso** | Esa regla no se activó con los datos disponibles. No garantiza que no exista otro riesgo. |
| **No se pudo evaluar** | Faltan datos claros o todavía no hay un valor configurado para ese cultivo. |

En palabras simples, **«¿Qué está pasando?»** cuenta qué registró la última medición y si los datos tienen alguna limitación. **Riego** interpreta la última lectura del suelo; **Sequedad** compara cómo cambió esa lectura; y **Calor** revisa las temperaturas medidas o previstas. «Poca humedad» y «suelo húmedo» son estimaciones provisionales del sensor, no porcentajes de agua.

### Riego

Se interpreta la señal digital más reciente del suelo. Para esta entrega, el código divide la escala 12-bit en tres franjas:

| Lectura ADC | Interpretación provisional | Estado mostrado |
| --- | --- | --- |
| 1–1365 | Señal compatible con suelo más húmedo | Sin aviso |
| 1366–2729 | Franja intermedia | Sin aviso |
| 2730–4094 | Señal compatible con suelo más seco | Conviene revisar |
| 0, 4095, faltante, ambiguo o inválido | No se clasifica | No se pudo evaluar |

Si la lectura es antigua, la app conserva su interpretación y muestra su fecha; no la presenta como condición actual. No utiliza el pronóstico de lluvia para esta tarjeta y no calcula una cantidad de agua.

La escala 0–4095 corresponde a una lectura ADC de 12 bits, habitual en Arduino-ESP32. La dirección de la señal —más cuentas apuntan a menos humedad— se basa en la documentación de DFRobot para un sensor capacitivo, pero la hoja no confirma el modelo exacto instalado. Los cortes en tres franjas **son divisiones provisionales de la escala, no límites publicados por el fabricante ni mediciones de calibración del suelo del proyecto**. DFRobot recomienda calibrar el sensor en el montaje real; por eso la etiqueta no es un porcentaje de agua ni una medida exacta.

Fuentes: [ADC de Arduino-ESP32 — Espressif](https://docs.espressif.com/projects/arduino-esp32/en/latest/api/adc.html), [calibración de sensor capacitivo SEN0193 — DFRobot](https://wiki.dfrobot.com/sen0193/docs/18037).

### Sequedad

La tarjeta analiza la dirección de la señal del suelo durante el tramo continuo más reciente. Separa las sesiones cuando detecta una interrupción larga. Para comparar, necesita al menos **seis lecturas válidas durante veinte minutos** y contrasta los promedios del primer y último tercio del tramo:

- Si las cuentas suben, el sensor sugiere que el suelo se seca: **Conviene revisar**.
- Si bajan, el sensor sugiere más humedad; si quedan parecidas, la lectura se mantuvo estable: **Sin aviso**.
- Si faltan lecturas, el tramo es demasiado corto o la lectura no es clara: **No se pudo evaluar**.

La tendencia no diagnostica sequía. Usa la misma interpretación provisional del sensor que la tarjeta de riego y muestra el tramo temporal analizado.

### Calor

Se consideran la lectura del sensor solo si es reciente y válida, y las horas futuras disponibles de un pronóstico vigente. La app toma la temperatura más alta entre esas fuentes. Para **tomate**, 35 °C o más activa **Conviene revisar**; si los datos son utilizables y el máximo queda por debajo, muestra **Sin aviso**. Si faltan ambas fuentes o se selecciona un cultivo que no tiene umbral configurado, muestra **No se pudo evaluar**. Un pronóstico de más de dos horas de antigüedad no se usa para esta regla.

El valor de 35 °C es un criterio orientativo simplificado para esta entrega, no un límite universal: la FAO muestra rangos máximos que varían según etapa del tomate y advierte que son indicativos. La guía de temperatura y humedad del tomate del gráfico (21–27 °C y 65–75 %) es solo comparación visual; estar fuera de ella no activa por sí mismo esta tarjeta. La recomendación de sombra temporal y posponer poda se inspira en guías universitarias de extensión.

Fuentes: [Manual FAO de buenas prácticas para tomate protegido](https://www.fao.org/4/a1374s/a1374s02.pdf), [Minnesota Extension: calor en el jardín](https://extension.umn.edu/about/our-stories/news/yard-and-garden-news/keep-gardens-thriving-through-the-heat), [Minnesota Extension: jardinería con calor](https://extension.umn.edu/garden-and-home/yard-and-garden/gardening-in-minnesota/gardening-in-hot-weather).

## Organización del repositorio

| Ruta | Contenido |
| --- | --- |
| `app.py` | Interfaz Streamlit, páginas y presentación de resultados. |
| `src/sheets_client.py` | Acceso de solo lectura a Google Sheets. |
| `src/data_cleaning.py` | Limpieza y validaciones básicas con pandas. |
| `src/analytics.py` | Antigüedad, períodos, tendencias y gráficos. |
| `src/weather.py` | Consulta y preparación del pronóstico de Open-Meteo. |
| `src/recommendations.py` | Interpretaciones y reglas de riego, sequedad y calor. |
| `src/profiles.py` | Lectura y guardado de ubicación por cultivo. |
| `config/` | Plantilla compartible y configuración local excluida de Git. |
| `docs/DATOS.md` | Definición de columnas, limpieza, fuentes y límites de interpretación. |
| `tests/` | Comprobaciones automáticas con datos de ejemplo. |

## Si no aparecen mediciones

1. Confirma que `config/sheets.local.toml` tiene el ID, la pestaña y el rango correctos.
2. Confirma que la ruta configurada lleva a un archivo JSON existente en este equipo.
3. Comprueba que Sheets API está habilitada y que la hoja está compartida con el correo de la cuenta de servicio con permiso de Lector.
4. Comprueba la conexión a Internet y vuelve a actualizar.

AgroSense nunca necesita que la hoja se haga pública y no escribe en ella. La clave JSON, los archivos `*.local.*` y los perfiles locales no deben subirse al repositorio.
