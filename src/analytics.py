"""Análisis de mediciones y comparación con referencias explícitas del cultivo."""

from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
from dataclasses import dataclass

from .data_cleaning import TIMEZONE
from .weather import Forecast, upcoming_hours


@dataclass(frozen=True)
class CropReference:
    temperature_min: float
    temperature_max: float
    humidity_min: float
    humidity_max: float
    heat_alert: float
    source_url: str
    context: str


TOMATO_REFERENCE = CropReference(
    21, 27, 65, 75, 35,
    "https://www.fao.org/4/a1374s/a1374s02.pdf#page=56",
    "Referencia de crecimiento de tomate bajo cubierta. Las necesidades pueden variar con la etapa y entre el día y la noche.",
)
SOIL_ADC_MAX = 4095
SOIL_WET_MAX = 1365
SOIL_DRY_MIN = 2730


PERIODS = {
    "Todo el historial": None,
    "Últimas 24 horas registradas": pd.Timedelta(hours=24),
    "Últimos 7 días registrados": pd.Timedelta(days=7),
}


def select_period(data: pd.DataFrame, period: str) -> pd.DataFrame:
    dated = data.loc[data["fecha_hora"].notna()].copy()
    window = PERIODS[period]
    if window is not None and not dated.empty:
        dated = dated.loc[dated["fecha_hora"] >= dated["fecha_hora"].max() - window]
    return dated.sort_values(["fecha_hora", "fila_hoja"], kind="stable")


def latest_reading(data: pd.DataFrame) -> tuple[pd.Timestamp | None, pd.Series | None]:
    dated = data.loc[data["fecha_hora"].notna()]
    if dated.empty:
        return None, None
    timestamp = dated["fecha_hora"].max()
    latest = dated.loc[dated["fecha_hora"].eq(timestamp)]
    # Más de una lectura para ese instante requiere revisión, sin elegir una.
    return timestamp, latest.iloc[0] if len(latest) == 1 else None


def range_deviation(value: float, low: float, high: float) -> float:
    """Distancia al borde más cercano; negativa por debajo, positiva por encima."""
    return value - low if value < low else value - high if value > high else 0.0


def compare_to_reference(data: pd.DataFrame, forecast: Forecast | None, now: pd.Timestamp, crop: str) -> dict:
    if crop.strip().casefold() != "tomate":
        return {"available": False}
    timestamp, row = latest_reading(data)
    status, _ = freshness(timestamp, now)
    dated = timestamp is not None and status != "Hora por revisar"
    valid_air = dated and row is not None and bool(row["apta_ambiente"])
    fresh_forecast = forecast is not None and -pd.Timedelta(minutes=5) <= now - forecast.fetched_at <= pd.Timedelta(hours=2)
    future = upcoming_hours(forecast, now) if fresh_forecast else None
    reference = TOMATO_REFERENCE
    metrics = []
    for name, sensor_field, weather_field, low, high, unit in (
        ("Temperatura del aire", "temperatura_c", "temperatura_c", reference.temperature_min, reference.temperature_max, "°C"),
        ("Humedad del aire", "humedad_ambiental_pct", "humedad_pct", reference.humidity_min, reference.humidity_max, "puntos porcentuales"),
    ):
        sensor = float(row[sensor_field]) if valid_air else None
        values = future[weather_field].dropna() if future is not None else pd.Series(dtype=float)
        lower, upper = (float(values.min()), float(values.max())) if len(values) else (None, None)
        metrics.append({"name": name, "unit": unit, "low": low, "high": high, "sensor": sensor,
                        "sensor_deviation": range_deviation(sensor, low, high) if sensor is not None else None,
                        "forecast_min": lower, "forecast_max": upper, "hours": len(values),
                        "below_hours": int(values.lt(low).sum()), "above_hours": int(values.gt(high).sum()),
                        "forecast_low_deviation": range_deviation(lower, low, high) if lower is not None else None,
                        "forecast_high_deviation": range_deviation(upper, low, high) if upper is not None else None})
    return {"available": True, "timestamp": timestamp, "sensor_recent": status == "Lectura reciente",
            "sensor_status": status, "metrics": metrics}


