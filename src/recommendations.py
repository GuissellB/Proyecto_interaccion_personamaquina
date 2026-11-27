"""Avisos orientativos con evidencia; no prescribe cantidades de riego."""

from dataclasses import dataclass

import pandas as pd

from .analytics import (
    freshness, latest_reading, summarize_soil, TOMATO_REFERENCE,
    SOIL_ADC_MAX, SOIL_WET_MAX, SOIL_DRY_MIN,
)
from .weather import Forecast, upcoming_hours


@dataclass(frozen=True)
class Advice:
    code: str
    title: str
    explanation: str
    action: str
    source: str
    evidence: str


@dataclass(frozen=True)
class SoilEstimate:
    state: str
    label: str


def interpret_soil(value) -> SoilEstimate:
    """Clasifica de forma orientativa una señal capacitiva alta (seca) o baja (húmeda)."""
    if pd.isna(value) or not 0 < float(value) < SOIL_ADC_MAX or float(value) % 1:
        return SoilEstimate("unknown", "Sin lectura digital utilizable")
    if float(value) >= SOIL_DRY_MIN:
        return SoilEstimate("dry", "Poca humedad")
    if float(value) <= SOIL_WET_MAX:
        return SoilEstimate("wet", "Suelo húmedo")
    return SoilEstimate("middle", "Humedad intermedia")


@dataclass(frozen=True)
class Decision:
    question: str
    title: str
    reason: str
    action: str
    tone: str
    source: str


