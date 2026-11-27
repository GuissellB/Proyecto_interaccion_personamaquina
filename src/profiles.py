"""Perfiles locales de cultivo en JSON, independientes de las mediciones de Sheets."""

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import tempfile
from threading import RLock
from uuid import UUID, uuid4


_LOCK = RLock()


class ProfileError(ValueError):
    """No se pudo leer o guardar un perfil válido."""


def coordinates(latitude, longitude) -> tuple[float, float]:
    for value in (latitude, longitude):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ProfileError("Selecciona un punto con coordenadas válidas.")
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ProfileError("Las coordenadas están fuera del rango permitido.")
    return float(latitude), float(longitude)


def _text(value) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 120:
        raise ProfileError("El nombre debe contener entre 1 y 120 caracteres.")
    return value.strip()


def _read(path: Path) -> dict:
    if not path.exists():
        return {"version": 1, "cultivos": {}}
    try:
        with path.open(encoding="utf-8-sig") as stream:
            document = json.load(stream)
        if not isinstance(document, dict) or document.get("version") != 1 or not isinstance(document.get("cultivos"), dict):
            raise ValueError
        for crop, profile in document["cultivos"].items():
            _text(crop)
            if not isinstance(profile, dict) or profile.get("cultivo") != crop:
                raise ValueError
            # Compatibilidad con perfiles guardados antes de simplificar el nombre.
            _text(profile.get("nombre", profile.get("parcela")))
            UUID(profile["id"])
            location = profile["ubicacion"]
            if location["type"] != "Point" or not isinstance(location["coordinates"], list) or len(location["coordinates"]) != 2:
                raise ValueError
            longitude, latitude = location["coordinates"]
            coordinates(latitude, longitude)
            if datetime.fromisoformat(profile["actualizado_en"]).tzinfo is None:
                raise ValueError
        return document
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise ProfileError("El archivo local de perfiles necesita revisión. Se conservó sin reemplazarlo.") from None


def load_profile(path: Path, crop: str) -> dict | None:
    with _LOCK:
        return _read(Path(path))["cultivos"].get(_text(crop))


def save_profile(path: Path, crop: str, name: str | None, latitude: float, longitude: float) -> dict:
    """Escritura atómica; conserva identificadores y perfiles de otros cultivos."""
    latitude, longitude = coordinates(latitude, longitude)
    crop, path = _text(crop), Path(path)
    name = f"Monitoreo de {crop}"[:120] if name is None or (isinstance(name, str) and not name.strip()) else _text(name)
    with _LOCK:
        document = _read(path)
        previous = document["cultivos"].get(crop)
        profile = {
            "id": previous["id"] if previous else str(uuid4()),
            "cultivo": crop,
            "nombre": name,
            "ubicacion": {"type": "Point", "coordinates": [longitude, latitude]},
            "actualizado_en": datetime.now(timezone.utc).isoformat(),
        }
        document["cultivos"][crop] = profile
        temporary = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent,
                prefix=f".{path.name}.", suffix=".tmp", delete=False,
            ) as stream:
                temporary = Path(stream.name)
                json.dump(document, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except OSError:
            raise ProfileError("No se pudo guardar la ubicación. La versión anterior se conserva.") from None
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink(missing_ok=True)
        return profile
