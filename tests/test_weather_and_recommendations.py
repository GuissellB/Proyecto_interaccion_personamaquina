"""Pronóstico y avisos probados sin red ni ubicaciones reales."""

from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

import pandas as pd
import requests
import streamlit as st
from streamlit.testing.v1 import AppTest

from src.analytics import (
    environment_indicators, summarize_soil, TOMATO_REFERENCE,
    compare_to_reference, range_deviation, reference_comparison_chart,
)
from src.data_cleaning import HEADERS, TIMEZONE, clean_measurements
from src.profiles import ProfileError
from src.recommendations import build_recommendations, build_decisions, interpret_soil
from src.weather import API_URL, DAILY, HOURLY, WeatherError, fetch_forecast, upcoming_hours


NOW = pd.Timestamp("2026-11-26 10:30:00", tz=TIMEZONE)


def payload(day=None):
    day = NOW.normalize() if day is None else day.normalize()
    hours = pd.date_range(day, periods=72, freq="h")
    days = pd.date_range(day, periods=3, freq="D")
    return {
        "timezone": TIMEZONE,
        "hourly": {
            "time": hours.tz_localize(None).strftime("%Y-%m-%dT%H:%M").tolist(),
            "temperature_2m": [25.0] * 72,
            "relative_humidity_2m": [70.0] * 72,
            "precipitation_probability": [10.0] * 72,
            "precipitation": [0.0] * 72,
        },
        "daily": {
            "time": days.strftime("%Y-%m-%d").tolist(),
            "temperature_2m_max": [28.0] * 3,
            "temperature_2m_min": [19.0] * 3,
            "precipitation_sum": [0.0] * 3,
            "precipitation_probability_max": [10.0] * 3,
        },
    }


def forecast(document=None, now=NOW):
    session = Mock(spec=["get"])
    session.get.return_value.status_code = 200
    session.get.return_value.json.return_value = payload(now) if document is None else document
    result = fetch_forecast(9.94, -84.08, session=session)
    result.fetched_at = now
    return result


def measurements(timestamp=None, soil="3700", temperature="24"):
    timestamp = NOW - pd.Timedelta(days=7) if timestamp is None else timestamp
    return clean_measurements([
        list(HEADERS),
        [timestamp.strftime("%Y-%m-%d"), timestamp.strftime("%H:%M:%S"), "Tomate", temperature, "73", soil],
    ]).data


class WeatherTests(TestCase):
    def test_query_fields_units_timezone_and_single_get(self):
        session = Mock(spec=["get"])
        session.get.return_value.status_code = 200
        session.get.return_value.json.return_value = payload()
        result = fetch_forecast(9.94, -84.08, session)
        session.get.assert_called_once()
        args, kwargs = session.get.call_args
        self.assertEqual(args[0], API_URL)
        self.assertEqual(kwargs["params"]["hourly"], ",".join(HOURLY))
        self.assertEqual(kwargs["params"]["daily"], ",".join(DAILY))
        self.assertEqual(kwargs["params"]["timezone"], TIMEZONE)
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(len(result.daily), 3)
        self.assertEqual(str(result.hourly["fecha_hora"].dt.tz), TIMEZONE)
        self.assertEqual(result.daily.iloc[0]["humedad_media_pct"], 70)

    def test_invalid_location_never_sends_request(self):
        session = Mock()
        with self.assertRaises(ProfileError):
            fetch_forecast(91, -84, session)
        session.get.assert_not_called()

    def test_network_and_http_errors_hide_private_details(self):
        session = Mock()
        session.get.side_effect = requests.Timeout("PRIVATE_COORDINATES")
        with self.assertRaises(WeatherError) as caught:
            fetch_forecast(9.94, -84.08, session)
        self.assertNotIn("PRIVATE_COORDINATES", str(caught.exception))
        session.get.side_effect = None
        session.get.return_value.status_code = 429
        session.get.return_value.text = "PRIVATE_COORDINATES"
        with self.assertRaises(WeatherError) as caught:
            fetch_forecast(9.94, -84.08, session)
        self.assertNotIn("PRIVATE_COORDINATES", str(caught.exception))

    def test_bad_lengths_wrong_timezone_and_duplicate_times_are_rejected(self):
        documents = []
        short = payload()
        short["hourly"]["precipitation"] = [0]
        documents.append(short)
        zone = payload()
        zone["timezone"] = "UTC"
        documents.append(zone)
        duplicate = payload()
        duplicate["hourly"]["time"][1] = duplicate["hourly"]["time"][0]
        documents.append(duplicate)
        for document in documents:
            with self.subTest(document=document.get("timezone")), self.assertRaises(WeatherError):
                forecast(document)

    def test_missing_or_invalid_values_remain_missing(self):
        document = payload()
        document["hourly"]["precipitation"][12] = None
        document["hourly"]["precipitation_probability"][12] = 105
        document["daily"]["temperature_2m_max"][0] = 10
        result = forecast(document)
        self.assertTrue(pd.isna(result.hourly.iloc[12]["lluvia_mm"]))
        self.assertTrue(pd.isna(result.hourly.iloc[12]["probabilidad_lluvia_pct"]))
        self.assertTrue(pd.isna(result.daily.iloc[0]["temperatura_min_c"]))

    def test_upcoming_window_excludes_elapsed_hours(self):
        future = upcoming_hours(forecast(), NOW)
        self.assertEqual(len(future), 24)
        self.assertEqual(future.iloc[0]["fecha_hora"], pd.Timestamp("2026-11-26 11:00:00", tz=TIMEZONE))
        self.assertEqual(future.iloc[-1]["fecha_hora"], pd.Timestamp("2026-11-27 10:00:00", tz=TIMEZONE))


