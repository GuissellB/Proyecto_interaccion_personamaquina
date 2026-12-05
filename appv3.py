"""Interfaz local de AgroSense: monitoreo, historial y calidad de las mediciones."""

from __future__ import annotations

import os
from pathlib import Path
import tomllib


import folium
import pandas as pd
import streamlit as st
from streamlit_folium import st_folium

from src.analytics import (
    PERIODS, freshness, history_chart, latest_reading,
    select_period, summarize_changes, summarize_soil,
)
from src.data_cleaning import TIMEZONE, CleaningResult, DataError, read_measurements
from src.sheets_client import SheetsError, create_session, load_config
from src.profiles import ProfileError, coordinates, load_profile, save_profile
from src.weather import Forecast, WeatherError, fetch_forecast, upcoming_hours
from src.recommendations import build_decisions, interpret_soil


ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "config" / "sheets.local.toml"
PROFILES = ROOT / "config" / "cultivos.local.json"
ISSUE_LABELS = {
    "fecha_hora_invalida": "Fecha u hora inválida",
    "cultivo_vacio": "Cultivo sin identificar",
    "fecha_cultivo_repetidos": "Varias lecturas para el mismo instante y cultivo",
    "suelo_adc_en_maximo": "Lectura del suelo en el máximo de la escala digital",
}
for field, label in (
    ("temperatura_c", "Temperatura"),
    ("humedad_ambiental_pct", "Humedad ambiental"),
    ("humedad_suelo_adc", "Lectura del suelo"),
):
    ISSUE_LABELS[f"{field}_ausente_o_invalido"] = f"{label}: dato ausente o inválido"
    ISSUE_LABELS[f"{field}_fuera_de_rango"] = f"{label}: valor fuera del rango de validación"


def credentials_location(config_path: Path) -> str:
    location = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if location:
        return location
    try:
        with config_path.open("rb") as stream:
            location = tomllib.load(stream).get("local", {}).get("credentials_file", "")
        if not isinstance(location, str) or not location:
            raise ValueError
        return location
    except (OSError, ValueError, TypeError, AttributeError):
        raise SheetsError("No se encontró la configuración local de acceso.") from None


@st.cache_data(ttl=60, show_spinner=False, max_entries=4)
def load_snapshot(config_path: str, credentials_path: str) -> tuple[CleaningResult, pd.Timestamp]:
    config = load_config(Path(config_path))
    with create_session(credentials_path) as session:
        result = read_measurements(config, session)
    return result, pd.Timestamp.now(tz=TIMEZONE)


@st.cache_data(ttl=1800, show_spinner=False, max_entries=8)
def load_weather(latitude: float, longitude: float) -> Forecast:
    return fetch_forecast(latitude, longitude)


def refresh_dashboard():
    load_snapshot.clear()
    load_weather.clear()


def display_number(row: pd.Series | None, column: str, decimals: int = 1, unit: str = "") -> str:
    if row is None or pd.isna(row[column]):
        return "—"
    value = f"{float(row[column]):.{decimals}f}".replace(".", ",")
    return value + unit


def issue_text(row: pd.Series) -> str:
    flags = (*row["problemas"], *row["advertencias"])
    return "; ".join(ISSUE_LABELS.get(flag, "Revisar medición") for flag in flags) if flags else "Sin incidencias detectadas"


def decimal_text(value: float, digits: int = 1) -> str:
    return f"{value:.{digits}f}".replace(".", ",")


def render_location_editor(crop: str):
    try:
        profile = load_profile(PROFILES, crop)
    except ProfileError as error:
        st.warning(str(error))
        return None
    prefix = f"location.{crop}."
    lat_key, lon_key, name_key = prefix + "latitude", prefix + "longitude", prefix + "name"
    saved = None if profile is None else tuple(reversed(profile["ubicacion"]["coordinates"]))
    name = "" if profile is None else profile.get("nombre", profile.get("parcela", ""))
    if st.session_state.pop(prefix + "reset", False):
        st.session_state[lat_key] = None if saved is None else saved[0]
        st.session_state[lon_key] = None if saved is None else saved[1]
        st.session_state[name_key] = name
        st.session_state[prefix + "click"] = None
        st.session_state[prefix + "revision"] = st.session_state.get(prefix + "revision", 0) + 1
    st.session_state.setdefault(lat_key, None if saved is None else saved[0])
    st.session_state.setdefault(lon_key, None if saved is None else saved[1])
    st.session_state.setdefault(name_key, name)
    current = (st.session_state[lat_key], st.session_state[lon_key])
    has_point = current is not None and all(value is not None for value in current)
    location_map = folium.Map(location=current if has_point else [9.75, -84.0], zoom_start=14 if has_point else 7,
                              tiles="OpenStreetMap", control_scale=False, scrollWheelZoom=False)
    if has_point:
        folium.Marker(current, tooltip="Tu cultivo", icon=folium.Icon(color="green")).add_to(location_map)
    st.caption("Elige un punto en el mapa o escribe las coordenadas.")
    result = st_folium(location_map, height=220, use_container_width=True,
                       returned_objects=["last_clicked"],
                       key=prefix + f"map.{st.session_state.get(prefix + 'revision', 0)}.editor")
    clicked = result.get("last_clicked") if isinstance(result, dict) else None
    if isinstance(clicked, dict):
        try:
            point = coordinates(clicked.get("lat"), clicked.get("lng"))
            if point != st.session_state.get(prefix + "click"):
                st.session_state[lat_key], st.session_state[lon_key] = point
                st.session_state[prefix + "click"] = point
                st.rerun(scope="fragment")
        except ProfileError:
            st.warning("No se pudo interpretar ese punto.")
    if has_point:
        selected_name = st.session_state[name_key].strip() or crop
        st.caption(f"Ubicación seleccionada: {selected_name} · Latitud {current[0]:.5f} · Longitud {current[1]:.5f}")
    else:
        st.info("Toca el mapa o escribe las coordenadas para elegir una ubicación.")
    st.text_input("Nombre del lugar (opcional)", key=name_key, max_chars=120, placeholder="Por ejemplo: Mi lote")
    latitude_column, longitude_column = st.columns(2)
    with latitude_column:
        latitude = st.number_input("Latitud", min_value=-90.0, max_value=90.0, value=None, format="%.6f", key=lat_key)
    with longitude_column:
        longitude = st.number_input("Longitud", min_value=-180.0, max_value=180.0, value=None, format="%.6f", key=lon_key)
    save_column, cancel_column = st.columns(2)
    save = save_column.button("Guardar ubicación", key=prefix + "save", type="primary",
                              disabled=latitude is None or longitude is None, width="stretch")
    cancel = cancel_column.button("Cancelar", key=prefix + "cancel", width="stretch")
    if save:
        try:
            save_profile(PROFILES, crop, st.session_state[name_key], latitude, longitude)
            st.session_state[prefix + "reset"] = True
            st.session_state["location.dialog_open"] = False
            load_weather.clear()
            st.rerun()
        except ProfileError as error:
            st.warning(str(error))
    if cancel:
        st.session_state[prefix + "reset"] = True
        st.session_state["location.dialog_open"] = False
        st.rerun()
    return profile


