"""Comprobaciones de la pantalla sin Google ni credenciales reales."""

from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, patch

import pandas as pd
import streamlit as st
from streamlit.testing.v1 import AppTest

from src.analytics import (
    aggregate_environment, freshness, history_chart, latest_reading, select_period, summarize_changes,
)
from src.data_cleaning import HEADERS, clean_measurements
from src.sheets_client import SheetsError, create_session


ROOT = Path(__file__).resolve().parents[1]


def sample(*extra):
    return clean_measurements([
        list(HEADERS),
        ["2026-11-17", "17:10:21", "Tomate", "24,6", "73", "4095"],
        ["2026-11-19", "19:35:56", "Tomate", "24,2", "72", "3700"],
        ["2026-11-19", "19:36:56", "Tomate", "24,4", "73", "3748"],
        *extra,
    ])


def continuous_sample():
    return clean_measurements([
        list(HEADERS),
        *[["2026-11-19", f"18:{index * 5:02d}:00", "Tomate", str(20 + index), str(50 + index), "3700"] for index in range(12)],
    ])


def records_table(app):
    return next(table.value for table in app.dataframe if "Fila en la hoja" in table.value.columns)


def screen_text(app):
    return " ".join(element.value for kind in ("markdown", "caption", "info", "warning", "error") for element in getattr(app, kind))


def temperature_text(app):
    return next(item.value for item in app.markdown if item.value.startswith("**Temperatura:**"))


class AnalyticsTests(TestCase):
    def test_change_summary_compares_first_and_last_thirds(self):
        result = summarize_changes(continuous_sample().data)
        self.assertTrue(result["available"])
        self.assertEqual(result["comparison_count"], 4)
        self.assertEqual(result["temperatura_c"]["initial"], 21.5)
        self.assertEqual(result["temperatura_c"]["final"], 29.5)
        self.assertEqual(result["humedad_ambiental_pct"]["change"], 8.0)

    def test_summary_does_not_compare_separate_recording_sessions(self):
        initial = continuous_sample().original[list(HEADERS)].values.tolist()
        result = clean_measurements([list(HEADERS), *initial, ["2026-11-21", "18:00:00", "Tomate", "10", "30", "3700"]])
        self.assertFalse(summarize_changes(result.data)["available"])

    def test_summary_does_not_use_previous_good_values_when_last_is_invalid(self):
        rows = continuous_sample().original[list(HEADERS)].values.tolist()
        rows[-1][3] = "incorrecto"
        result = clean_measurements([list(HEADERS), *rows])
        self.assertFalse(summarize_changes(result.data)["available"])

    def test_hourly_and_daily_averages_do_not_fill_unobserved_periods(self):
        data = sample().data
        hourly = aggregate_environment(data, "h")
        daily = aggregate_environment(data, "D")
        self.assertEqual(len(hourly), 2)
        self.assertEqual(len(daily), 2)
        self.assertEqual(list(daily["mediciones"]), [1, 2])
        self.assertAlmostEqual(float(daily.iloc[-1]["temperatura_media_c"]), 24.3)
        self.assertNotIn(18, daily["periodo"].dt.day.values)

    def test_aggregates_exclude_invalid_environment_and_preserve_soil_independence(self):
        result = clean_measurements([
            list(HEADERS),
            ["2026-11-19", "18:00:00", "Tomate", "24", "73", "incorrecto"],
            ["2026-11-19", "18:01:00", "Tomate", "incorrecto", "73", "3700"],
        ])
        grouped = aggregate_environment(result.data, "h")
        self.assertEqual(grouped.iloc[0]["mediciones"], 1)
        self.assertEqual(grouped.iloc[0]["temperatura_media_c"], 24)

    def test_period_is_anchored_to_latest_record_instead_of_today(self):
        data = sample().data
        self.assertEqual(len(select_period(data, "Todo el historial")), 3)
        self.assertEqual(len(select_period(data, "Últimas 24 horas registradas")), 2)

    def test_latest_conflict_never_picks_one_of_two_readings(self):
        data = sample(["2026-11-19", "19:36:56", "Tomate", "30", "73", "3748"]).data
        timestamp, row = latest_reading(data)
        self.assertEqual(timestamp.hour, 19)
        self.assertIsNone(row)

    def test_fresh_old_and_future_readings_are_distinguished(self):
        now = pd.Timestamp("2026-11-26 12:00:00", tz="America/Costa_Rica")
        self.assertEqual(freshness(now - pd.Timedelta(minutes=2), now)[0], "Lectura reciente")
        self.assertEqual(freshness(now - pd.Timedelta(minutes=5, seconds=1), now)[0], "Sin mediciones recientes")
        self.assertEqual(freshness(now - pd.Timedelta(days=7), now)[0], "Sin mediciones recientes")
        self.assertEqual(freshness(now + pd.Timedelta(hours=1), now)[0], "Hora por revisar")

    def test_chart_does_not_connect_two_days_without_readings(self):
        chart = history_chart(sample().data, "temperatura_c", "Temperatura", "#52733f")
        self.assertEqual(len(chart.data), 2)
        self.assertEqual([len(trace.x) for trace in chart.data], [1, 2])
        local_time = pd.Timestamp(chart.data[0].x[0])
        self.assertEqual(local_time.hour, 17)
        self.assertIsNone(local_time.tzinfo)

    def test_explicit_credential_path_takes_precedence_over_environment(self):
        with patch("src.sheets_client.service_account.Credentials.from_service_account_file") as loader, patch(
            "src.sheets_client.AuthorizedSession"
        ):
            create_session("chosen-local-key.json")
        self.assertEqual(loader.call_args.args[0], "chosen-local-key.json")
        self.assertEqual(loader.call_args.kwargs["scopes"], (
            "https://www.googleapis.com/auth/spreadsheets.readonly",
        ))


