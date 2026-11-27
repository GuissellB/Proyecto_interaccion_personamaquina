"""Lectura y preparación del historial; no modifica Sheets ni guarda archivos."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, replace
import json
from pathlib import Path
import sys

import pandas as pd

from .sheets_client import SheetsConfig, SheetsError, create_session, load_config, read_values


HEADERS = (
    "Fecha", "Hora (Costa Rica)", "Cultivo", "Temperatura (°C)",
    "Humedad ambiental (% HR)", "Humedad del suelo (ADC)",
)
NUMERIC_COLUMNS = {
    "Temperatura (°C)": "temperatura_c",
    "Humedad ambiental (% HR)": "humedad_ambiental_pct",
    "Humedad del suelo (ADC)": "humedad_suelo_adc",
}
TIMEZONE = "America/Costa_Rica"


class DataError(ValueError):
    """La fuente no tiene la estructura de mediciones esperada."""


@dataclass
class CleaningResult:
    # original conserva las celdas recibidas, incluso vacíos y duplicados.
    original: pd.DataFrame
    data: pd.DataFrame
    summary: dict


def clean_measurements(values: list[list[str]], *, adc_max: int = 4095) -> CleaningResult:
    """Convierte valores y marca problemas sin inventar ni interpolar mediciones.

    adc_max usa por defecto el máximo habitual de Arduino-ESP32 a 12 bits;
    debe cambiarse si el firmware usa otra resolución. La cuenta no es porcentaje
    de humedad y no se convierte sin calibración del sensor instalado.
    """
    if not isinstance(adc_max, int) or isinstance(adc_max, bool) or adc_max <= 0:
        raise DataError("adc_max debe ser un entero positivo acorde a la resolución del ADC.")
    if not values or tuple(cell.strip() for cell in values[0]) != HEADERS:
        raise DataError("El encabezado no coincide con las seis columnas de mediciones esperadas.")
    if any(len(row) > len(HEADERS) for row in values[1:]):
        raise DataError("Hay filas con columnas adicionales; revisa la estructura antes de limpiarlas.")

    padded = [list(row) + [""] * (len(HEADERS) - len(row)) for row in values[1:]]
    original = pd.DataFrame(padded, columns=HEADERS, dtype="string")
    original.insert(0, "fila_hoja", range(2, len(original) + 2))
    text = original[list(HEADERS)].apply(lambda column: column.str.strip())
    empty = text.eq("").all(axis=1)
    # Solo se eliminan repeticiones de las seis celdas (salvo espacios exteriores).
    duplicate = text.duplicated(keep="first") & ~empty
    retained = text.loc[~empty & ~duplicate].copy()
    data = pd.DataFrame(index=retained.index)
    data["fila_hoja"] = original.loc[retained.index, "fila_hoja"]
    data["cultivo"] = retained["Cultivo"].str.replace(r"\s+", " ", regex=True)

    date_text = retained["Fecha"] + " " + retained["Hora (Costa Rica)"]
    expected_format = date_text.str.fullmatch(
        r"\d{4}-\d{2}-\d{2} (?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d"
    )
    data["fecha_hora"] = pd.to_datetime(
        date_text.where(expected_format), format="%Y-%m-%d %H:%M:%S", errors="coerce"
    ).dt.tz_localize(TIMEZONE, ambiguous="NaT", nonexistent="NaT")

    problems: dict[str, pd.Series] = {
        "fecha_hora_invalida": data["fecha_hora"].isna(),
        "cultivo_vacio": data["cultivo"].eq(""),
    }
    for source, target in NUMERIC_COLUMNS.items():
        # No se adivinan separadores de miles, unidades ni porcentajes incrustados.
        numeric_text = retained[source].str.replace(",", ".", regex=False)
        decimal = numeric_text.str.fullmatch(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)")
        numbers = pd.to_numeric(numeric_text.where(decimal), errors="coerce").astype("Float64")
        numbers = numbers.mask(numbers.isin([float("inf"), float("-inf")]))
        problems[f"{target}_ausente_o_invalido"] = numbers.isna()
        if target == "temperatura_c":
            # Límite físico; no impone un rango agronómico o de sensor no confirmado.
            outside = numbers.lt(-273.15).fillna(False)
        elif target == "humedad_ambiental_pct":
            outside = (~numbers.between(0, 100) & numbers.notna()).fillna(False)
        else:
            outside = (
                (~numbers.between(0, adc_max) | numbers.mod(1).ne(0)) & numbers.notna()
            ).fillna(False)
        problems[f"{target}_fuera_de_rango"] = outside
        data[target] = numbers.mask(outside)

    # No elegir arbitrariamente una lectura si comparten instante y cultivo.
    keys = pd.DataFrame({
        "fecha_hora": data["fecha_hora"],
        "cultivo": data["cultivo"].str.casefold(),
    })
    repeated = keys.duplicated(keep=False) & data["fecha_hora"].notna() & data["cultivo"].ne("")
    problems["fecha_cultivo_repetidos"] = repeated
    warnings = {"suelo_adc_en_maximo": data["humedad_suelo_adc"].eq(adc_max).fillna(False)}
    data["problemas"] = [
        tuple(name for name, mask in problems.items() if bool(mask.loc[index]))
        for index in data.index
    ]
    data["advertencias"] = [
        tuple(name for name, mask in warnings.items() if bool(mask.loc[index]))
        for index in data.index
    ]
    environment_problems = [mask for name, mask in problems.items() if not name.startswith("humedad_suelo_adc_")]
    environment_invalid = pd.Series(False, index=data.index)
    for mask in environment_problems:
        environment_invalid |= mask
    data["apta_ambiente"] = ~environment_invalid
    data = data.sort_values(["fecha_hora", "fila_hoja"], kind="stable", na_position="last").reset_index(drop=True)

    dates = data["fecha_hora"].dropna()
    summary = {
        "filas_recibidas": len(original),
        "filas_vacias_excluidas": int(empty.sum()),
        "duplicados_exactos_excluidos": int(duplicate.sum()),
        "filas_preparadas": len(data),
        "filas_con_problemas": int(data["problemas"].map(bool).sum()),
        "filas_aptas_para_ambiente": int(data["apta_ambiente"].sum()),
        "problemas_por_tipo": {name: int(mask.sum()) for name, mask in problems.items() if mask.any()},
        "advertencias_por_tipo": {name: int(mask.sum()) for name, mask in warnings.items() if mask.any()},
        "suelo_pendiente_calibracion": True,
        "desde": dates.min().isoformat() if len(dates) else None,
        "hasta": dates.max().isoformat() if len(dates) else None,
        "cultivos": sorted(set(data["cultivo"]) - {""}),
        "mediciones_por_dia": dict(Counter(dates.dt.strftime("%Y-%m-%d"))),
    }
    return CleaningResult(original=original, data=data, summary=summary)


def read_measurements(config: SheetsConfig, session, *, adc_max: int = 4095) -> CleaningResult:
    """Lee todas las filas de las seis columnas, manteniendo la hoja original intacta."""
    history = read_values(replace(config, cells="A:F"), session)
    return clean_measurements(history, adc_max=adc_max)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Leer y preparar el historial de mediciones en memoria.")
    parser.add_argument("--config", type=Path, default=Path("config/sheets.local.toml"))
    parser.add_argument("--adc-max", type=int, default=4095, help="Máximo según resolución ADC; 4095 para 12 bits.")
    parser.add_argument("--preview", action="store_true", help="Mostrar localmente las últimas tres filas preparadas.")
    args = parser.parse_args(argv)
    try:
        if args.adc_max <= 0:
            raise DataError("El máximo ADC debe ser positivo.")
        config = load_config(args.config)
        with create_session() as session:
            result = read_measurements(config, session, adc_max=args.adc_max)
        print(json.dumps(result.summary, ensure_ascii=True, indent=2))
        if args.preview:
            for record in result.data.tail(3).to_dict(orient="records"):
                print(repr(record))
        if result.data.empty:
            print("No hay mediciones para preparar en el historial.", file=sys.stderr)
            return 1
        print("Historial preparado en memoria. No se modificó Sheets ni se guardaron copias.")
        return 0
    except (SheetsError, DataError) as error:
        print(f"No se completó la preparación: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