def _close_location_dialog():
    st.session_state["location.dialog_open"] = False

@st.dialog("Seleccionar ubicación", on_dismiss=_close_location_dialog)
def render_location_dialog(crop: str):
    render_location_editor(crop)


def render_latest(data: pd.DataFrame, now: pd.Timestamp):
    timestamp, latest = latest_reading(data)
    status, message = freshness(timestamp, now)
    context, metrics = st.columns([.8, 2.2], gap="medium", vertical_alignment="center")
    with context:
        st.markdown("### Última medición")
        if timestamp is None:
            st.info("Todavía no hay una medición con fecha válida.")
            return
        age_text = message.replace("La última medición se recibió ", "").split(". Los valores corresponden", 1)[0].rstrip(".")
        st.caption(timestamp.strftime("%d/%m/%Y · %H:%M") + " · Costa Rica")
        if latest is None:
            st.warning("Hay más de una medición con esta fecha; no elegimos una al azar.")
        elif latest["problemas"]:
            st.warning("Hay un dato que requiere revisión. Puedes ver el detalle en Fuentes y datos.")
        elif status != "Lectura reciente":
            st.warning(f"Lectura antigua · fue tomada {age_text}. No representa el estado actual.")
    soil_value = latest["humedad_suelo_adc"] if latest is not None else pd.NA
    soil = interpret_soil(soil_value)
    with metrics:
        temperature, air_humidity, soil_card, age = st.columns(4, gap="small")
        with temperature:
            st.metric("🌡️ Temperatura", display_number(latest, "temperatura_c", unit=" °C"))
        with air_humidity:
            st.metric("💧 Humedad del aire", display_number(latest, "humedad_ambiental_pct", decimals=0, unit=" %"))
        with soil_card:
            soil_label = f"🌱 Suelo · {float(soil_value):.0f} cuentas" if pd.notna(soil_value) else "🌱 Señal del suelo"
            st.metric(soil_label, soil.label)
        with age:
            age_value = age_text.removeprefix("hace ").capitalize() if status != "Hora por revisar" else "Por revisar"
            st.metric("🕒 Antigüedad", age_value)
        st.caption("La señal del suelo se interpreta de forma orientativa; no es un porcentaje de agua.")


def render_forecast(forecast: Forecast | None, profile, error: str, now: pd.Timestamp, crop: str):
    st.markdown("### El tiempo que viene")
    location_prefix = f"location.{crop}."
    with st.container(key="forecast-location"):
        location_info, location_action = st.columns([2.2, 1], gap="small", vertical_alignment="center")
        with location_info:
            if profile is not None:
                longitude, latitude = profile["ubicacion"]["coordinates"]
                name = profile.get("nombre", profile.get("parcela", "")) or crop
                st.markdown(f"**📍 {name}**")
                st.caption(f"Latitud {latitude:.5f} · Longitud {longitude:.5f}")
            else:
                st.markdown("**📍 Ubicación por seleccionar**")
                st.caption("El pronóstico necesita un punto guardado.")
        with location_action:
            button_label = "Cambiar ubicación" if profile is not None else "Seleccionar ubicación"
            if st.button(button_label, key=location_prefix + "open-dialog", width="stretch"):
                st.session_state["location.dialog_open"] = True
    if st.session_state.get("location.dialog_open", False):
        render_location_dialog(crop)
        st.session_state["location.dialog_open"] = False
    if error:
        st.warning(error)
        return
    if profile is None:
        st.info("Selecciona una ubicación para consultar el pronóstico de esa zona.")
        return
    if forecast is None or not -pd.Timedelta(minutes=5) <= now - forecast.fetched_at <= pd.Timedelta(hours=2):
        st.info("No hay un pronóstico actualizado disponible.")
        return
    future = upcoming_hours(forecast, now)
    rain = future.loc[future["probabilidad_lluvia_pct"].ge(60).fillna(False) & future["lluvia_mm"].ge(.1).fillna(False)]
    if not rain.empty:
        st.write(f"Lluvia probable desde el {rain.iloc[0]['fecha_hora'].strftime('%d/%m a las %H:%M')}.")
    elif len(future) == 24 and future["lluvia_mm"].notna().all() and future["probabilidad_lluvia_pct"].notna().all() and future["lluvia_mm"].sum() < .1 and future["probabilidad_lluvia_pct"].max() <= 20:
        st.write("Se prevé poca o ninguna lluvia en las próximas 24 horas.")
    else:
        st.write("El pronóstico disponible no da una señal concluyente de lluvia para las próximas horas.")
    days = forecast.daily.loc[forecast.daily["fecha"].dt.date.ge(now.date())].head(3)
    if days.empty:
        st.info("Faltan días actuales en el pronóstico.")
        return
    cards = []
    weekdays = ("Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo")
    for _, day in days.iterrows():
        date = day["fecha"]
        label = "Hoy" if date.date() == now.date() else "Mañana" if date.date() == (now + pd.Timedelta(days=1)).date() else weekdays[date.weekday()]
        def value(field, unit, digits=0):
            return "Sin dato" if pd.isna(day[field]) else decimal_text(float(day[field]), digits) + unit
        icon = "☂" if pd.notna(day["lluvia_mm"]) and day["lluvia_mm"] >= 1 else "◌"
        cards.append(f'<article class="weather-day"><strong>{label}</strong><small>{date.strftime("%d/%m")}</small><span class="weather-symbol" aria-hidden="true">{icon}</span><b>{value("temperatura_min_c", "°")} – {value("temperatura_max_c", "°C")}</b><span>{value("lluvia_mm", " mm", 1)} de lluvia</span><small>{value("probabilidad_lluvia_max_pct", " %")} de probabilidad máxima</small></article>')
    st.html('<div class="weather-days" aria-label="Pronóstico de tres días">' + ''.join(cards) + '</div>')
    st.caption(f"Open-Meteo · Consulta {forecast.fetched_at.strftime('%d/%m %H:%M')} · Cada día se muestra completo, incluidas las horas transcurridas de hoy.")