class RecommendationTests(TestCase):
    def codes(self, data, prediction, now=NOW):
        return {item.code for item in build_recommendations(data, prediction, now)}

    def test_rain_alert_uses_forecast_and_explains_its_criterion(self):
        document = payload()
        document["hourly"]["precipitation_probability"][12] = 80
        document["hourly"]["precipitation"][12] = 2
        advice = build_recommendations(measurements(), forecast(document), NOW)
        rain = next(item for item in advice if item.code == "rain_expected")
        self.assertIn("Open-Meteo", rain.source)
        self.assertIn("60 %", rain.evidence)
        self.assertIn("aire libre", rain.action)

    def test_rain_in_the_past_does_not_trigger_future_alert(self):
        document = payload()
        document["hourly"]["precipitation_probability"][2] = 100
        document["hourly"]["precipitation"][2] = 25
        codes = self.codes(measurements(), forecast(document))
        self.assertNotIn("rain_expected", codes)
        self.assertIn("little_rain_expected", codes)

    def test_incomplete_rain_data_is_not_interpreted_as_no_rain(self):
        for values in (None, "all_missing"):
            document = payload()
            if values is None:
                document["hourly"]["precipitation"][12] = None
            else:
                document["hourly"]["precipitation"] = [None] * 72
            codes = self.codes(measurements(), forecast(document))
            self.assertNotIn("little_rain_expected", codes)
            self.assertNotIn("rain_expected", codes)
            self.assertIn("warmest_hour", codes)

    def test_old_or_future_fetched_forecast_does_not_produce_active_advice(self):
        for age in (pd.Timedelta(hours=3), -pd.Timedelta(hours=1)):
            prediction = forecast()
            prediction.fetched_at = NOW - age
            self.assertEqual(self.codes(measurements(), prediction), set())

    def test_old_sensor_measurement_never_generates_current_soil_alert(self):
        self.assertNotIn("soil_signal_review", self.codes(measurements(soil="4095"), forecast()))

    def test_recent_maximum_soil_signal_has_no_dry_or_wet_classification(self):
        advice = build_recommendations(measurements(NOW - pd.Timedelta(minutes=2), soil="4095"), None, NOW)
        self.assertEqual(advice[0].code, "soil_signal_review")
        self.assertIn("no permite afirmar", advice[0].explanation)

    def test_invalid_recent_sensor_reading_requests_review(self):
        codes = self.codes(measurements(NOW - pd.Timedelta(minutes=2), temperature="incorrecto"), None)
        self.assertIn("sensor_review", codes)


