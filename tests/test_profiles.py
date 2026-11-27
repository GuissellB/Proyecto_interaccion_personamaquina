"""Persistencia local y selección de ubicación sin modificar datos del usuario."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch

import streamlit as st
from streamlit.testing.v1 import AppTest

from src.data_cleaning import HEADERS, clean_measurements
from src import profiles


class ProfileTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "cultivos.local.json"

    def test_reading_a_missing_file_does_not_create_it(self):
        self.assertIsNone(profiles.load_profile(self.path, "Tomate"))
        self.assertFalse(self.path.exists())

    def test_save_and_reload_geojson_longitude_first(self):
        saved = profiles.save_profile(self.path, "Tomate", "Huerta principal", 9.94, -84.08)
        reloaded = profiles.load_profile(self.path, "Tomate")
        self.assertEqual(reloaded, saved)
        self.assertEqual(reloaded["ubicacion"], {"type": "Point", "coordinates": [-84.08, 9.94]})

    def test_edit_preserves_id_and_other_crop_profiles(self):
        original = profiles.save_profile(self.path, "Tomate", "Parcela A", 9.94, -84.08)
        other = profiles.save_profile(self.path, "Chile", "Parcela B", 10.0, -84.0)
        changed = profiles.save_profile(self.path, "Tomate", "Parcela A nueva", 9.95, -84.09)
        self.assertEqual(changed["id"], original["id"])
        self.assertEqual(profiles.load_profile(self.path, "Chile"), other)

    def test_name_can_be_omitted(self):
        saved = profiles.save_profile(self.path, "Tomate", "", 9.94, -84.08)
        self.assertEqual(saved["nombre"], "Monitoreo de Tomate")
        self.assertEqual(profiles.load_profile(self.path, "Tomate"), saved)

    def test_existing_profile_with_parcela_name_remains_readable(self):
        saved = profiles.save_profile(self.path, "Tomate", "Prueba anterior", 9.94, -84.08)
        document = json.loads(self.path.read_text(encoding="utf-8"))
        legacy = document["cultivos"]["Tomate"]
        legacy["parcela"] = legacy.pop("nombre")
        self.path.write_text(json.dumps(document), encoding="utf-8")
        before = self.path.read_bytes()
        self.assertEqual(profiles.load_profile(self.path, "Tomate")["parcela"], "Prueba anterior")
        self.assertEqual(self.path.read_bytes(), before)
        edited = profiles.save_profile(self.path, "Tomate", "Nuevo nombre", 9.94, -84.08)
        self.assertEqual(edited["id"], saved["id"])
        self.assertEqual(edited["nombre"], "Nuevo nombre")

    def test_invalid_coordinate_values_are_rejected(self):
        for latitude, longitude in ((91, 0), (0, -181), (float("nan"), 0), (0, float("inf")), (True, 1), ("9.9", -84)):
            with self.subTest(latitude=latitude, longitude=longitude), self.assertRaises(profiles.ProfileError):
                profiles.save_profile(self.path, "Tomate", "Parcela", latitude, longitude)
        self.assertFalse(self.path.exists())

    def test_corrupt_or_unknown_format_is_never_overwritten(self):
        for text in ("incompleto", '{"version":2,"cultivos":{}}', '{"version":1,"cultivos":{"Tomate":{}}}'):
            self.path.write_text(text, encoding="utf-8")
            with self.subTest(text=text), self.assertRaises(profiles.ProfileError):
                profiles.save_profile(self.path, "Tomate", "Parcela", 9.9, -84)
            self.assertEqual(self.path.read_text(encoding="utf-8"), text)

    def test_failed_replace_keeps_previous_content_and_cleans_temporary_file(self):
        profiles.save_profile(self.path, "Tomate", "Parcela", 9.9, -84)
        before = self.path.read_bytes()
        with patch("src.profiles.os.replace", side_effect=PermissionError), self.assertRaises(profiles.ProfileError):
            profiles.save_profile(self.path, "Tomate", "Nueva", 10, -85)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_concurrent_local_saves_preserve_every_crop(self):
        with ThreadPoolExecutor(max_workers=3) as executor:
            list(executor.map(lambda number: profiles.save_profile(self.path, f"Cultivo {number}", "Parcela", 9.9, -84), range(6)))
        document = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(len(document["cultivos"]), 6)


class LocationScreenTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "cultivos.local.json"
        self.source = clean_measurements([list(HEADERS), ["2026-11-19", "18:00:00", "Tomate", "24", "73", "3700"]])
        st.cache_data.clear()

    def app_context(self, map_value):
        from contextlib import ExitStack
        stack = ExitStack()
        load, save = profiles.load_profile, profiles.save_profile
        stack.enter_context(patch("src.sheets_client.create_session", return_value=MagicMock()))
        stack.enter_context(patch("src.data_cleaning.read_measurements", return_value=self.source))
        stack.enter_context(patch("streamlit_folium.st_folium", return_value=map_value))
        from src.weather import WeatherError
        stack.enter_context(patch("src.weather.fetch_forecast", side_effect=WeatherError("Pronóstico no disponible en esta prueba.")))
        stack.enter_context(patch("src.profiles.load_profile", side_effect=lambda path, crop: load(self.path, crop)))
        stack.enter_context(patch("src.profiles.save_profile", side_effect=lambda path, crop, name, lat, lon: save(self.path, crop, name, lat, lon)))
        return stack

    def test_no_coordinate_is_assumed_and_save_is_disabled(self):
        with self.app_context({}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=20).run()
        self.assertFalse(app.exception)
        self.assertIsNone(app.number_input(key="location.Tomate.latitude").value)
        self.assertTrue(app.button(key="location.Tomate.save").disabled)
        self.assertFalse(self.path.exists())

    def test_map_click_populates_coordinates_without_saving(self):
        with self.app_context({"last_clicked": {"lat": 9.94, "lng": -84.08}}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=20).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.number_input(key="location.Tomate.latitude").value, 9.94)
        self.assertEqual(app.number_input(key="location.Tomate.longitude").value, -84.08)
        self.assertFalse(self.path.exists())

    def test_explicit_save_persists_and_discard_restores_saved_values(self):
        with self.app_context({}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=20).run()
            app.text_input(key="location.Tomate.name").set_value("Huerta principal")
            app.number_input(key="location.Tomate.latitude").set_value(9.94)
            app.number_input(key="location.Tomate.longitude").set_value(-84.08).run()
            self.assertFalse(self.path.exists())
            app.button(key="location.Tomate.save").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(profiles.load_profile(self.path, "Tomate")["ubicacion"]["coordinates"], [-84.08, 9.94])
            app.button(key="location.Tomate.edit").click().run()
            app.number_input(key="location.Tomate.latitude").set_value(10.0).run()
            app.button(key="location.Tomate.discard").click().run()
            app.button(key="location.Tomate.edit").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.number_input(key="location.Tomate.latitude").value, 9.94)

    def test_location_can_be_saved_without_naming_a_parcel(self):
        with self.app_context({}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=20).run()
            app.number_input(key="location.Tomate.latitude").set_value(9.94)
            app.number_input(key="location.Tomate.longitude").set_value(-84.08).run()
            self.assertFalse(app.button(key="location.Tomate.save").disabled)
            app.button(key="location.Tomate.save").click().run()
        self.assertFalse(app.exception)
        saved = profiles.load_profile(self.path, "Tomate")
        self.assertEqual(saved["nombre"], "Monitoreo de Tomate")