def render_decisions(data: pd.DataFrame, forecast: Forecast | None, now: pd.Timestamp, crop: str):
    title_column, help_column = st.columns([5, 1], vertical_alignment="center")
    with title_column:
        st.markdown("### Análisis y recomendaciones")
    with help_column:
        with st.popover("ⓘ Criterios", help="Consulta cómo se preparan los avisos."):
            st.markdown("#### ¿Cómo llegamos a estos avisos?")
            st.caption("AgroSense compara las mediciones y el pronóstico con algunos criterios. Son orientaciones, no diagnósticos. «Sin aviso» solo significa que esa regla no se activó.")

            st.markdown("**Qué está pasando**")
            st.write("Resume la medición más reciente, cuándo se tomó y si hay datos que conviene revisar. Una lectura antigua describe ese momento; no confirma cómo está el cultivo ahora.")
            st.markdown("**Riego**")
            st.write("Compara la lectura del sensor del suelo con tres franjas provisionales. La franja asociada con menos humedad muestra un aviso; las otras no lo activan. El sensor todavía no está calibrado para este suelo.")
            with st.expander("Ver los valores usados para el suelo"):
                st.write("En esta versión, de 2730 a 4094 se interpreta como posible poca humedad; de 1 a 1365, como posible suelo húmedo; y los valores intermedios quedan entre ambas franjas. El 0, el máximo 4095 y las lecturas faltantes o dudosas no se clasifican.")
                st.caption("Estos cortes dividen provisionalmente la escala del prototipo. No son porcentajes de agua ni límites calibrados para este terreno.")

            st.markdown("**Sequedad**")
            st.write("Compara varias lecturas del tramo reciente. Si el número del sensor sube, puede ser una señal de que el suelo se está secando. Esto describe un cambio; no confirma una sequía.")
            with st.expander("¿Cuándo hay suficientes lecturas?"):
                st.write("Se necesitan al menos 6 lecturas válidas repartidas durante 20 minutos o más, sin una interrupción larga entre ellas. Si no se cumple, AgroSense indica que aún no puede evaluar el cambio.")

            st.markdown("**Calor**")
            st.write("Revisa la temperatura reciente del sensor y la del pronóstico. Para tomate, muestra un aviso desde 35 °C. Es una referencia orientativa; otros cultivos aún no tienen un límite configurado.")
            with st.expander("¿Qué datos de temperatura se usan?"):
                st.write("Se toma la temperatura más alta disponible entre una lectura reciente del sensor y un pronóstico consultado en las últimas 2 horas. Si no hay datos utilizables, o el cultivo no tiene un valor configurado, no se puede evaluar.")
                st.caption("El valor de 35 °C es una regla simplificada para este prototipo, no un límite universal para todas las variedades o etapas del tomate.")

            with st.expander("¿De dónde salen estas referencias?"):
                st.markdown("- [Documentación de lectura del ESP32](https://docs.espressif.com/projects/arduino-esp32/en/latest/api/adc.html)")
                st.markdown("- [Guía de calibración para un sensor capacitivo de suelo](https://wiki.dfrobot.com/sen0193/docs/18037)")
                st.markdown("- [Referencias de cultivo de tomate de la FAO](https://www.fao.org/4/a1374s/a1374s02.pdf)")
                st.markdown("- [Datos del pronóstico de Open-Meteo](https://open-meteo.com/)")
                st.caption("La hoja no confirma el modelo exacto del sensor instalado. Por eso, la interpretación del suelo y algunos valores siguen siendo provisionales.")

    category = {
        "¿Hace falta regar?": "Riego",
        "¿La humedad del suelo está cambiando?": "Sequedad",
        "¿Puede afectarle el calor?": "Calor",
    }
    order = ("Riego", "Sequedad", "Calor")
    items = sorted(build_decisions(data, forecast, now, crop), key=lambda item: order.index(category.get(item.question, "Calor")))
    columns = st.columns(3, gap="small", vertical_alignment="top")
    state_labels = {"attention": ("Conviene revisar", "attention"), "calm": ("Sin aviso", "calm"), "neutral": ("No se pudo evaluar", "neutral")}
    for index, (column, item) in enumerate(zip(columns, items)):
        label = category.get(item.question, "Campo")
        state, tone = state_labels.get(item.tone, state_labels["neutral"])
        reason_preview = item.reason.split(" La lectura es del ", 1)[0]
        with column, st.container(key=f"analysis-card-{index}"):
            st.markdown(f"#### {label}")
            st.html(f'<span class="analysis-status {tone}">{state}</span>')
            st.markdown("**¿Qué detectamos?**")
            st.markdown(f"**{plain_decision_title(item)}.**")
            st.write(reason_preview)
            st.markdown("**¿Qué hacer?**")
            st.write(item.action)
            detail_title = {
                "attention": "¿Por qué aparece este aviso?",
                "calm": "¿Cómo se decidió?",
                "neutral": "¿Por qué no se pudo evaluar?",
            }.get(item.tone, "¿Cómo se decidió?")
            with st.expander(detail_title):
                st.write(item.reason)
                st.caption(plain_source(item.source))