class DecisionTests(TestCase):
    def test_capacitive_sensor_model_estimates_dry_middle_and_wet_bands(self):
        self.assertEqual(interpret_soil(3700).state, "dry")
        self.assertEqual(interpret_soil(2000).state, "middle")
        self.assertEqual(interpret_soil(1000).state, "wet")
        for value in (0, 4095, -1, 4096, 1.5, pd.NA, float("nan")):
            self.assertEqual(interpret_soil(value).state, "unknown")

    def test_old_sensor_never_suggests_irrigation_or_current_heat(self):
        decisions = build_decisions(measurements(temperature="39"), forecast(), NOW, "Tomate")
        self.assertIn("poca humedad", decisions[0].title.lower())
        self.assertIn("19/11/2026", decisions[0].reason)
        self.assertNotIn("39", decisions[1].reason)
        self.assertEqual(decisions[1].tone, "calm")
        self.assertIn("Aún no hay", decisions[2].title)

    def test_sensor_bands_produce_orientative_irrigation_decisions(self):
        for signal, expected in ((3700, "Poca humedad"), (1000, "Suelo húmedo"), (2000, "Humedad intermedia")):
            with self.subTest(signal=signal):
                items = build_decisions(measurements(NOW, soil=str(signal)), None, NOW, "Tomate")
                self.assertIn(expected.lower(), items[0].title.lower())
                self.assertIn("orientativa", items[0].source.lower())

    def test_forecast_rain_does_not_count_as_water_already_received(self):
        document = payload()
        document["hourly"]["precipitation_probability"][12] = 90
        document["hourly"]["precipitation"][12] = 5
        items = build_decisions(measurements(NOW), forecast(document), NOW, "Tomate")
        self.assertIn("poca humedad", items[0].title.lower())
        self.assertIn("cuentas", items[0].reason)

    def test_invalid_or_ambiguous_soil_does_not_generate_an_irrigation_decision(self):
        for signal in ("incorrecto", "4095", "0"):
            items = build_decisions(measurements(NOW, soil=signal), None, NOW, "Tomate")
            self.assertIn("no se puede estimar", items[0].title.lower())
        duplicate = clean_measurements([list(HEADERS),
            ["2026-11-26", "10:30:00", "Tomate", "24", "73", "3700"],
            ["2026-11-26", "10:30:00", "Tomate", "25", "73", "1000"]]).data
        self.assertIn("no se puede estimar", build_decisions(duplicate, None, NOW, "Tomate")[0].title.lower())

    def test_sensor_soil_can_be_interpreted_when_air_reading_is_invalid(self):
        items = build_decisions(measurements(NOW, temperature="incorrecto"), None, NOW, "Tomate")
        self.assertIn("poca humedad", items[0].title.lower())
        self.assertEqual(items[1].tone, "neutral")

    def test_heat_advice_uses_current_forecast_and_does_not_extrapolate_to_unknown_crop(self):
        document = payload()
        document["hourly"]["temperature_2m"][12] = 37
        prediction = forecast(document)
        tomato = build_decisions(measurements(), prediction, NOW, "Tomate")[1]
        self.assertEqual(tomato.title, "Calor alto para tomate")
        self.assertIn("sombra", tomato.action)
        self.assertIn("37,0", tomato.reason)
        unknown = build_decisions(measurements(), prediction, NOW, "Otro cultivo")[1]
        self.assertEqual(unknown.tone, "neutral")
        prediction.fetched_at = NOW - pd.Timedelta(hours=3)
        self.assertEqual(build_decisions(measurements(), prediction, NOW, "Tomate")[1].tone, "neutral")

    def soil_history(self, start=1500, step=100):
        times = pd.date_range(NOW - pd.Timedelta(minutes=35), periods=8, freq="5min")
        return clean_measurements([list(HEADERS), *[
            [time.strftime("%Y-%m-%d"), time.strftime("%H:%M:%S"), "Tomate", "24", "73", str(start + index * step)]
            for index, time in enumerate(times)]]).data

    def test_soil_trend_uses_inverse_capacitive_direction(self):
        for step, direction in ((100, "drying"), (-100, "wetting"), (0, "stable")):
            summary = summarize_soil(self.soil_history(step=step))
            self.assertTrue(summary["available"])
            self.assertEqual(summary["direction"], direction)
        items = build_decisions(self.soil_history(), forecast(), NOW, "Tomate")
        self.assertIn("humedad del suelo", items[2].question.lower())
        self.assertIn("sequía", items[2].action.lower())

    def test_soil_trend_does_not_bridge_an_interruption_or_use_invalid_latest_value(self):
        data = self.soil_history()
        for last_value in (pd.NA, 4095):
            invalid = data.copy()
            invalid.loc[invalid.index[-1], "humedad_suelo_adc"] = last_value
            self.assertFalse(summarize_soil(invalid)["available"])
        interrupted = data.copy()
        interrupted.loc[interrupted.index[-1], "fecha_hora"] += pd.Timedelta(days=2)
        self.assertFalse(summarize_soil(interrupted)["available"])


