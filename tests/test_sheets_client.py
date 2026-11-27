"""Pruebas sin red, sin credenciales reales y sin acceso a la hoja."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

from src import sheets_client as sheets


class SheetsTests(unittest.TestCase):
    def setUp(self):
        self.config = sheets.SheetsConfig("id_de_prueba", "Mediciones d'ESP32", "A1:F21")

    def session(self, status=200, payload=None):
        session = Mock(spec=["get"])
        session.get.return_value.status_code = status
        session.get.return_value.json.return_value = payload if payload is not None else {}
        return session

    def test_get_only_preserves_original_values(self):
        values = [["Fecha", "Temperatura"], ["19/11/2026", "24,6"], ["", ""]]
        session = self.session(payload={"values": values})
        self.assertEqual(sheets.read_values(self.config, session), values)
        args, kwargs = session.get.call_args
        session.get.assert_called_once()
        self.assertIn("%27Mediciones%20d%27%27ESP32%27%21A1%3AF21", args[0])
        self.assertEqual(kwargs["params"]["valueRenderOption"], "FORMATTED_VALUE")
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["timeout"], (5, 20))

    def test_http_errors_do_not_expose_response_body(self):
        for status in (400, 401, 403, 404, 429, 500, 302):
            with self.subTest(status=status):
                session = self.session(status)
                session.get.return_value.text = "PRIVATE_SECRET"
                with self.assertRaises(sheets.SheetsError) as caught:
                    sheets.read_values(self.config, session)
                self.assertNotIn("PRIVATE_SECRET", str(caught.exception))

    def test_network_error_is_redacted(self):
        session = self.session()
        session.get.side_effect = requests.Timeout("PRIVATE_SECRET")
        with self.assertRaises(sheets.SheetsError) as caught:
            sheets.read_values(self.config, session)
        self.assertNotIn("PRIVATE_SECRET", str(caught.exception))

    def test_empty_range(self):
        self.assertEqual(sheets.read_values(self.config, self.session()), [])

    def test_bad_payload_is_rejected(self):
        for payload in ([], {"values": "wrong"}, {"values": [[42]]}):
            with self.subTest(payload=payload), self.assertRaises(sheets.SheetsError):
                sheets.read_values(self.config, self.session(payload=payload))

    def test_non_json_is_redacted(self):
        session = self.session()
        session.get.return_value.json.side_effect = ValueError("PRIVATE_SECRET")
        with self.assertRaises(sheets.SheetsError) as caught:
            sheets.read_values(self.config, session)
        self.assertNotIn("PRIVATE_SECRET", str(caught.exception))

    def test_configuration_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "sheets.toml"
            config_path.write_text(
                '[sheets]\nspreadsheet_id="id_prueba"\nworksheet="Mediciones"\ncells="A1:F21"\n',
                encoding="utf-8",
            )
            self.assertEqual(sheets.load_config(config_path).cells, "A1:F21")
            for text in (
                '[sheets]\nspreadsheet_id="REEMPLAZAR_ID"\nworksheet="Datos"\ncells="A1:F21"',
                '[sheets]\nspreadsheet_id="id"\nworksheet="Datos"\ncells="A:F"',
                '[sheets]\nspreadsheet_id=5\nworksheet="Datos"\ncells="A1:F21"',
                'invalid toml',
            ):
                config_path.write_text(text, encoding="utf-8")
                with self.subTest(text=text), self.assertRaises(sheets.SheetsError):
                    sheets.load_config(config_path)

    def test_missing_key_fails_without_loading_credentials(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(
            sheets.service_account.Credentials, "from_service_account_file"
        ) as loader:
            with self.assertRaises(sheets.SheetsError):
                sheets.create_session()
            loader.assert_not_called()

    def test_scope_is_only_spreadsheets_readonly(self):
        with patch.dict(os.environ, {"GOOGLE_APPLICATION_CREDENTIALS": "local-key.json"}), patch.object(
            sheets.service_account.Credentials, "from_service_account_file"
        ) as loader, patch.object(sheets, "AuthorizedSession"):
            sheets.create_session()
            self.assertEqual(loader.call_args.kwargs["scopes"], (
                "https://www.googleapis.com/auth/spreadsheets.readonly",
            ))

    def test_config_check_does_not_authenticate(self):
        with patch.object(sheets, "load_config", return_value=self.config), patch.object(
            sheets, "create_session"
        ) as auth, redirect_stdout(StringIO()):
            self.assertEqual(sheets.main(["--check-config"]), 0)
            auth.assert_not_called()

    def test_preview_is_opt_in(self):
        for args, visible in (([], False), (["--preview"], True)):
            with self.subTest(args=args), patch.object(
                sheets, "load_config", return_value=self.config
            ), patch.object(sheets, "create_session"), patch.object(
                sheets, "read_values", return_value=[["Fecha"], ["PRIVATE_MEASUREMENT"]]
            ), redirect_stdout(StringIO()) as output:
                self.assertEqual(sheets.main(args), 0)
                self.assertEqual("PRIVATE_MEASUREMENT" in output.getvalue(), visible)

    def test_empty_data_is_not_reported_as_complete(self):
        with patch.object(sheets, "load_config", return_value=self.config), patch.object(
            sheets, "create_session"
        ), patch.object(sheets, "read_values", return_value=[]), redirect_stderr(StringIO()):
            self.assertEqual(sheets.main([]), 1)


if __name__ == "__main__":
    unittest.main()