def plain_decision_title(item) -> str:
    """Replace rule-engine wording with short phrases suited to the dashboard."""
    replacements = {
        "No se puede estimar con esta lectura": "Faltan datos claros del suelo",
        "Poca humedad según la última lectura": "La lectura sugiere poca humedad",
        "Suelo húmedo según la última lectura": "La lectura sugiere suelo húmedo",
        "Humedad intermedia estimada": "Lectura entre las dos franjas",
        "Faltan datos actuales de temperatura": "Faltan datos recientes de temperatura",
        "Riesgo de calor sin clasificar": "Aún no hay una regla para este cultivo",
        "Calor alto para tomate": "Temperatura alta para tomate",
        "Sin señal de calor alto en los datos disponibles": "No se activó el aviso por calor",
        "Aún no hay un tramo continuo para comparar": "Aún faltan lecturas para comparar",
        "La señal apunta a menos humedad": "El sensor sugiere que el suelo se seca",
        "La señal apunta a más humedad": "El sensor sugiere más humedad",
        "La humedad estimada se mantuvo similar": "La lectura del suelo se mantuvo parecida",
    }
    return replacements.get(item.title, item.title)


def plain_source(source: str) -> str:
    """Present evidence labels without sensor or data-quality jargon."""
    replacements = {
        "Sensor capacitivo · interpretación orientativa": "Lectura del sensor del suelo · estimación provisional",
        "Calidad de la lectura": "Lectura del sensor",
        "Disponibilidad de datos": "Datos disponibles",
        "Sensor y/o pronóstico": "Sensor y pronóstico del tiempo",
        "Tomate · FAO y extensión universitaria": "Referencias sobre el tomate",
        "Tomate · criterio orientativo, no diagnóstico": "Referencia orientativa para tomate",
        "Historial del sensor": "Mediciones guardadas",
    }
    return replacements.get(source, source)


def render_what_is_happening(data: pd.DataFrame, now: pd.Timestamp):
    timestamp, latest = latest_reading(data)
    status, message = freshness(timestamp, now)
    summary, limitation = st.columns([3, 1], gap="medium", vertical_alignment="center")
    with summary:
        st.markdown("### ¿Qué está pasando con tu cultivo?")
        if latest is None:
            st.write("No podemos resumir la condición porque hay varias lecturas con la misma fecha o no hay una lectura utilizable.")
        else:
            sentences = []
            temperature = latest["temperatura_c"]
            humidity = latest["humedad_ambiental_pct"]
            if pd.notna(temperature) and pd.notna(humidity) and bool(latest["apta_ambiente"]):
                sentences.append(f"En la última medición, el aire estaba a {decimal_text(float(temperature))} °C y con {decimal_text(float(humidity), 0)} % de humedad.")
            soil_signal = latest["humedad_suelo_adc"]
            soil = interpret_soil(soil_signal)
            if pd.notna(soil_signal):
                sentences.append(f"El sensor del suelo sugiere «{soil.label.lower()}».")
            st.write(" ".join(sentences) if sentences else "Esta lectura no tiene datos suficientes para resumir las condiciones del cultivo.")
            if latest["problemas"]:
                st.caption("Hay datos de esta lectura que conviene revisar: " + issue_text(latest) + ".")
    with limitation:
        if timestamp is None:
            st.warning("Fecha por revisar")
        elif status != "Lectura reciente":
            age = message.replace("La última medición se recibió ", "Tomada ").split(". Los valores corresponden", 1)[0].rstrip(".")
            st.warning(f"Lectura antigua · {age}. No confirma el estado actual.")
        else:
            st.success("Lectura reciente")
    st.caption("La lectura del suelo es aproximada porque el sensor todavía no se ha ajustado para este lugar. No es un porcentaje de agua.")


def render_trend_preview(data: pd.DataFrame):
    st.markdown("### Tendencias")
    periods = {
        "Última semana": "Últimos 7 días registrados",
        "Último día": "Últimas 24 horas registradas",
        "Todo el historial": "Todo el historial",
    }
    choices = {
        "Temperatura": ("temperatura_c", "Temperatura del aire (°C)", "#d85036"),
        "Humedad del aire": ("humedad_ambiental_pct", "Humedad del aire (%)", "#3186bb"),
        "Señal del suelo": ("humedad_suelo_adc", "Lectura del sensor (cuentas)", "#4c8755"),
    }
    period_column, metric_column = st.columns([.8, 1.2], gap="small")
    with period_column:
        period_label = st.selectbox("Periodo", list(periods), key="home_trend_period")
    selected = select_period(data, periods[period_label])
    with metric_column:
        choice = st.selectbox("Dato", list(choices), key="home_trend")
    if selected.empty:
        st.info("No hay mediciones con fecha para dibujar una tendencia.")
        return
    column, label, color = choices[choice]
    st.plotly_chart(history_chart(selected, column, label, color), width="stretch", config={"displayModeBar": False}, key="home_trend_chart")
    st.caption("La línea muestra cómo cambiaron las mediciones registradas; no predice por sí sola lo que ocurrirá.")
    st.caption("El periodo se cuenta desde la última medición guardada.")


def render_trends(data: pd.DataFrame):
    st.title("Tendencias")
    st.write("Mira cómo han cambiado las mediciones a lo largo del tiempo.")
    period_column, field_column = st.columns(2)
    with period_column:
        period = st.selectbox("Periodo", list(PERIODS), key="trend_period")
    selected = select_period(data, period)
    choices = {
        "Temperatura": ("temperatura_c", "Temperatura del aire (°C)", "#d85036"),
        "Humedad del aire": ("humedad_ambiental_pct", "Humedad del aire (%)", "#3186bb"),
        "Señal del suelo": ("humedad_suelo_adc", "Lectura del sensor (cuentas)", "#4c8755"),
    }
    with field_column:
        choice = st.selectbox("¿Qué dato quieres ver?", list(choices), key="trend_field")
    if selected.empty:
        st.info("No hay mediciones con fecha en este periodo.")
        return selected
    column, label, color = choices[choice]
    st.plotly_chart(history_chart(selected, column, label, color), width="stretch", config={"displayModeBar": False}, key="trend_history_chart")
    if column == "humedad_suelo_adc":
        soil = summarize_soil(selected)
        phrases = {"drying": "La señal apunta a menos humedad.", "wetting": "La señal apunta a más humedad.", "stable": "La señal del suelo se mantuvo parecida."}
        st.write(phrases[soil["direction"]] if soil["available"] else "Aún no hay suficientes mediciones para resumir el cambio del suelo.")
        st.caption("El sensor entrega una señal digital: el gráfico no representa porcentajes de agua.")
    else:
        changes = summarize_changes(selected)
        if changes["available"]:
            metric = changes[column]
            difference = metric["change"]
            if round(difference, 1):
                verb = "subió" if difference > 0 else "bajó"
                st.write(f"En el último tramo continuo, la temperatura {verb} {decimal_text(abs(difference))} °C." if column == "temperatura_c" else f"En el último tramo continuo, la humedad del aire cambió {decimal_text(abs(difference))} puntos.")
            else:
                st.write("En el último tramo continuo, este dato se mantuvo parecido.")
        else:
            st.write("Todavía no hay suficientes mediciones cercanas para resumir un cambio.")
    st.caption(f"{len(selected)} mediciones · {selected['fecha_hora'].min().strftime('%d/%m/%Y %H:%M')} a {selected['fecha_hora'].max().strftime('%d/%m/%Y %H:%M')} · Hora de Costa Rica")
    return selected