def reference_comparison_chart(comparison: dict, metric_index: int = 0) -> go.Figure:
    """Compara una variable a la vez con su rango guía, sensor y pronóstico."""
    metric = comparison["metrics"][metric_index]
    temperature = metric_index == 0
    unit = "°C" if temperature else "%"
    timestamp = comparison["timestamp"]
    date = timestamp.strftime("%d/%m/%Y %H:%M") if timestamp is not None else "Sin fecha válida"
    recent = comparison["sensor_recent"]
    figure = go.Figure()
    figure.add_vrect(x0=metric["low"], x1=metric["high"], fillcolor="#dfead5", opacity=.85,
                     line_width=0, layer="below")
    if metric["sensor"] is not None:
        figure.add_trace(go.Scatter(
            x=[metric["sensor"]], y=[1], mode="markers+text",
            name="Última lectura" if recent else "Última lectura (antigua)",
            marker={"size": 13, "color": "#286b83" if recent else "#737b79",
                    "symbol": "circle" if recent else "circle-open", "line": {"width": 2}},
            text=[f"{metric['sensor']:.1f}".replace(".", ",")], textposition="top center",
            hovertemplate=f"Última lectura: %{{x:.1f}} {unit}<br>{date}<extra></extra>"))
    else:
        figure.add_annotation(x=.02, y=1, xref="x domain", yref="y", text="Sin lectura válida",
                              showarrow=False, xanchor="left", font={"color": "#747c72", "size": 11})
    if metric["forecast_min"] is not None:
        lower, upper = metric["forecast_min"], metric["forecast_max"]
        figure.add_trace(go.Scatter(
            x=[lower, upper], y=[0, 0], mode="lines+markers", name="Pronóstico próximo día",
            line={"color": "#b87528", "width": 6}, marker={"size": 8, "symbol": "diamond"},
            hovertemplate=f"Pronóstico próximo día: %{{x:.1f}} {unit}<br>{metric['hours']} horas disponibles<extra></extra>"))
    else:
        figure.add_annotation(x=.02, y=0, xref="x domain", yref="y", text="Sin pronóstico vigente",
                              showarrow=False, xanchor="left", font={"color": "#747c72", "size": 11})
    observed = [value for value in (metric["sensor"], metric["forecast_min"], metric["forecast_max"]) if value is not None]
    axis_range = [min([metric["low"] - 5, *observed]) - 1, max([metric["high"] + 5, *observed]) + 1]
    figure.update_layout(
        height=210, margin={"l": 8, "r": 16, "t": 24, "b": 8}, showlegend=False,
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font={"family": "Arial, sans-serif", "color": "#34462e", "size": 11},
        xaxis={"range": axis_range, "ticksuffix": f" {unit}", "showgrid": True, "gridcolor": "#edf0e8", "zeroline": False},
        yaxis={"tickvals": [1, 0], "ticktext": ["Última lectura", "Próximo día"], "range": [-.55, 1.55], "showgrid": False, "zeroline": False},
    )
    return figure