class DashboardTests(TestCase):
    def setUp(self):
        st.cache_data.clear()

    def run_app(self, result=None, error=None):
        with patch("src.sheets_client.create_session", return_value=MagicMock()), patch(
            "src.data_cleaning.read_measurements", return_value=result if result is not None else sample(), side_effect=error
        ):
            app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
        self.assertFalse(app.exception, list(app.exception))
        return app

    def test_displays_latest_readings_and_keeps_raw_soil_signal_in_records(self):
        app = self.run_app()
        self.assertEqual(temperature_text(app), "**Temperatura:** 24,4 °C")
        self.assertIn("**Humedad del aire:** 73 %", screen_text(app))
        self.assertEqual(records_table(app).iloc[0]["Lectura digital del suelo"], 3748)
        self.assertIn("**Humedad del suelo estimada:** Poca humedad", screen_text(app))
        self.assertIn("3748 cuentas digitales", screen_text(app))
        self.assertIn("no es un porcentaje de agua", screen_text(app))
        self.assertIn("1 lecturas de suelo alcanzan", screen_text(app))
        self.assertIn("Fecha y hora (Costa Rica)", records_table(app).columns)

    def test_product_sections_and_explanation_are_rendered(self):
        app = self.run_app(continuous_sample())
        labels = [tab.label for tab in app.tabs]
        for label in ("Mi cultivo", "Historial", "Calidad de datos"):
            self.assertIn(label, labels)
        self.assertTrue(any("La historia de tus mediciones" in item.value for item in app.markdown))
        self.assertTrue(any("Subió 8,0 °C" in item.value for item in app.markdown))

    def test_period_filter_changes_chart_and_table_without_hiding_latest_record(self):
        with patch("src.sheets_client.create_session", return_value=MagicMock()), patch(
            "src.data_cleaning.read_measurements", return_value=sample()
        ) as read:
            app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
            app.selectbox(key="period").set_value("Últimas 24 horas registradas").run()
        self.assertFalse(app.exception)
        self.assertEqual(len(records_table(app)), 2)
        self.assertEqual(temperature_text(app), "**Temperatura:** 24,4 °C")
        read.assert_called_once()

    def test_first_connection_failure_does_not_show_private_error(self):
        app = self.run_app(error=SheetsError("PRIVATE_SECRET"))
        self.assertTrue(app.error)
        self.assertFalse(app.metric)
        self.assertNotIn("PRIVATE_SECRET", " ".join(element.value for element in app.error))

    def test_refresh_failure_retains_snapshot_and_marks_it_as_not_updated(self):
        with patch("src.sheets_client.create_session", return_value=MagicMock()), patch(
            "src.data_cleaning.read_measurements", side_effect=[sample(), SheetsError("PRIVATE_SECRET")]
        ):
            app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
            app.button[0].click().run()
        self.assertFalse(app.exception)
        self.assertEqual(temperature_text(app), "**Temperatura:** 24,4 °C")
        self.assertTrue(any("no se ha actualizado" in element.value for element in app.warning))

    def test_invalid_last_temperature_is_not_replaced_with_an_older_value(self):
        result = sample(["2026-11-19", "19:37:56", "Tomate", "incorrecto", "73", "3748"])
        app = self.run_app(result)
        self.assertEqual(temperature_text(app), "**Temperatura:** —")
        self.assertTrue(any("requiere revisión" in element.value for element in app.warning))

    def test_empty_source_is_explained(self):
        app = self.run_app(clean_measurements([list(HEADERS)]))
        self.assertTrue(any("no contiene mediciones" in element.value for element in app.info))

    def test_all_invalid_dates_remain_visible_in_the_table(self):
        result = clean_measurements([list(HEADERS), ["fecha incorrecta", "19:37:56", "Tomate", "24", "73", "3748"]])
        app = self.run_app(result)
        self.assertEqual(temperature_text(app), "**Temperatura:** —")
        self.assertEqual(records_table(app).iloc[0]["Fecha y hora (Costa Rica)"], "Fecha por revisar")