def render_time_of_day(data: pd.DataFrame):
    """Resume promedios por momento del día, dando el mismo peso a cada fecha."""
    valid = data.loc[
        data["apta_ambiente"] & data["fecha_hora"].notna(),
        ["fecha_hora", "temperatura_c", "humedad_ambiental_pct"],
    ].copy()
    if valid.empty:
        st.info("No hay suficientes mediciones ambientales válidas para comparar las horas del día.")
        return

    local_time = valid["fecha_hora"].dt.tz_convert(TIMEZONE)
    valid["dia"] = local_time.dt.date
    valid["momento"] = pd.cut(
        local_time.dt.hour,
        bins=[0, 6, 12, 18, 24],
        labels=["Madrugada · 00–06", "Mañana · 06–12", "Tarde · 12–18", "Noche · 18–24"],
        right=False,
        include_lowest=True,
    )
    daily = valid.groupby(["dia", "momento"], observed=True).agg(
        temperatura_media=("temperatura_c", "mean"),
        humedad_media=("humedad_ambiental_pct", "mean"),
        lecturas=("fecha_hora", "size"),
    ).reset_index()
    summary = daily.groupby("momento", observed=True).agg(
        dias=("dia", "nunique"),
        temperatura=("temperatura_media", "mean"),
        humedad=("humedad_media", "mean"),
        lecturas=("lecturas", "sum"),
    )
    available = summary.loc[summary["dias"] >= 3]
    st.markdown("#### ¿A qué horas suele hacer más calor o humedad? ")
    if available.empty:
        st.info("Aún faltan mediciones en distintos días para comparar momentos del día. Se necesitan datos en cada momento durante al menos 3 días.")
        return

    entries = list(available.iterrows())
    for row_number in range(0, len(entries), 2):
        columns = st.columns(2, gap="small")
        for index, (column, (label, values)) in enumerate(zip(columns, entries[row_number:row_number + 2])):
            card_number = row_number + index
            with column, st.container(key=f"history-time-{card_number}"):
                st.markdown(f"**{label}**")
                st.markdown(f"{decimal_text(values['temperatura'])} °C")
                st.caption("Temperatura promedio")
                st.markdown(f"{decimal_text(values['humedad'])} %")
                st.caption(f"Humedad promedio · {int(values['dias'])} días")
    missing = int(summary["dias"].lt(3).sum())
    if missing:
        st.caption("Algunos momentos del día aún no tienen lecturas suficientes para compararlos.")
    st.caption("Cada día cuenta por igual. Son promedios de las mediciones disponibles en hora de Costa Rica; no son pronósticos.")