class ReferenceComparisonTests(TestCase):
    def test_distance_is_zero_at_both_reference_boundaries(self):
        for value, expected in ((19, -2), (21, 0), (24, 0), (27, 0), (30, 3)):
            self.assertEqual(range_deviation(value, 21, 27), expected)

    def test_comparison_uses_only_future_hours_and_counts_missing_values_honestly(self):
        document = payload()
        document["hourly"]["temperature_2m"][2] = 45
        document["hourly"]["temperature_2m"][12] = 30
        document["hourly"]["temperature_2m"][13] = 19
        document["hourly"]["temperature_2m"][14] = None
        document["hourly"]["relative_humidity_2m"][12] = 85
        comparison = compare_to_reference(measurements(NOW), forecast(document), NOW, "Tomate")
        temperature, humidity = comparison["metrics"]
        self.assertEqual((temperature["forecast_min"], temperature["forecast_max"]), (19, 30))
        self.assertEqual(temperature["hours"], 23)
        self.assertEqual((temperature["below_hours"], temperature["above_hours"]), (1, 1))
        self.assertEqual(temperature["forecast_low_deviation"], -2)
        self.assertEqual(temperature["forecast_high_deviation"], 3)
        self.assertEqual(humidity["forecast_high_deviation"], 10)
        self.assertEqual(humidity["unit"], "puntos porcentuales")

    def test_old_measurement_is_dated_and_distinguished_from_current_forecast(self):
        comparison = compare_to_reference(measurements(temperature="39"), forecast(), NOW, "Tomate")
        self.assertFalse(comparison["sensor_recent"])
        self.assertEqual(comparison["timestamp"], NOW - pd.Timedelta(days=7))
        self.assertEqual(comparison["metrics"][0]["sensor"], 39)
        figure = reference_comparison_chart(comparison)
        sensor = next(trace for trace in figure.data if trace.name == "Última lectura antigua")
        self.assertEqual(sensor.marker.symbol, "circle-open")
        self.assertIn((NOW - pd.Timedelta(days=7)).strftime("%d/%m/%Y"), sensor.hovertemplate)
        self.assertEqual(build_decisions(measurements(temperature="39"), forecast(), NOW, "Tomate")[1].tone, "calm")

    def test_stale_forecast_is_not_plotted_and_missing_values_are_not_zero(self):
        for delta in (pd.Timedelta(hours=3), -pd.Timedelta(hours=1)):
            prediction = forecast()
            prediction.fetched_at = NOW - delta
            result = compare_to_reference(measurements(), prediction, NOW, "Tomate")
            self.assertIsNone(result["metrics"][0]["forecast_min"])
            self.assertIsNone(result["metrics"][1]["forecast_max"])
            self.assertEqual(result["metrics"][0]["hours"], 0)

    def test_ambiguous_invalid_and_future_measurements_are_not_drawn_as_valid_points(self):
        duplicated = clean_measurements([list(HEADERS),
            ["2026-11-26", "10:30:00", "Tomate", "24", "73", "3700"],
            ["2026-11-26", "10:30:00", "Tomate", "25", "73", "1000"]]).data
        for data in (duplicated, measurements(NOW + pd.Timedelta(hours=1))):
            result = compare_to_reference(data, None, NOW, "Tomate")
            self.assertIsNone(result["metrics"][0]["sensor"])
        invalid = compare_to_reference(measurements(NOW, temperature="incorrecto"), None, NOW, "Tomate")
        self.assertIsNone(invalid["metrics"][0]["sensor"])

    def test_comparison_chart_contains_only_measured_air_variables(self):
        for signal in ("0", "4095", "incorrecto"):
            result = compare_to_reference(measurements(NOW, soil=signal), forecast(), NOW, "Tomate")
            figure = reference_comparison_chart(result)
            self.assertFalse(any("Suelo" in annotation.text for annotation in figure.layout.annotations))

    def test_chart_and_decisions_share_heat_threshold_and_separate_reference_from_alert(self):
        import src.recommendations as recommendations
        self.assertIs(recommendations.TOMATO_REFERENCE, TOMATO_REFERENCE)
        result = compare_to_reference(measurements(NOW), forecast(), NOW, "Tomate")
        figure = reference_comparison_chart(result)
        self.assertTrue(any(shape.x0 == 21 and shape.x1 == 27 and shape.xref == "x" for shape in figure.layout.shapes))
        self.assertTrue(any(shape.x0 == 65 and shape.x1 == 75 and shape.xref == "x2" for shape in figure.layout.shapes))
        self.assertTrue(any(shape.x0 == shape.x1 == TOMATO_REFERENCE.heat_alert for shape in figure.layout.shapes))
        self.assertEqual(len([shape for shape in figure.layout.shapes if shape.xref == "x3"]), 0)
        self.assertTrue(all(shape.layer == "below" for shape in figure.layout.shapes if shape.type == "rect"))
        for temperature, tone in ((28, "calm"), (35, "attention")):
            item = build_decisions(measurements(NOW, temperature=str(temperature)), None, NOW, "Tomate")[1]
            self.assertEqual(item.tone, tone)

    def test_no_tomato_reference_is_applied_to_another_crop(self):
        self.assertFalse(compare_to_reference(measurements(NOW), forecast(), NOW, "Chile")["available"])


