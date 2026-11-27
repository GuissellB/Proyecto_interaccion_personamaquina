# Datos de AgroSense

Fuente: Google Sheets **ESP32Lab**, pestaña **mediciones**. Cada fila contiene una
medición de la ESP32 para el cultivo indicado. La limpieza consulta las seis columnas
completas (`A:F`) y trabaja en memoria, sin cambiar la hoja ni guardar copias.

| Columnas de la hoja | Dato preparado | Significado |
| --- | --- | --- |
| Fecha + Hora (Costa Rica) | `fecha_hora` | Une `AAAA-MM-DD` y `HH:MM:SS` con zona `America/Costa_Rica`. |
| Cultivo | `cultivo` | Nombre con espacios normalizados, por ejemplo `Tomate`. |
| Temperatura (°C) | `temperatura_c` | Número en grados Celsius; `24,6` se convierte en `24.6`. |
| Humedad ambiental (% HR) | `humedad_ambiental_pct` | Número entre 0 y 100, en porcentaje de humedad relativa. |
| Humedad del suelo (ADC) | `humedad_suelo_adc` | Lectura eléctrica entera, no porcentaje de humedad. |

## Reglas de limpieza e interpretación

- Se aceptan decimales con coma o punto. Fechas, números ausentes y valores inválidos
  se marcan como faltantes; no se rellenan con cero ni se interpolan.
- Se excluyen filas completamente vacías y duplicados de las seis celdas, ignorando
  espacios exteriores. Las lecturas iguales de instantes distintos se conservan.
- Se ordena por fecha y se conserva `fila_hoja` para localizar cada registro. Las
  celdas originales, incluso filas excluidas, permanecen disponibles en memoria.
- Si varias filas comparten fecha, hora y cultivo, se conservan y se marcan para
  revisión; no se elige una arbitrariamente.
- `problemas` identifica errores; `advertencias` señala lecturas que requieren
  atención. `apta_ambiente` indica si fecha, cultivo, temperatura y humedad del aire
  son utilizables para análisis; no significa que las condiciones sean favorables
  para el cultivo. Un problema del suelo no invalida esas mediciones ambientales.
- La hoja conserva la lectura digital enviada por la ESP32. Arduino-ESP32 usa
  normalmente 12 bits (0–4095), aunque el firmware puede cambiar la resolución.
  La validación acepta ese rango por defecto y puede cambiarse con `--adc-max`.
  Un valor en el máximo se conserva y se marca como señal en el límite.

## Mi cultivo: ubicación, sensor y pronóstico

La ubicación, su nombre opcional y sus coordenadas se muestran con un mapa pequeño.
Modificar ubicación abre la edición en el mismo lugar. Se puede tocar el mapa o
escribir coordenadas; solo Guardar ubicación persiste el punto. Descartar cambios
recupera el punto guardado. La vista inicial de Costa Rica no es una ubicación elegida.

Los perfiles viven en `config/cultivos.local.json`, excluido de Git. Cada cultivo
tiene identificador, nombre, fecha de actualización y GeoJSON `Point` en orden
longitud, latitud. El guardado atómico conserva los perfiles de otros cultivos.
La asociación con las mediciones se hace por el nombre del cultivo.

La última lectura aparece junto al pronóstico. Su fecha no se confunde con la
hora de consulta a Sheets. Hasta cinco minutos se considera reciente; más de un
minuto en el futuro se marca para revisión. Las alertas del suelo usan la última
lectura aunque sea antigua, muestran su fecha y aclaran que no confirma el estado actual.

`weather.py` consulta tres días de Open-Meteo para el punto guardado, en hora de
Costa Rica y con temperaturas en Celsius y lluvia en milímetros. Se presentan
mínima, máxima, lluvia estimada y máxima probabilidad horaria de lluvia. Cada día
se muestra completo; Hoy incluye horas transcurridas. La frase sobre lluvia próxima
y las recomendaciones usan las próximas 24 horas desde la siguiente hora del reloj.
El pronóstico se conserva en memoria 30 minutos; Actualizar lo vuelve a consultar.
Los valores ausentes no se convierten en ceros y las previsiones no son lluvia medida.

## Lectura del sensor de suelo

La columna de la hoja contiene una lectura digital de la ESP32. Un convertidor
analógico-digital (ADC) transforma el voltaje que llega desde el sensor en un
número; esa cuenta es una medición de la señal, no un supuesto ni un porcentaje
de agua. La documentación de Arduino-ESP32 describe `analogRead` como lectura
digital sin calibrar y señala 12 bits (0–4095) como resolución habitual.

Para esta entrega, la aplicación usa la respuesta orientativa de un sensor capacitivo:
cuenta más alta apunta a menor humedad y cuenta más baja a mayor humedad. Divide la
escala digital de 12 bits en tres franjas (1–1365 húmeda, 1366–2729 intermedia y
2730–4094 seca); el máximo 4095 se conserva como lectura saturada y no se clasifica.
Esos cortes permiten mostrar una estimación en pantalla, pero no son valores de
calibración ni porcentaje de agua.

