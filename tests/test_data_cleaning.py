"""Casos de calidad que no deben producir datos inventados ni perder trazabilidad."""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

import pandas as pd

from src import data_cleaning as cleaning
from src.sheets_client import SheetsConfig


def measurement(date="2026-11-19", time="18:00:00", crop="Tomate", temp="24,6", humidity="73", soil="3700"):
    return [date, time, crop, temp, humidity, soil]


class CleaningTests(TestCase):
    def clean(self, *rows, **kwargs):
        return cleaning.clean_measurements([list(cleaning.HEADERS), *rows], **kwargs)

    def test_decimal_timezone_order_and_input_preserved(self):
        values = [list(cleaning.HEADERS), measurement(time="19:00:00"), measurement(time="18:00:00", temp="23.5")]
        before = deepcopy(values)
        result = cleaning.clean_measurements(values)
        self.assertEqual(values, before)
        self.assertEqual(result.original.iloc[0]["Temperatura (°C)"], "24,6")
        self.assertEqual(list(result.data["fila_hoja"]), [3, 2])
        first = result.data.iloc[0]
        self.assertEqual(first["temperatura_c"], 23.5)
        self.assertEqual(first["fecha_hora"].isoformat(), "2026-11-19T18:00:00-06:00")
        self.assertEqual(str(result.data["fecha_hora"].dt.tz), "America/Costa_Rica")
        self.assertTrue(result.data["apta_ambiente"].all())

    def test_blank_rows_and_exact_duplicates_keep_originals_and_sheet_rows(self):
        result = self.clean(measurement(), [], measurement(), measurement(time="18:01:00"))
        self.assertEqual(len(result.original), 4)
        self.assertEqual(list(result.data["fila_hoja"]), [2, 5])
        self.assertEqual(result.summary["filas_vacias_excluidas"], 1)
        self.assertEqual(result.summary["duplicados_exactos_excluidos"], 1)

    def test_same_values_at_different_times_are_not_duplicates(self):
        result = self.clean(measurement(), measurement(time="18:01:00"))
        self.assertEqual(len(result.data), 2)
        self.assertEqual(result.summary["duplicados_exactos_excluidos"], 0)

    def test_incomplete_rows_remain_flagged(self):
        result = self.clean(measurement()[:4])
        row = result.data.iloc[0]
        self.assertTrue(pd.isna(row["humedad_ambiental_pct"]))
        self.assertIn("humedad_ambiental_pct_ausente_o_invalido", row["problemas"])
        self.assertFalse(row["apta_ambiente"])

    def test_invalid_dates_are_not_guessed_or_discarded(self):
        for date, time in (
            ("19/11/2026", "18:00:00"), ("2026-02-30", "18:00:00"),
            ("2026-11-19", "25:00:00"), ("2026-11-19", "18:60:00"),
            ("2026-11-19", "18:00:60"),
        ):
            with self.subTest(date=date, time=time):
                result = self.clean(measurement(date=date, time=time))
                self.assertEqual(len(result.data), 1)
                self.assertTrue(pd.isna(result.data.iloc[0]["fecha_hora"]))
                self.assertIn("fecha_hora_invalida", result.data.iloc[0]["problemas"])

    def test_invalid_numbers_are_never_zero_or_interpolated(self):
        for bad in ("", "NaN", "inf", "1.234,5", "24 °C", "--", "1e309"):
            with self.subTest(bad=bad):
                row = self.clean(measurement(temp=bad)).data.iloc[0]
                self.assertTrue(pd.isna(row["temperatura_c"]))
                self.assertFalse(row["apta_ambiente"])

    def test_humidity_domain_boundaries_and_invalid_values(self):
        for value, valid in (("0", True), ("100", True), ("101", False), ("-1", False)):
            with self.subTest(value=value):
                row = self.clean(measurement(humidity=value)).data.iloc[0]
                self.assertEqual(bool(row["apta_ambiente"]), valid)
                self.assertEqual(pd.isna(row["humedad_ambiental_pct"]), not valid)

    def test_soil_out_of_range_or_fractional_does_not_hide_environment(self):
        for value in ("-1", "4096", "3700,5", ""):
            with self.subTest(value=value):
                row = self.clean(measurement(soil=value)).data.iloc[0]
                self.assertTrue(pd.isna(row["humedad_suelo_adc"]))
                self.assertTrue(row["apta_ambiente"])
                self.assertTrue(row["problemas"])

    def test_adc_maximum_is_warning_not_moisture_or_invalid_environment(self):
        result = self.clean(measurement(soil="4095"))
        row = result.data.iloc[0]
        self.assertEqual(row["humedad_suelo_adc"], 4095)
        self.assertEqual(row["advertencias"], ("suelo_adc_en_maximo",))
        self.assertFalse(row["problemas"])
        self.assertTrue(row["apta_ambiente"])
        self.assertTrue(result.summary["suelo_pendiente_calibracion"])
        self.assertNotIn("humedad_suelo_pct", result.data.columns)

    def test_adc_resolution_is_configurable(self):
        row = self.clean(measurement(soil="1024"), adc_max=1023).data.iloc[0]
        self.assertTrue(pd.isna(row["humedad_suelo_adc"]))

    def test_repeated_instant_and_crop_requires_review_and_keeps_both_rows(self):
        result = self.clean(measurement(), measurement(crop=" tomate ", temp="25"))
        self.assertEqual(len(result.data), 2)
        self.assertEqual(result.summary["problemas_por_tipo"]["fecha_cultivo_repetidos"], 2)
        self.assertFalse(result.data["apta_ambiente"].any())

    def test_different_crops_at_same_time_are_not_conflicts(self):
        result = self.clean(measurement(), measurement(crop="Chile"))
        self.assertTrue(result.data["apta_ambiente"].all())

    def test_missing_crop_is_flagged(self):
        self.assertIn("cultivo_vacio", self.clean(measurement(crop=" ")).data.iloc[0]["problemas"])

    def test_empty_history_with_header_has_consistent_types(self):
        result = self.clean()
        self.assertTrue(result.data.empty)
        self.assertEqual(result.summary["filas_preparadas"], 0)
        self.assertIsNone(result.summary["hasta"])
        self.assertEqual(str(result.data["fecha_hora"].dt.tz), "America/Costa_Rica")

    def test_unknown_schema_is_rejected(self):
        for values in ([], [["Fecha"]], [list(reversed(cleaning.HEADERS))], [list(cleaning.HEADERS), measurement() + ["extra"]]):
            with self.subTest(values=values), self.assertRaises(cleaning.DataError):
                cleaning.clean_measurements(values)

    def test_history_reads_full_six_columns_without_changing_sample_config(self):
        config = SheetsConfig("id", "mediciones", "A1:F21")
        session = Mock()
        with patch.object(cleaning, "read_values", return_value=[list(cleaning.HEADERS), measurement()]) as read:
            result = cleaning.read_measurements(config, session)
        self.assertEqual(read.call_args.args[0].cells, "A:F")
        self.assertIs(read.call_args.args[1], session)
        self.assertEqual(config.cells, "A1:F21")
        self.assertEqual(len(result.data), 1)
