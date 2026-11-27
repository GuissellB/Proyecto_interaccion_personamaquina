"""Pronóstico de Open-Meteo para una ubicación; sin escribir datos ni credenciales."""

from dataclasses import dataclass

import pandas as pd
import requests

from .data_cleaning import TIMEZONE
from .profiles import coordinates


API_URL = "https://api.open-meteo.com/v1/forecast"
HOURLY = {
    "temperature_2m": "temperatura_c",
    "relative_humidity_2m": "humedad_pct",
    "precipitation_probability": "probabilidad_lluvia_pct",
    "precipitation": "lluvia_mm",
}
DAILY = {
    "temperature_2m_max": "temperatura_max_c",
    "temperature_2m_min": "temperatura_min_c",
    "precipitation_sum": "lluvia_mm",
    "precipitation_probability_max": "probabilidad_lluvia_max_pct",
}


class WeatherError(ValueError):
    """Mensaje seguro que no expone la URL con coordenadas privadas."""


@dataclass
class Forecast:
    hourly: pd.DataFrame
    daily: pd.DataFrame
    fetched_at: pd.Timestamp


def _table(section: dict, columns: dict, frequency: str) -> pd.DataFrame:
    times = section.get("time")
    if not isinstance(times, list) or not times:
        raise ValueError
    if any(not isinstance(section.get(field), list) or len(section[field]) != len(times) for field in columns):
        raise ValueError
    dates = pd.to_datetime(times, format="%Y-%m-%dT%H:%M" if frequency == "hour" else "%Y-%m-%d", errors="raise")
    if dates.has_duplicates or dates.isna().any():
        raise ValueError
    table = pd.DataFrame({"fecha_hora" if frequency == "hour" else "fecha": dates.tz_localize(TIMEZONE)})
    for source, target in columns.items():
        values = pd.to_numeric(pd.Series(section[source]), errors="coerce").astype("Float64")
        values = values.mask(values.isin([float("inf"), float("-inf")]))
        if "pct" in target:
            values = values.where(values.between(0, 100))
        elif "mm" in target:
            values = values.where(values.ge(0))
        else:
            values = values.where(values.ge(-273.15))
        table[target] = values
    return table.sort_values(table.columns[0], kind="stable").reset_index(drop=True)


def fetch_forecast(latitude: float, longitude: float, session=None) -> Forecast:
    latitude, longitude = coordinates(latitude, longitude)
    client = session if session is not None else requests
    try:
        response = client.get(
            API_URL,
            params={
                "latitude": latitude, "longitude": longitude,
                "hourly": ",".join(HOURLY), "daily": ",".join(DAILY),
                "timezone": TIMEZONE, "forecast_days": 3,
                "temperature_unit": "celsius", "precipitation_unit": "mm",
            },
            timeout=(5, 20), allow_redirects=False,
        )
    except requests.RequestException:
        raise WeatherError("No se pudo consultar el pronóstico. Inténtalo de nuevo más tarde.") from None
    if response.status_code != 200:
        raise WeatherError("El servicio meteorológico no pudo completar la consulta.")
    try:
        payload = response.json()
        if payload.get("timezone") != TIMEZONE:
            raise ValueError
        hourly = _table(payload["hourly"], HOURLY, "hour")
        daily = _table(payload["daily"], DAILY, "day")
        humidity = hourly.groupby(hourly["fecha_hora"].dt.normalize())["humedad_pct"].mean()
        daily["humedad_media_pct"] = daily["fecha"].map(humidity).astype("Float64")
        invalid_temperatures = daily["temperatura_min_c"] > daily["temperatura_max_c"]
        daily.loc[invalid_temperatures.fillna(False), ["temperatura_min_c", "temperatura_max_c"]] = pd.NA
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise WeatherError("El pronóstico recibido está incompleto o tiene un formato inesperado.") from None
    return Forecast(hourly=hourly, daily=daily, fetched_at=pd.Timestamp.now(tz=TIMEZONE))


def upcoming_hours(forecast: Forecast, now: pd.Timestamp, hours: int = 24) -> pd.DataFrame:
    start = now.tz_convert(TIMEZONE).ceil("h")
    end = start + pd.Timedelta(hours=hours)
    return forecast.hourly.loc[
        forecast.hourly["fecha_hora"].ge(start) & forecast.hourly["fecha_hora"].lt(end)
    ].copy()