def render_history(data: pd.DataFrame, period: str):
    selected = select_period(data, period)
    with st.container(key="panel-history-overview"):
        st.markdown("### La historia de tus mediciones")
        if selected.empty:
            st.info("No hay fechas válidas en este periodo.")
            return selected
        st.caption(f"{len(selected)} lecturas del {selected['fecha_hora'].min().strftime('%d/%m/%Y %H:%M')} al {selected['fecha_hora'].max().strftime('%d/%m/%Y %H:%M')} · Historial registrado, no condiciones actuales.")
    changes, soil = summarize_changes(selected), summarize_soil(selected)
    with st.container(key="panel-history-summary"):
        st.markdown("#### ¿Qué cambió durante el último tramo continuo?")
        if changes["available"]:
            temperature, humidity = changes["temperatura_c"], changes["humedad_ambiental_pct"]
            difference = temperature["change"]
            headline = f"{'Subió' if difference > 0 else 'Bajó'} {decimal_text(abs(difference))} °C" if round(difference, 1) else "La temperatura se mantuvo similar"
            st.markdown(f"**{headline}.** El promedio del aire pasó de {decimal_text(temperature['initial'])} a {decimal_text(temperature['final'])} °C.")
            st.write(f"La humedad del aire pasó de {decimal_text(humidity['initial'])} a {decimal_text(humidity['final'])} %. Estos cambios describen el tramo; no explican por sí solos su causa.")
            st.caption(f"Tramo analizado: {changes['start'].strftime('%d/%m %H:%M')} a {changes['end'].strftime('%d/%m %H:%M')}.")
        else:
            st.info(changes["message"])
        if soil["available"]:
            wording = {"drying": "La señal apunta a menos humedad.", "wetting": "La señal apunta a más humedad.", "stable": "La humedad estimada se mantuvo similar."}
            st.write(wording[soil["direction"]] + f" En el tramo cambió {abs(soil['change_counts']):.0f} cuentas.")
        else:
            st.caption("El último tramo no tiene lecturas suficientes para resumir el cambio de la señal digital del suelo.")
    columns = {
        "Temperatura del aire": ("temperatura_c", "Temperatura (°C)", "#587745"),
        "Humedad del aire": ("humedad_ambiental_pct", "Humedad del aire (%)", "#2c7b85"),
        "Señal del suelo": ("humedad_suelo_adc", "Lectura digital del sensor (cuentas)", "#a76b3d"),
    }
    choice = st.selectbox("¿Qué quieres explorar?", list(columns), key="history_field")
    field, label, color = columns[choice]
    chart_column, hours_column = st.columns([1.35, 1], gap="small")
    with chart_column, st.container(key="panel-history-chart"):
        st.markdown("#### ¿Cómo cambió con el tiempo?")
        st.plotly_chart(history_chart(selected, field, label, color), width="stretch", config={"displayModeBar": False}, key="history_chart")
        st.caption("Los huecos separan interrupciones. En el sensor capacitivo, una señal más alta apunta a menos humedad; la lectura es orientativa.")
    with hours_column, st.container(key="panel-history-hours"):
        render_time_of_day(selected)
    values = selected.loc[selected["apta_ambiente"], field] if field != "humedad_suelo_adc" else selected.loc[selected["problemas"].map(lambda flags: "fecha_cultivo_repetidos" not in flags), field]
    values = values.dropna()
    if len(values) >= 2 and values.nunique() >= 2:
        with st.container(key="panel-history-distribution"):
            st.markdown("#### ¿Qué valores se repitieron más?")
            bins = pd.cut(values.astype(float), bins=min(8, values.nunique()), include_lowest=True, precision=1)
            counts = bins.value_counts(sort=False)
            distribution = pd.DataFrame({"Intervalo": [f"{decimal_text(interval.left)} a {decimal_text(interval.right)}" for interval in counts.index], "Lecturas": counts.values})
            st.bar_chart(distribution.set_index("Intervalo"), color=color, height=200)
            frequent = counts.idxmax()
            st.write(f"El grupo más frecuente estuvo entre {decimal_text(frequent.left)} y {decimal_text(frequent.right)} ({label}). La altura de cada barra indica cuántas lecturas hubo.")
    with st.container(key="panel-history-relation"):
        with st.expander("¿Temperatura y humedad del aire cambiaron juntas?"):
            valid = selected.loc[selected["apta_ambiente"], ["temperatura_c", "humedad_ambiental_pct"]].dropna()
            if len(valid) >= 6 and valid.nunique().min() > 1:
                correlation = float(valid.astype(float).corr().iloc[0, 1])
                if abs(correlation) < .3:
                    st.write("En estas lecturas no aparece una relación lineal clara entre temperatura y humedad del aire.")
                else:
                    st.write("En estas lecturas, cuando la temperatura fue mayor, la humedad del aire tendió a ser " + ("menor." if correlation < 0 else "mayor."))
                st.scatter_chart(valid.rename(columns={"temperatura_c": "Temperatura (°C)", "humedad_ambiental_pct": "Humedad del aire (%)"}), x="Temperatura (°C)", y="Humedad del aire (%)", height=220)
                st.caption("Una relación entre datos no prueba una causa ni predice por sí sola el estado de la planta.")
            else:
                st.info("Faltan lecturas variadas y válidas para describir esta relación.")
    return selected


def render_quality(data: pd.DataFrame, selected: pd.DataFrame, result: CleaningResult, period: str):
    st.markdown("### ¿Qué tan confiables son estas lecturas?")
    problems = int(data["problemas"].map(bool).sum())
    warnings = int((data["advertencias"].map(bool) | data["humedad_suelo_adc"].eq(0).fillna(False)).sum())
    usable = int(data["apta_ambiente"].sum())
    st.write(f"De las {len(data)} lecturas de este cultivo, {usable} permiten analizar el ambiente.")
    if problems:
        st.warning(f"{problems} lecturas tienen datos ausentes, inválidos o ambiguos. No se inventan valores para completarlas.")
    else:
        st.write("No se detectaron errores de formato o valores inválidos en las lecturas de este cultivo.")
    if warnings:
        st.write(f"{warnings} lecturas de suelo alcanzan el máximo de la escala digital; el sensor no distingue valores por encima de ese tope.")
    st.caption("La calidad se resume con todo el historial de este cultivo. Los gráficos omiten valores no utilizables.")
    with st.expander("Consultar registros del periodo"):
        table = data if PERIODS[period] is None else selected
        table = table.sort_values(["fecha_hora", "fila_hoja"], ascending=False, na_position="last")
        view = pd.DataFrame({
            "Fila en la hoja": table["fila_hoja"],
            "Fecha y hora (Costa Rica)": table["fecha_hora"].dt.strftime("%d/%m/%Y %H:%M:%S").fillna("Fecha por revisar"),
            "Temperatura (°C)": table["temperatura_c"],
            "Humedad ambiental (%)": table["humedad_ambiental_pct"],
            "Lectura digital del suelo": table["humedad_suelo_adc"],
            "Calidad": table.apply(issue_text, axis=1),
        })
        st.dataframe(view, hide_index=True, width="stretch")
    with st.expander("Qué representa la lectura del suelo"):
        st.write("El sensor entrega un número digital (cuentas ADC), no un porcentaje de agua. En esta app se muestra su lectura y, para esta entrega, se añade una interpretación orientativa: una señal más alta apunta a suelo más seco y una más baja a suelo más húmedo.")
        st.write("Esa interpretación aún no está calibrada con la tierra y el montaje del proyecto; por eso no debe leerse como una medida exacta de humedad. La app tampoco inventa un porcentaje.")
        st.write("El fabricante DFRobot explica que su modelo SEN0193 necesita referencias de suelo seco y saturado tomadas en el montaje real; la profundidad y el contacto con la tierra afectan la lectura. Los valores de ejemplo son para Arduino Uno y no se trasladan directamente al ESP32. La hoja no confirma que el modelo instalado sea exactamente ese.")
        st.write("Las recomendaciones de calor se muestran solo para tomate y son orientativas. No se extrapolan a otros cultivos ni sustituyen las condiciones reales de cada planta.")
        st.markdown("Fuentes: [ADC en Arduino-ESP32 — Espressif](https://docs.espressif.com/projects/arduino-esp32/en/latest/api/adc.html), [lectura y calibración del SEN0193 — DFRobot](https://wiki.dfrobot.com/sen0193/docs/18036), [tomate — FAO](https://www.fao.org/4/i1746s/i1746s.pdf), [sombra durante calor — Universidad de Minnesota](https://extension.umn.edu/about/our-stories/news/yard-and-garden-news/keep-gardens-thriving-through-the-heat), [poda y riego durante calor — Universidad de Minnesota](https://extension.umn.edu/garden-and-home/yard-and-garden/gardening-in-minnesota/gardening-in-hot-weather).")