Como referencia de fabricante, DFRobot explica que el SEN0193 debe calibrarse con
los valores observados en el montaje real; la profundidad de inserción y el contacto
con la tierra alteran la salida. Los ejemplos de su página están probados en Arduino
Uno y no se copian como umbrales de ESP32. La hoja no confirma que el equipo de AgroSense
sea exactamente ese modelo; por eso esta interpretación queda como orientativa:
[documentación y ejemplo SEN0193 — DFRobot](https://wiki.dfrobot.com/sen0193/docs/18036),
[ADC — Espressif](https://docs.espressif.com/projects/arduino-esp32/en/latest/api/adc.html).

## Decisiones explicadas

`recommendations.py` responde tres preguntas con título, motivo, acción y fuente:

- Riego: clasifica la última lectura válida con el modelo orientativo y presenta la
  fecha de la medición. Aunque sea antigua, la alerta conserva su contexto y aclara
  que no describe necesariamente el estado actual. No calcula cantidades de agua.
- Calor: se toma la mayor temperatura entre sensor reciente válido y horas futuras
  de un pronóstico de hasta dos horas. Para tomate se usa 35 °C como aviso orientativo,
  considerando que variedad y duración influyen. Se propone sombra temporal y posponer
  poda durante episodios de calor. El criterio no se aplica a otros cultivos.
- Suelo: interpreta una señal creciente como tendencia a menos humedad y una decreciente
  como tendencia a más humedad dentro del modelo capacitivo. El texto indica el tramo
  analizado y no presenta el resultado como diagnóstico de sequía.

El pronóstico se descarta para decisiones si su consulta tiene más de dos horas
o más de cinco minutos en el futuro. La ausencia de lluvia requiere 24 horas
completas, probabilidad máxima de hasta 20 % y acumulado menor de 0,1 mm. Lluvia
probable exige una hora con probabilidad de al menos 60 %, lluvia de al menos
0,1 mm y un acumulado disponible de al menos 1 mm.

Los avisos de calor son orientativos; no calculan litros, no controlan riego y no
diagnostican enfermedades o sequía. Las fuentes se incluyen
en Calidad de datos:
[FAO, tomate](https://www.fao.org/4/i1746s/i1746s.pdf),
[Universidad de Minnesota, sombra durante calor](https://extension.umn.edu/about/our-stories/news/yard-and-garden-news/keep-gardens-thriving-through-the-heat),
[Universidad de Minnesota, poda y riego](https://extension.umn.edu/garden-and-home/yard-and-garden/gardening-in-minnesota/gardening-in-hot-weather).

## Comparación visual con la referencia de tomate

Mi cultivo incluye un gráfico con tres escalas separadas, antes de las recomendaciones.
La temperatura usa una guía general de crecimiento de 21–27 °C y la humedad del aire
65–75 %, tomadas del texto de la página 56 del manual FAO de producción de tomate
bajo condiciones protegidas. Son referencias generales; las necesidades cambian
con la etapa, la variedad y entre el día y la noche. No constituyen una meta idéntica
para cada hora ni una evaluación de daño.

[Fuente FAO, página 56](https://www.fao.org/4/a1374s/a1374s02.pdf#page=56).

La franja verde representa la guía. Un punto muestra la última lectura utilizable;
si es antigua aparece abierto y gris, con su fecha indicada, y no se usa para tomar
decisiones actuales. La barra naranja une el mínimo y máximo de las próximas
24 horas disponibles, no representa incertidumbre ni conecta el sensor antiguo
con un momento del pronóstico. No se utilizan máximos diarios que incluyan horas
transcurridas. Se omiten pronósticos de más de dos horas o fechados más de cinco
minutos en el futuro; los valores ausentes no se rellenan.

El texto explica la distancia al borde del rango: cero si está dentro, diferencia
con el límite inferior si está por debajo y con el superior si está por encima.
Para humedad del aire esa distancia se expresa en puntos porcentuales, no como
porcentaje de cambio. Las horas fuera de la guía se cuentan solo entre las horas
con valores válidos y se muestra cuántas estaban disponibles.

La línea de aviso de 35 °C se dibuja aparte de la guía 21–27 °C. El gráfico y las
recomendaciones comparten `TOMATO_REFERENCE` en `analytics.py`; estar fuera de la
franja guía no implica haber cruzado el criterio de calor. La humedad del aire es
una comparación descriptiva y no activa por sí sola una sugerencia de riego.

La comparación contiene solo temperatura y humedad del aire, que tienen unidades
y rangos guía publicados. No incluye el suelo porque la hoja no contiene referencias
de calibración para convertir la señal ESP32 a humedad. Una última fecha futura
inválida se excluye del gráfico. La referencia de tomate no se aplica a otros cultivos.

## Historial como relato

El periodo de 24 horas o siete días se cuenta desde la última medición registrada,
no desde hoy. La pantalla indica el periodo observado y resume el último tramo
continuo antes de los gráficos. Para ambiente y suelo se requieren al menos seis
lecturas válidas durante veinte minutos y se comparan promedios del primer y último
tercio, con un mínimo de tres lecturas por grupo. No se comparan sesiones separadas
por interrupciones ni se sustituye una última lectura inválida por otra anterior.

El resumen del suelo compara los promedios del primer y último tercio del tramo.
Una señal creciente apunta a secado y una decreciente a humedecimiento según el
modelo orientativo. Las señales saturadas y los instantes ambiguos se excluyen.

Un selector permite explorar temperatura, humedad del aire o señal del suelo.
La evolución temporal conserva la hora de Costa Rica y separa interrupciones mayores
que tres veces el intervalo habitual, con un mínimo de cinco minutos. No se unen
valores inválidos o ambiguos. La distribución agrupa las lecturas en hasta ocho
intervalos y explica qué valores aparecen más. La relación entre temperatura y
humedad usa al menos seis lecturas ambientales válidas con variación; describe
su asociación lineal sin atribuir causas ni predecir el estado de la planta.

## Calidad y registros

El resumen de calidad corresponde a todo el historial del cultivo. Explica cuántas
lecturas ambientales se pueden utilizar, cuáles tienen errores y cuántas señales de
suelo llegan al límite digital. Los registros del periodo se abren por separado,
con su fila de origen y sus incidencias. Al elegir todo el historial también aparecen
filas sin fecha válida. Los datos originales permanecen intactos en Google Sheets.