def freshness(timestamp: pd.Timestamp | None, now: pd.Timestamp) -> tuple[str, str]:
    if timestamp is None:
        return "Sin fecha válida", "No hay una fecha válida para identificar la última medición."
    age = now - timestamp
    if age < -pd.Timedelta(minutes=1):
        return "Hora por revisar", "La última lectura tiene una fecha posterior a la hora actual."
    minutes = max(0, int(age.total_seconds() // 60))
    if age <= pd.Timedelta(minutes=5):
        return "Lectura reciente", f"La última medición se recibió hace {minutes} min."
    if minutes < 60:
        elapsed = f"{minutes} minutos"
    elif minutes < 1440:
        elapsed = f"{minutes // 60} horas y {minutes % 60} minutos"
    else:
        elapsed = f"{minutes // 1440} días y {(minutes % 1440) // 60} horas"
    return "Sin mediciones recientes", f"La última medición se recibió hace {elapsed}. Los valores corresponden a esa fecha."


def measurement_sessions(data: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    """Identifica tramos continuos sin confundir un apagado con un cambio ambiental."""
    dated = data.loc[data["fecha_hora"].notna()].sort_values("fecha_hora", kind="stable")
    differences = dated["fecha_hora"].diff()
    positive = differences.loc[differences.gt(pd.Timedelta(0))]
    # Mediana inferior: con pocas lecturas una interrupción no define la cadencia.
    typical = positive.sort_values().iloc[(len(positive) - 1) // 2] if not positive.empty else pd.Timedelta(minutes=1)
    gap = max(pd.Timedelta(minutes=5), typical * 3)
    groups = differences.gt(gap).cumsum()
    return dated, groups


def summarize_changes(data: pd.DataFrame) -> dict:
    """Compara promedios del inicio y final del último tramo, sin inferir causas."""
    dated, groups = measurement_sessions(data)
    unavailable = {
        "available": False,
        "message": "Este tramo necesita al menos 6 lecturas ambientales válidas durante 20 minutos para comparar su inicio y su final.",
    }
    if dated.empty:
        return unavailable
    latest = dated.loc[dated["fecha_hora"].eq(dated["fecha_hora"].max())]
    if len(latest) != 1 or not bool(latest.iloc[0]["apta_ambiente"]):
        return {"available": False, "message": "La última lectura ambiental necesita revisión. Puedes consultar sus incidencias en Datos."}
    session = dated.loc[groups.eq(groups.iloc[-1])]
    valid = session.loc[session["apta_ambiente"]]
    if len(valid) < 6 or valid["fecha_hora"].max() - valid["fecha_hora"].min() < pd.Timedelta(minutes=20):
        return unavailable
    edge_count = max(3, len(valid) // 3)
    first, last = valid.head(edge_count), valid.tail(edge_count)
    result = {
        "available": True,
        "start": valid["fecha_hora"].min(),
        "end": valid["fecha_hora"].max(),
        "measurements": len(valid),
        "comparison_count": edge_count,
        "excluded": len(session) - len(valid),
    }
    for column in ("temperatura_c", "humedad_ambiental_pct"):
        initial, final = float(first[column].mean()), float(last[column].mean())
        result[column] = {
            "initial": initial, "final": final, "change": final - initial,
            "minimum": float(valid[column].min()), "maximum": float(valid[column].max()),
        }
    return result


def aggregate_environment(data: pd.DataFrame, frequency: str) -> pd.DataFrame:
    """Agrupa solo periodos con lecturas válidas, sin crear ni rellenar periodos vacíos."""
    if frequency not in ("h", "D"):
        raise ValueError("La agrupación debe ser por hora o por día.")
    valid = data.loc[data["apta_ambiente"] & data["fecha_hora"].notna()].copy()
    valid["periodo"] = valid["fecha_hora"].dt.floor(frequency)
    return valid.groupby("periodo", sort=True).agg(
        mediciones=("fila_hoja", "size"),
        temperatura_media_c=("temperatura_c", "mean"),
        temperatura_min_c=("temperatura_c", "min"),
        temperatura_max_c=("temperatura_c", "max"),
        humedad_media_pct=("humedad_ambiental_pct", "mean"),
        inicio=("fecha_hora", "min"),
        fin=("fecha_hora", "max"),
    ).reset_index()


def environment_indicators(data: pd.DataFrame) -> dict:
    """Indicadores del periodo observado, sin confundir sus valores con un pronóstico."""
    valid = data.loc[data["apta_ambiente"] & data["fecha_hora"].notna()]
    if valid.empty:
        return {"available": False, "count": 0}
    return {
        "available": True, "count": len(valid),
        "temperature_mean": float(valid["temperatura_c"].mean()),
        "temperature_min": float(valid["temperatura_c"].min()),
        "temperature_max": float(valid["temperatura_c"].max()),
        "humidity_mean": float(valid["humedad_ambiental_pct"].mean()),
        "start": valid["fecha_hora"].min(), "end": valid["fecha_hora"].max(),
    }


def summarize_soil(data: pd.DataFrame) -> dict:
    """Estima secado o humedecimiento por la dirección inversa del sensor capacitivo."""
    dated, groups = measurement_sessions(data)
    unavailable = {"available": False, "direction": "unknown"}
    if dated.empty:
        return unavailable
    session = dated.loc[groups.eq(groups.iloc[-1])]
    usable = session["humedad_suelo_adc"].gt(0) & session["humedad_suelo_adc"].lt(4095)
    usable &= session["problemas"].map(lambda flags: "fecha_cultivo_repetidos" not in flags)
    if len(session.loc[session["fecha_hora"].eq(session["fecha_hora"].max())]) != 1 or not bool(usable.fillna(False).iloc[-1]):
        return unavailable
    valid = session.loc[usable.fillna(False)]
    if len(valid) < 6 or valid["fecha_hora"].max() - valid["fecha_hora"].min() < pd.Timedelta(minutes=20):
        return unavailable
    count = max(3, len(valid) // 3)
    change = float(valid.tail(count)["humedad_suelo_adc"].mean() - valid.head(count)["humedad_suelo_adc"].mean())
    direction = "drying" if change > 0 else "wetting" if change < 0 else "stable"
    return {"available": True, "direction": direction, "change_counts": change,
            "start": valid["fecha_hora"].min(), "end": valid["fecha_hora"].max(), "count": len(valid)}


def history_chart(data: pd.DataFrame, column: str, label: str, color: str) -> go.Figure:
    """No conecta interrupciones largas ni valores inválidos con líneas continuas."""
    dated, groups = measurement_sessions(data)
    figure = go.Figure()
    for _, part in dated.groupby(groups, sort=False):
        # El gráfico presenta hora local, independientemente de la zona del navegador.
        local_time = part["fecha_hora"].dt.tz_convert(TIMEZONE).dt.tz_localize(None)
        usable = part["problemas"].map(lambda flags: "fecha_cultivo_repetidos" not in flags)
        if column != "humedad_suelo_adc":
            usable &= part["apta_ambiente"]
        values = [float(value) if ok and pd.notna(value) else None for value, ok in zip(part[column], usable)]
        figure.add_trace(go.Scatter(
            x=local_time, y=values, mode="lines+markers", connectgaps=False,
            line={"color": color, "width": 2.5}, marker={"size": 4},
            name=label, showlegend=False,
            hovertemplate="%{x|%d/%m %H:%M:%S}<br>" + label + ": %{y}<extra></extra>",
        ))
    figure.update_layout(
        height=270, margin={"l": 5, "r": 12, "t": 10, "b": 10},
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font={"family": "Arial, sans-serif", "color": "#40503d"},
        xaxis={"title": "Hora de Costa Rica", "showgrid": False, "tickformat": "%d/%m · %H:%M"},
        yaxis={"title": label, "gridcolor": "#e7ebdf", "zeroline": False},
        hovermode="x unified",
    )
    return figure
