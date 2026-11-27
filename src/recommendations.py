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
        irrigation = Decision("¿Hace falta regar?", "No se puede estimar con esta lectura",
                              "La lectura del suelo está ausente, ambigua o fuera de la escala esperada.",
                              "No se emite una sugerencia de riego para esta medición.", "neutral", "Calidad de la lectura")
    else:
        date_text = timestamp.strftime("%d/%m/%Y %H:%M") if timestamp is not None else "fecha no disponible"
        age_text = "" if recent else f" La lectura es del {date_text}; es una referencia de ese momento, no confirma la condición actual."
        count = float(row["humedad_suelo_adc"])
        if soil.state == "dry":
            irrigation = Decision("¿Hace falta regar?", "Poca humedad según la última lectura",
                                  f"El sensor registró {count:.0f} cuentas; en este modelo, una señal alta apunta a suelo más seco.{age_text}",
                                  "Para esa condición, se sugiere regar al pie del cultivo. Esta lectura no define una cantidad de agua.", "attention", "Sensor capacitivo · interpretación orientativa")
        elif soil.state == "wet":
            irrigation = Decision("¿Hace falta regar?", "Suelo húmedo según la última lectura",
                                  f"El sensor registró {count:.0f} cuentas; en este modelo, una señal baja apunta a suelo más húmedo.{age_text}",
                                  "Puedes posponer el riego mientras las nuevas lecturas mantengan esta señal.", "calm", "Sensor capacitivo · interpretación orientativa")
        else:
            irrigation = Decision("¿Hace falta regar?", "Humedad intermedia estimada",
                                  f"El sensor registró {count:.0f} cuentas, en la franja intermedia del modelo.{age_text}",
                                  "No hay una señal clara para aumentar o suspender el riego.", "calm", "Sensor capacitivo · interpretación orientativa")

    heat_values = []
    if recent and row is not None and bool(row["apta_ambiente"]):
        heat_values.append((float(row["temperatura_c"]), "medidos por el sensor"))
    if current_forecast:
        future = upcoming_hours(forecast, now).dropna(subset=["temperatura_c"])
        if not future.empty:
            peak = future.loc[future["temperatura_c"].idxmax()]
            heat_values.append((float(peak["temperatura_c"]), f"previstos el {peak['fecha_hora'].strftime('%d/%m a las %H:%M')}"))
    if not heat_values:
        heat = Decision("¿Puede afectarle el calor?", "Faltan datos actuales de temperatura",
                        "No hay una lectura reciente ni un pronóstico utilizable.",
                        "La evaluación se actualizará al recuperar una de esas fuentes.", "neutral", "Disponibilidad de datos")
    else:
        value, when = max(heat_values)
        formatted = f"{value:.1f}".replace(".", ",")
        if crop.strip().casefold() != "tomate":
            heat = Decision("¿Puede afectarle el calor?", "Riesgo de calor sin clasificar",
                            f"Máxima disponible: {formatted} °C, {when}.",
                            "Este cultivo todavía no tiene un umbral de calor respaldado en la aplicación.", "neutral", "Sensor y/o pronóstico")
        elif value >= TOMATO_REFERENCE.heat_alert:
            heat = Decision("¿Puede afectarle el calor?", "Calor alto para tomate",
                            f"Hay {formatted} °C {when}. Desde {TOMATO_REFERENCE.heat_alert:g} °C puede afectarse el desarrollo; depende también de la variedad y la duración.",
                            "Usar sombra temporal en las horas de mayor calor y posponer la poda durante el episodio.", "attention", "Tomate · FAO y extensión universitaria")
        else:
            heat = Decision("¿Puede afectarle el calor?", "Sin señal de calor alto en los datos disponibles",
                            f"La mayor temperatura disponible es {formatted} °C, {when}; no alcanza el criterio orientativo de {TOMATO_REFERENCE.heat_alert:g} °C para tomate.",
                            "No se propone una medida adicional por calor con estos datos.", "calm", "Tomate · criterio orientativo, no diagnóstico")

    trend = summarize_soil(data)
    if not trend["available"]:
        signal_trend = Decision("¿La humedad del suelo está cambiando?", "Aún no hay un tramo continuo para comparar",
                                "Se necesitan varias lecturas válidas en un mismo tramo.",
                                "El historial mostrará el cambio con este modelo orientativo.", "neutral", "Historial del sensor")
    else:
        phrases = {"drying": "la señal apunta a menos humedad", "wetting": "la señal apunta a más humedad", "stable": "la humedad estimada se mantuvo similar"}
        message = f"{phrases[trend['direction']]} en el último tramo registrado ({trend['start'].strftime('%d/%m %H:%M')}–{trend['end'].strftime('%d/%m %H:%M')})."
        action = "La tendencia describe ese tramo y no diagnostica sequía." if not recent else "La tendencia orienta sobre el suelo; no diagnostica sequía."
        signal_trend = Decision("¿La humedad del suelo está cambiando?", phrases[trend["direction"]].capitalize(), message,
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
