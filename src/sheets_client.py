"""Lector privado de Sheets. Ejecutar: python -m src.sheets_client --help."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sys
import tomllib
from urllib.parse import quote

import requests
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account


READONLY_SCOPES = ("https://www.googleapis.com/auth/spreadsheets.readonly",)


class SheetsError(Exception):
    """Error con mensaje seguro para mostrar, sin claves ni respuestas privadas."""


@dataclass(frozen=True)
class SheetsConfig:
    spreadsheet_id: str
    worksheet: str
    cells: str

    @property
    def a1_range(self) -> str:
        # Las comillas permiten espacios y apóstrofos en nombres de pestañas.
        title = self.worksheet.replace("'", "''")
        return f"'{title}'!{self.cells}"


def load_config(path: Path) -> SheetsConfig:
    try:
        with path.open("rb") as stream:
            section = tomllib.load(stream)["sheets"]
        config = SheetsConfig(**{key: section[key] for key in (
            "spreadsheet_id", "worksheet", "cells"
        )})
    except (OSError, ValueError, KeyError, TypeError):
        raise SheetsError(
            "Revisa el archivo TOML local: necesita [sheets], spreadsheet_id, worksheet y cells."
        ) from None
    if not all(isinstance(value, str) and value.strip() for value in (
        config.spreadsheet_id, config.worksheet, config.cells
    )):
        raise SheetsError("Los tres campos de configuración deben ser textos no vacíos.")
    if "REEMPLAZAR" in config.spreadsheet_id or "REEMPLAZAR" in config.worksheet:
        raise SheetsError("Completa el ID de la hoja y el nombre real de la pestaña en el TOML local.")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", config.spreadsheet_id):
        raise SheetsError("Usa solo el ID de Google Sheets, no el enlace completo.")
    if not re.fullmatch(r"[A-Z]+[1-9][0-9]*:[A-Z]+[1-9][0-9]*", config.cells):
        raise SheetsError("Usa un rango acotado como A1:F21 en el campo cells.")
    return config


def create_session(credentials_path: str | Path | None = None) -> AuthorizedSession:
    """La clave se obtiene únicamente de una ruta local, nunca del repositorio."""
    key_path = str(credentials_path) if credentials_path else os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
    if not key_path:
        raise SheetsError(
            "Falta GOOGLE_APPLICATION_CREDENTIALS: configúrala en tu equipo con la ruta de la clave local."
        )
    try:
        credentials = service_account.Credentials.from_service_account_file(
            str(Path(key_path).expanduser()), scopes=READONLY_SCOPES
        )
    except (OSError, ValueError, GoogleAuthError):
        raise SheetsError("No se pudo cargar la clave local de la cuenta de servicio.") from None
    # Los tiempos de espera también acotan la renovación del token de acceso.
    return AuthorizedSession(credentials, refresh_timeout=20)


def read_values(config: SheetsConfig, session: AuthorizedSession) -> list[list[str]]:
    """Una sola consulta GET a un rango; conserva textos, fechas y comas decimales."""
    endpoint = (
        "https://sheets.googleapis.com/v4/spreadsheets/"
        f"{quote(config.spreadsheet_id, safe='')}/values/"
        f"{quote(config.a1_range, safe='')}"
    )
    try:
        response = session.get(
            endpoint,
            params={"majorDimension": "ROWS", "valueRenderOption": "FORMATTED_VALUE"},
            timeout=(5, 20),
            allow_redirects=False,
        )
    except (requests.RequestException, GoogleAuthError):
        raise SheetsError("No se pudo conectar o autenticar. Revisa red, reloj y clave local.") from None

    messages = {
        400: "Revisa el nombre de la pestaña y el rango configurado.",
        401: "La autenticación fue rechazada; revisa la clave de la cuenta lectora.",
        403: "Revisa que Sheets API esté habilitada y la cuenta lectora tenga acceso como Lector.",
        404: "Revisa el ID de la hoja y si la compartiste con la cuenta lectora.",
        429: "Google limitó temporalmente las consultas. Espera antes de reintentar.",
    }
    if response.status_code != 200:
        raise SheetsError(messages.get(
            response.status_code, "Google no pudo completar la lectura; inténtalo más tarde."
        ))
    try:
        values = response.json().get("values", [])
    except (ValueError, AttributeError):
        raise SheetsError("Google devolvió una respuesta inesperada.") from None
    if not isinstance(values, list) or any(
        not isinstance(row, list) or any(not isinstance(cell, str) for cell in row)
        for row in values
    ):
        raise SheetsError("Google devolvió un formato de celdas inesperado.")
    return values


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verificar lectura privada de Google Sheets.")
    parser.add_argument("--config", type=Path, default=Path("config/sheets.local.toml"))
    parser.add_argument("--check-config", action="store_true", help="Validar sin acceder a Google ni cargar claves.")
    parser.add_argument("--preview", action="store_true", help="Mostrar encabezado y hasta 3 filas en la terminal local.")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        if args.check_config:
            print("Configuración válida. No se cargaron credenciales ni se consultó Google.")
            return 0
        with create_session() as session:
            values = read_values(config, session)
        if not values:
            raise SheetsError("Conexión aceptada, pero el rango está vacío. Revisa pestaña y rango.")
        print(f"Lectura correcta: {max(len(values) - 1, 0)} filas después del encabezado en el rango consultado.")
        print("Sin cambios en Google Sheets. Datos conservados tal como se muestran en la hoja.")
        if len(values) == 1:
            print("El rango solo contiene el encabezado; aún falta verificar mediciones.")
        if args.preview:
            for row in values[:4]:
                # repr evita interpretar caracteres de control como órdenes de terminal.
                print(repr(row))
        return 0
    except SheetsError as exc:
        print(f"No se completó la verificación: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
