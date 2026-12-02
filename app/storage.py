"""Almacenamiento de archivos.

- Producción: Supabase Storage (buckets privados) por su API REST; las descargas se sirven
  redirigiendo a una URL firmada de corta duración, generada solo tras comprobar permisos.
- Desarrollo/tests: carpeta local (si SUPABASE_URL/SUPABASE_KEY no están definidas).
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi.responses import FileResponse, RedirectResponse, Response

from .config import settings

log = logging.getLogger("storage")
_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/_.-]{0,299}$")


class StorageError(RuntimeError):
    pass


def _check_key(key: str) -> str:
    if not _KEY_RE.match(key) or ".." in key or "//" in key:
        raise StorageError(f"Ruta de almacenamiento no válida: {key!r}")
    return key


class LocalStorage:
    def __init__(self, root: Path):
        self.root = root

    def _path(self, bucket: str, key: str) -> Path:
        return self.root / _check_key(bucket) / _check_key(key)

    def ensure_ready(self, buckets: list[str]) -> None:
        for b in buckets:
            (self.root / b).mkdir(parents=True, exist_ok=True)

    def upload(self, bucket: str, key: str, data: bytes, content_type: str) -> None:
        path = self._path(bucket, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def download(self, bucket: str, key: str) -> bytes:
        path = self._path(bucket, key)
        if not path.is_file():
            raise StorageError(f"No existe {bucket}/{key}")
        return path.read_bytes()

    def delete(self, bucket: str, keys: list[str]) -> None:
        for key in keys:
            self._path(bucket, key).unlink(missing_ok=True)

    def serve(self, bucket: str, key: str, filename: str, media_type: str, download: bool) -> Response:
        path = self._path(bucket, key)
        if not path.is_file():
            return Response("Archivo no encontrado", status_code=404)
        return FileResponse(
            path,
            media_type=media_type,
            filename=filename,
            content_disposition_type="attachment" if download else "inline",
            headers={"Cache-Control": "private, no-store"},
        )


class SupabaseStorage:
    def __init__(self, url: str, key: str, ttl: int):
        self.api = url.rstrip("/") + "/storage/v1"
        self.ttl = ttl
        # Sirve tanto la clave service_role (JWT) como las nuevas claves secretas sb_secret_...
        self.http = httpx.Client(
            headers={"apikey": key, "Authorization": f"Bearer {key}"},
            timeout=httpx.Timeout(120.0, connect=15.0),
        )

    @staticmethod
    def _q(key: str) -> str:
        return quote(_check_key(key), safe="/")

    def _raise(self, r: httpx.Response, action: str) -> None:
        if r.status_code >= 300:
            raise StorageError(f"Supabase Storage ({action}) respondió {r.status_code}: {r.text[:300]}")

    def ensure_ready(self, buckets: list[str]) -> None:
        """Crea los buckets privados si no existen (requiere la clave secreta/service_role)."""
        for name in buckets:
            r = self.http.get(f"{self.api}/bucket/{name}")
            if r.status_code == 200:
                if r.json().get("public"):
                    log.error("¡El bucket %s es PÚBLICO! Márcalo como privado en Supabase.", name)
                continue
            r = self.http.post(
                f"{self.api}/bucket",
                json={"id": name, "name": name, "public": False, "file_size_limit": settings.max_upload_bytes + 1024},
            )
            if r.status_code >= 300 and "already exists" not in r.text.lower():
                log.error("No se pudo crear el bucket %s: %s %s", name, r.status_code, r.text[:200])
            else:
                log.info("Bucket privado %s listo", name)

    def upload(self, bucket: str, key: str, data: bytes, content_type: str) -> None:
        r = self.http.post(
            f"{self.api}/object/{bucket}/{self._q(key)}",
            content=data,
            headers={"Content-Type": content_type, "x-upsert": "true", "Cache-Control": "no-store"},
        )
        self._raise(r, "subida")

    def download(self, bucket: str, key: str) -> bytes:
        r = self.http.get(f"{self.api}/object/authenticated/{bucket}/{self._q(key)}")
        self._raise(r, "descarga")
        return r.content

    def delete(self, bucket: str, keys: list[str]) -> None:
        keys = [k for k in keys if k]
        if not keys:
            return
        r = self.http.request("DELETE", f"{self.api}/object/{bucket}", json={"prefixes": keys})
        if r.status_code >= 300:
            log.warning("No se pudieron borrar %s de %s: %s", keys, bucket, r.text[:200])

    def signed_url(self, bucket: str, key: str, download_name: str | None = None) -> str:
        r = self.http.post(f"{self.api}/object/sign/{bucket}/{self._q(key)}", json={"expiresIn": self.ttl})
        self._raise(r, "firma")
        signed = r.json().get("signedURL") or r.json().get("signedUrl")
        if not signed:
            raise StorageError("Supabase no devolvió una URL firmada")
        url = self.api + signed if signed.startswith("/") else signed
        if download_name:
            url += ("&" if "?" in url else "?") + "download=" + quote(download_name)
        return url

    def serve(self, bucket: str, key: str, filename: str, media_type: str, download: bool) -> Response:
        url = self.signed_url(bucket, key, filename if download else None)
        return RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})


_storage: LocalStorage | SupabaseStorage | None = None


def get_storage() -> LocalStorage | SupabaseStorage:
    global _storage
    if _storage is None:
        if settings.use_supabase:
            _storage = SupabaseStorage(settings.supabase_url, settings.supabase_key, settings.signed_url_ttl)
        else:
            log.warning("SUPABASE_URL/SUPABASE_KEY no definidas: se usa almacenamiento local en %s", settings.local_storage_dir)
            _storage = LocalStorage(settings.local_storage_dir)
    return _storage


def all_buckets() -> list[str]:
    return [settings.bucket_enunciados, settings.bucket_entregas, settings.bucket_correcciones]