class IndicatorTests(TestCase):
    def test_indicators_use_valid_environmental_rows(self):
        result = clean_measurements([
            list(HEADERS),
            ["2026-11-19", "18:00:00", "Tomate", "24", "70", "incorrecto"],
            ["2026-11-19", "18:01:00", "Tomate", "26", "80", "3700"],
            ["2026-11-19", "18:02:00", "Tomate", "incorrecto", "75", "3700"],
        ])
        result = environment_indicators(result.data)
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["temperature_mean"], 25)
        self.assertEqual(result["humidity_mean"], 75)

    def test_no_valid_data_does_not_fabricate_an_indicator(self):
        data = measurements(temperature="incorrecto")
        self.assertFalse(environment_indicators(data)["available"])


class ForecastScreenTests(TestCase):
    def setUp(self):
        st.cache_data.clear()

    def test_forecast_and_suggestions_are_visible_with_saved_location(self):
        current = pd.Timestamp.now(tz=TIMEZONE)
        prediction = forecast(now=current)
        source = clean_measurements([list(HEADERS), ["2026-11-19", "18:00:00", "Tomate", "24", "73", "3700"]])
        profile = {"nombre": "Prueba", "ubicacion": {"type": "Point", "coordinates": [-84.08, 9.94]}}
        with patch("src.sheets_client.create_session", return_value=MagicMock()), patch(
            "src.data_cleaning.read_measurements", return_value=source
        ), patch("src.profiles.load_profile", return_value=profile), patch(
            "src.weather.fetch_forecast", return_value=prediction
        ), patch("streamlit_folium.st_folium", return_value={}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=20).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertTrue(any("El tiempo que viene" in item.value for item in app.markdown))
        self.assertTrue(any("Qué significa para tu cultivo" in item.value for item in app.markdown))
        self.assertTrue(any("La historia de tus mediciones" in item.value for item in app.markdown))
        self.assertTrue(any("¿Qué tan cerca estamos de la guía para tomate?" in item.value for item in app.markdown))
        self.assertEqual(len(app.tabs[0].get("plotly_chart")), 1)

    def test_forecast_failure_preserves_sensor_screen(self):
        source = clean_measurements([list(HEADERS), ["2026-11-19", "18:00:00", "Tomate", "24", "73", "3700"]])
        profile = {"nombre": "Prueba", "ubicacion": {"type": "Point", "coordinates": [-84.08, 9.94]}}
        with patch("src.sheets_client.create_session", return_value=MagicMock()), patch(
            "src.data_cleaning.read_measurements", return_value=source
        ), patch("src.profiles.load_profile", return_value=profile), patch(
            "src.weather.fetch_forecast", side_effect=WeatherError("Pronóstico temporalmente no disponible.")
        ), patch("streamlit_folium.st_folium", return_value={}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=20).run()
        self.assertFalse(app.exception)
        self.assertTrue(any(item.value == "**Temperatura:** 24,0 °C" for item in app.markdown))
        self.assertTrue(any("temporalmente" in item.value for item in app.warning))