def build_decisions(data: pd.DataFrame, forecast: Forecast | None, now: pd.Timestamp, crop: str) -> list[Decision]:
    """Resume la lectura más reciente y su fecha con el modelo capacitivo orientativo."""
    timestamp, row = latest_reading(data)
    recent = freshness(timestamp, now)[0] == "Lectura reciente"
    current_forecast = forecast is not None and -pd.Timedelta(minutes=5) <= now - forecast.fetched_at <= pd.Timedelta(hours=2)
    soil = interpret_soil(row["humedad_suelo_adc"] if row is not None else pd.NA)
    if soil.state == "unknown":
        irrigation = Decision("¿Hace falta regar?", "Faltan datos claros del suelo",
                              "No hay una lectura clara del suelo que podamos usar.",
                              "No se emite una sugerencia de riego para esta medición.", "neutral", "Calidad de la lectura")
    else:
        date_text = timestamp.strftime("%d/%m/%Y %H:%M") if timestamp is not None else "fecha no disponible"
        age_text = "" if recent else f" La lectura es del {date_text}; es una referencia de ese momento, no confirma la condición actual."
        if soil.state == "dry":
            irrigation = Decision("¿Hace falta regar?", "La lectura sugiere poca humedad",
                                  f"La lectura quedó en la franja que este modelo asocia con suelo más seco.{age_text}",
                                  "Para esa condición, se sugiere regar al pie del cultivo. Esta lectura no define una cantidad de agua.", "attention", "Sensor capacitivo · interpretación orientativa")
        elif soil.state == "wet":
            irrigation = Decision("¿Hace falta regar?", "La lectura sugiere suelo húmedo",
                                  f"La lectura quedó en la franja que este modelo asocia con suelo más húmedo.{age_text}",
                                  "Puedes posponer el riego mientras las nuevas lecturas mantengan esta señal.", "calm", "Sensor capacitivo · interpretación orientativa")
        else:
            irrigation = Decision("¿Hace falta regar?", "Lectura entre las dos franjas",
                                  f"La lectura quedó entre las franjas que el modelo asocia con suelo más seco o más húmedo.{age_text}",
                                  "Con esta lectura no se puede decidir si conviene regar o esperar.", "calm", "Sensor capacitivo · interpretación orientativa")

    heat_values = []
    if recent and row is not None and bool(row["apta_ambiente"]):
        heat_values.append((float(row["temperatura_c"]), "medidos por el sensor"))
    if current_forecast:
        future = upcoming_hours(forecast, now).dropna(subset=["temperatura_c"])
        if not future.empty:
            peak = future.loc[future["temperatura_c"].idxmax()]
            heat_values.append((float(peak["temperatura_c"]), f"previstos el {peak['fecha_hora'].strftime('%d/%m a las %H:%M')}"))
    if not heat_values:
        heat = Decision("¿Puede afectarle el calor?", "Faltan datos recientes de temperatura",
                        "No hay una lectura reciente del sensor ni un pronóstico actualizado para revisar.",
                        "La evaluación se actualizará al recuperar una de esas fuentes.", "neutral", "Disponibilidad de datos")
    else:
        value, when = max(heat_values)
        formatted = f"{value:.1f}".replace(".", ",")
        if crop.strip().casefold() != "tomate":
            heat = Decision("¿Puede afectarle el calor?", "Aún no hay una regla para este cultivo",
                            f"El dato más alto disponible fue {formatted} °C, {when}.",
                            "Todavía no tenemos un valor de referencia para evaluar el calor en este cultivo.", "neutral", "Sensor y/o pronóstico")
        elif value >= TOMATO_REFERENCE.heat_alert:
            heat = Decision("¿Puede afectarle el calor?", "Temperatura alta para tomate",
                            f"La temperatura llegó a {formatted} °C {when}. Desde {TOMATO_REFERENCE.heat_alert:g} °C usamos un aviso orientativo; el efecto también depende de la variedad y del tiempo expuesto.",
                            "Usar sombra temporal en las horas de mayor calor y posponer la poda durante el episodio.", "attention", "Tomate · FAO y extensión universitaria")
        else:
            heat = Decision("¿Puede afectarle el calor?", "No se activó el aviso por calor",
                            f"La temperatura más alta fue {formatted} °C, {when}; no llegó a {TOMATO_REFERENCE.heat_alert:g} °C, el valor de aviso orientativo para tomate.",
                            "No se propone una medida adicional por calor con estos datos.", "calm", "Tomate · criterio orientativo, no diagnóstico")

    trend = summarize_soil(data)
    if not trend["available"]:
        signal_trend = Decision("¿La humedad del suelo está cambiando?", "Aún faltan lecturas para comparar",
                                "Necesitamos al menos 6 lecturas claras a lo largo de 20 minutos o más.",
                                "El historial mostrará el cambio con este modelo orientativo.", "neutral", "Historial del sensor")
    else:
        phrases = {
            "drying": "El sensor sugiere que el suelo se seca",
            "wetting": "El sensor sugiere más humedad",
            "stable": "La lectura del suelo se mantuvo parecida",
        }
        explanations = {
            "drying": "El número del sensor fue subiendo; en este modelo eso puede indicar que el suelo se está secando.",
            "wetting": "El número del sensor fue bajando; en este modelo eso puede indicar más humedad en el suelo.",
            "stable": "El número del sensor se mantuvo parecido durante este tramo.",
        }
        message = f"{explanations[trend['direction']]} Tramo revisado: {trend['start'].strftime('%d/%m %H:%M')}–{trend['end'].strftime('%d/%m %H:%M')}."
        action = "Este cambio describe las lecturas; por sí solo no confirma una sequía."
        signal_trend = Decision("¿La humedad del suelo está cambiando?", phrases[trend["direction"]], message,
                                action, "attention" if trend["direction"] == "drying" else "calm", "Sensor capacitivo · interpretación orientativa")
    return [irrigation, heat, signal_trend]