@st.fragment(run_every=60)
def dashboard():
    failed = False
    try:
        with st.spinner("Consultando las mediciones…"):
            snapshot = load_snapshot(str(CONFIG), credentials_location(CONFIG))
        st.session_state["last_snapshot"] = snapshot
    except (SheetsError, DataError) as error:
        st.error(f"Detalle de diagnóstico: {type(error).__name__}: {error}")
        failed = True
        snapshot = st.session_state.get("last_snapshot")
        st.error("No pudimos actualizar las mediciones. Vuelve a intentarlo en unos momentos.")
    except Exception as error:
        st.error(f"Detalle de diagnóstico: {type(error).__name__}")
        failed = True
        snapshot = st.session_state.get("last_snapshot")
        st.error("La consulta no se pudo completar. Vuelve a intentarlo en unos momentos.")
    if snapshot is None:
        st.info("Las mediciones aparecerán cuando se complete una consulta a la hoja.")
        return
    result, fetched_at = snapshot
    if failed:
        st.warning("Se conserva la última consulta correcta. La información mostrada no se ha actualizado.")
    if result.data.empty:
        st.info("La hoja no contiene mediciones para mostrar.")
        return
    crops = sorted(set(result.data["cultivo"]) - {""})
    if not crops:
        st.warning("Las mediciones no tienen un cultivo identificado.")
        return
    page_aliases = {"Inicio": "Mi cultivo", "Tendencias": "Historial", "Fuentes y datos": "Calidad de datos"}
    if st.session_state.get("main_page") in page_aliases:
        st.session_state["main_page"] = page_aliases[st.session_state["main_page"]]

    with st.container(key="agrosense-header"):
        title, crop_control, update_status, refresh = st.columns([2.2, 1, 1.3, .72], gap="small", vertical_alignment="center")
        with title:
            st.markdown("# 🌿 AgroSense")
            st.caption("Clima, mediciones y decisiones para tu cultivo")
        with crop_control:
            crop = st.selectbox("Cultivo", crops, key="crop")
        with update_status:
            st.caption("Actualización automática cada minuto")
            st.caption(f"Última actualización · {fetched_at.strftime('%d/%m %H:%M')}")
        with refresh:
            st.button("Actualizar", key="refresh", width="stretch", on_click=refresh_dashboard)
    with st.container(key="top-navigation"):
        page = st.radio(
            "Secciones",
            ["Mi cultivo", "Historial", "Calidad de datos"],
            horizontal=True,
            label_visibility="collapsed",
            key="main_page",
        )

    data = result.data.loc[result.data["cultivo"].eq(crop)].copy()
    now = pd.Timestamp.now(tz=TIMEZONE)
    profile = None
    forecast, weather_error = None, ""
    if page == "Mi cultivo":
        try:
            profile = load_profile(PROFILES, crop)
        except ProfileError as error:
            weather_error = str(error)
        if profile is not None:
            longitude, latitude = profile["ubicacion"]["coordinates"]
            try:
                forecast = load_weather(latitude, longitude)
            except WeatherError as error:
                weather_error = str(error)
        with st.container(key="panel-latest"):
            render_latest(data, now)
        with st.container(key="panel-story"):
            render_what_is_happening(data, now)
        with st.container(key="panel-advice"):
            render_decisions(data, forecast, now, crop)
        trend, weather = st.columns([1.25, 1], gap="small")
        with trend, st.container(key="panel-trends"):
            render_trend_preview(data)
        with weather, st.container(key="panel-weather"):
            render_forecast(forecast, profile, weather_error, now, crop)
        with st.container(key="panel-sources"):
            st.markdown("**De dónde vienen estos datos**")
            sources = st.columns(4)
            for column, title, description in zip(
                sources,
                ("ESP32", "Google Sheets", "Pronóstico", "Orientación"),
                ("Mide el aire y el suelo", "Guarda las mediciones", "Open-Meteo", "Referencias para el cultivo"),
            ):
                with column:
                    st.markdown(f"**{title}**")
                    st.caption(description)
        st.caption("Las estimaciones del suelo son orientativas. Las mediciones se muestran con su fecha para que sepas a qué momento corresponden.")
    elif page == "Historial":
        with st.container(key="panel-history-intro"):
            st.title("Historial")
            st.write("Explora qué se midió, cómo cambió y a qué horas ocurrieron esas lecturas.")
            period_column, _ = st.columns([1, 3])
            with period_column:
                period = st.selectbox("Periodo", list(PERIODS), key="history_period")
        selected = render_history(data, period)
    else:
        with st.container(key="panel-quality-intro"):
            st.title("Calidad de datos")
            st.write("Aquí puedes revisar el origen y la calidad de tus mediciones.")
            period_column, _ = st.columns([1, 3])
            with period_column:
                period = st.selectbox("Periodo", list(PERIODS), key="quality_period")
        selected = select_period(data, period)
        with st.container(key="panel-quality-details"):
            render_quality(data, selected, result, period)
    if page != "Mi cultivo":
        st.caption(f"Google Sheets · Última consulta: {fetched_at.strftime('%d/%m/%Y %H:%M')} · Hora de Costa Rica")


