"""Almacenamiento de PDFs en la base de datos (troceado) y servido con permisos."""
from app.storage import DatabaseStorage, StorageError

import pytest


def test_roundtrip_chunked_and_delete():
    st = DatabaseStorage()
    st.CHUNK = 1000  # trozos pequeños para probar el troceado
    data = bytes(range(256)) * 20  # 5120 bytes -> 6 trozos
    st.upload("entregas", "entrega-1/a.pdf", data, "application/pdf")
    assert st.download("entregas", "entrega-1/a.pdf") == data
    st.upload("entregas", "entrega-1/a.pdf", b"nuevo", "application/pdf")  # sobrescribe
    assert st.download("entregas", "entrega-1/a.pdf") == b"nuevo"
    r = st.serve("entregas", "entrega-1/a.pdf", "solución.pdf", "application/pdf", True)
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    st.delete("entregas", ["entrega-1/a.pdf"])
    with pytest.raises(StorageError):
        st.download("entregas", "entrega-1/a.pdf")
    assert st.serve("entregas", "entrega-1/a.pdf", "x.pdf", "application/pdf", False).status_code == 404


def test_rejects_bad_keys():
    with pytest.raises(StorageError):
        DatabaseStorage().upload("entregas", "../etc/passwd", b"x", "text/plain")