def build_recommendations(data: pd.DataFrame, forecast: Forecast | None, now: pd.Timestamp) -> list[Advice]:
    advice = []
    if forecast is not None and -pd.Timedelta(minutes=5) <= now - forecast.fetched_at <= pd.Timedelta(hours=2):
        future = upcoming_hours(forecast, now)
        complete = (
            len(future) == 24
            and future["probabilidad_lluvia_pct"].notna().all()
            and future["lluvia_mm"].notna().all()
            and future["fecha_hora"].diff().dropna().eq(pd.Timedelta(hours=1)).all()
        )
        if not future.empty:
            rainy = future["probabilidad_lluvia_pct"].ge(60).fillna(False) & future["lluvia_mm"].ge(0.1).fillna(False)
            total_value = future["lluvia_mm"].sum(min_count=1)
            total = float(total_value) if pd.notna(total_value) else float("nan")
            if rainy.any() and total >= 1:
                peak = float(future.loc[rainy, "probabilidad_lluvia_pct"].max())
                first = future.loc[rainy, "fecha_hora"].min()
                advice.append(Advice(
                    "rain_expected", "Hay probabilidad de lluvia",
                    f"El pronóstico muestra horas con lluvia probable a partir del {first.strftime('%d/%m a las %H:%M')}.",
                    "Si el cultivo está al aire libre, comprueba si recibe esa lluvia y revisa la tierra antes de decidir si regar.",
                    "Pronóstico · Open-Meteo",
                    f"Se activa con probabilidad de al menos 60 %, lluvia de al menos 0,1 mm en una misma hora y al menos 1 mm en el periodo disponible. Máxima probabilidad: {peak:.0f} %.",
                ))
            elif complete and future["probabilidad_lluvia_pct"].max() <= 20 and total < 0.1:
                advice.append(Advice(
                    "little_rain_expected", "Se prevé poca o ninguna lluvia",
                    "El pronóstico no muestra lluvia apreciable en las próximas 24 horas completas.",
                    "Comprueba la humedad de la tierra antes de decidir si regar. La ausencia de lluvia por sí sola no indica cuánta agua necesita el cultivo.",
                    "Pronóstico · Open-Meteo",
                    "Se activa con 24 horas de datos completos, probabilidad máxima de lluvia de hasta 20 % y acumulado menor de 0,1 mm.",
                ))
            temperature = future.dropna(subset=["temperatura_c"])
            if not temperature.empty:
                peak_row = temperature.loc[temperature["temperatura_c"].idxmax()]
                advice.append(Advice(
                    "warmest_hour", "La hora más cálida prevista",
                    f"Se prevén {float(peak_row['temperatura_c']):.1f} °C el {peak_row['fecha_hora'].strftime('%d/%m a las %H:%M')} dentro del periodo consultado.",
                    "Durante esas horas puedes observar si las plantas muestran marchitez y comprobar cómo está la tierra antes de cambiar el riego.",
                    "Pronóstico · Open-Meteo",
                    "Muestra el máximo horario disponible de las próximas 24 horas. No es un umbral de daño ni un diagnóstico del cultivo.",
                ))

    timestamp, row = latest_reading(data)
    if timestamp is not None and row is not None and -pd.Timedelta(minutes=1) <= now - timestamp <= pd.Timedelta(minutes=5):
        if row["problemas"]:
            advice.append(Advice(
                "sensor_review", "Hay una lectura que necesita revisión",
                "La última medición tiene datos ausentes, inválidos o fuera del rango de validación.",
                "Revisa la fila indicada en Datos antes de utilizar esa lectura para tomar una decisión.",
                "Mediciones · ESP32", f"Fila de origen: {int(row['fila_hoja'])}. Se conservan los datos originales.",
            ))
        elif "suelo_adc_en_maximo" in row["advertencias"]:
            advice.append(Advice(
                "soil_signal_limit", "La lectura alcanzó el máximo de la escala",
                "En ese punto el registro no distingue valores de señal más altos; no indica por sí mismo si la tierra está seca o húmeda.",
                "AgroSense conserva el valor y no lo convierte a humedad.",
                "Mediciones · ESP32", f"Fila de origen: {int(row['fila_hoja'])}. Lectura digital en el máximo configurado.",
            ))
    return advice