def main():
    st.set_page_config(page_title="AgroSense · Tu cultivo", page_icon="🌱", layout="wide", initial_sidebar_state="collapsed")
    st.html('''<style>
    .block-container {max-width: 1440px; padding-top: .45rem; padding-bottom: 1.25rem;}
    h1,h2,h3 {letter-spacing: -.025em; color:#173c2b;}
    h1 {font-size:2.4rem !important; margin-bottom:.2rem !important;}
    h3 {font-size:1.2rem !important;}
    [data-testid="stAppViewContainer"] {background:#e9eeeb !important;}
    header[data-testid="stHeader"], [data-testid="stDecoration"] {display:none !important;}
    [data-testid="stHorizontalBlock"] {gap:.55rem !important;}
    [data-testid="stVerticalBlock"] {gap:.55rem !important;}
    [data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"] {display:none !important;}
    [class*="st-key-panel-"] {background:#fff !important; border:0 !important; border-radius:18px !important; padding:1rem 1.05rem !important; box-shadow:0 5px 18px rgba(30,55,40,.09) !important;}
    [class*="st-key-panel-history-"] {margin:.35rem 0 !important;}
    [class*="st-key-history-time-"] {height:100%; box-sizing:border-box; background:#fff !important; border:0 !important; border-radius:15px !important; padding:.7rem !important; box-shadow:0 4px 13px rgba(30,55,40,.09) !important;}
    [class*="st-key-history-time-"] p {margin-bottom:.2rem;}
    [class*="st-key-forecast-location"] {background:#f5f8f4 !important; border:0 !important; border-radius:12px !important; padding:.45rem .6rem !important; box-shadow:none !important;}
    [class*="st-key-forecast-location"] p {margin-bottom:.1rem;}
    [class*="st-key-analysis-card-"] {height:100%; box-sizing:border-box; background:#f5f8f4 !important; border:0 !important; border-radius:15px !important; padding:.85rem !important; box-shadow:0 3px 12px rgba(30,55,40,.08) !important;}
    [class*="st-key-analysis-card-"] h4 {font-size:1.08rem !important; margin:.1rem 0 .4rem !important;}
    [class*="st-key-analysis-card-"] [data-testid="stExpander"] {margin-top:.45rem;}
    [class*="st-key-analysis-card-"] p {margin-bottom:.38rem;}
    .analysis-status {display:inline-block; margin:0 0 .55rem; border-radius:999px; padding:.2rem .58rem; font-size:.78rem; font-weight:650;}
    .analysis-status.attention {background:#fff0cf; color:#765000;}
    .analysis-status.calm {background:#e4f1e4; color:#28633b;}
    .analysis-status.neutral {background:#edf0ef; color:#515b56;}
    [data-testid="stMetric"] {background:#fff !important; border:0 !important; border-radius:15px; padding:.45rem .6rem; min-height:78px; box-shadow:0 4px 13px rgba(30,55,40,.09) !important;}
    [data-testid="stMetricLabel"] p {font-size:.88rem; color:#415744;}
    [data-testid="stMetricValue"] {font-size:1.45rem; color:#173c2b;}
    .weather-days {display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:.55rem; margin:.5rem 0;}
    .weather-day {display:flex; flex-direction:column; gap:.4rem; padding:.65rem; border:0; border-radius:14px; background:#fff; color:#293c25; box-shadow:0 4px 13px rgba(30,55,40,.09);}
    .weather-day small {font-size:.78rem; line-height:1.3; color:#4a5a44;}
    .weather-day b {font-size:1rem;}
    .weather-day span {font-size:.9rem;}
    .weather-day .weather-symbol {font-size:1.4rem; color:#3d787e;}
    @media(max-width:700px) {
        [class*="st-key-panel-advice"] [data-testid="stHorizontalBlock"] {flex-direction:column !important; gap:.55rem !important;}
        [class*="st-key-panel-advice"] [data-testid="stColumn"] {width:100% !important; min-width:100% !important; flex:1 1 100% !important;}
        [class*="st-key-analysis-card-"] {min-height:0 !important;}
    }
    @media(max-width:420px) {.weather-days {gap:.35rem;} .weather-day {padding:.45rem;} .weather-day b {font-size:.85rem;}}
    </style>''')
    st.html('''<style>
    .st-key-agrosense-header {
        background:linear-gradient(115deg,#173c2b 0%,#24563e 65%,#32684b 100%) !important;
        border:1px solid #38694f !important;
        border-radius:20px !important;
        padding:1.15rem 1.35rem !important;
        margin: .35rem 0 .65rem !important;
        box-shadow:0 6px 18px rgba(23,60,43,.18) !important;
    }
    .st-key-agrosense-header h1 {color:#fff !important; padding-top:0 !important;}
    .st-key-agrosense-header h1 a, .st-key-agrosense-header h1 svg {color:#d6eadb !important;}
    .st-key-agrosense-header [data-testid="stCaptionContainer"],
    .st-key-agrosense-header [data-testid="stCaptionContainer"] p {color:#e0eee3 !important;}
    .st-key-agrosense-header [data-testid="stWidgetLabel"] p {color:#fff !important; font-weight:600;}
    .st-key-agrosense-header [data-baseweb="select"] > div {background:#f4f8f3 !important; color:#173c2b !important; border-color:#cbdccc !important;}
    .st-key-agrosense-header [data-baseweb="select"] svg {color:#173c2b !important;}
    .st-key-agrosense-header [data-testid="stButton"] button {background:#e4efdf !important; color:#173c2b !important; border:1px solid #d1e4cf !important; border-radius:10px !important; font-weight:600;}
    .st-key-agrosense-header [data-testid="stButton"] button p {color:inherit !important;}
    .st-key-agrosense-header [data-testid="stButton"] button:hover {background:#fff !important; color:#173c2b !important;}
    .st-key-agrosense-header button:focus-visible {outline:2px solid #fff; outline-offset:3px;}
    @media(max-width:700px) {
        .st-key-agrosense-header {padding:1rem !important;}
        .st-key-agrosense-header [data-testid="stHorizontalBlock"] {flex-direction:column !important;}
        .st-key-agrosense-header [data-testid="stColumn"] {width:100% !important; min-width:100% !important; flex:1 1 auto !important;}
        .st-key-agrosense-header h1 {font-size:2rem !important;}
    }
    .st-key-top-navigation {margin:.2rem 0 .85rem; border-bottom:1px solid #d5dfd8;}
    .st-key-top-navigation [data-testid="stRadio"] > div[role="radiogroup"] {gap:.45rem;}
    .st-key-top-navigation [data-testid="stRadio"] div[role="radiogroup"] > label > div:first-child {display:none !important;}
    .st-key-top-navigation [data-testid="stRadio"] label {padding:.5rem 1rem .58rem; margin-bottom:0; border-radius:11px 11px 0 0; border-bottom:3px solid transparent; font-weight:600;}
    .st-key-top-navigation [data-testid="stRadio"] label:has(input:checked) {background:#e5f1e5; border-bottom-color:#1f633e;}
    .st-key-top-navigation [data-testid="stRadio"] label:hover {background:#f0f5ef;}
    </style>''')
    dashboard()


if __name__ == "__main__":
    main()


