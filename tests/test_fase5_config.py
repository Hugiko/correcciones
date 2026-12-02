"""Fase 5: configuración de producción, .env, URL de BD y autocomprobación."""
import dataclasses

import pytest

from app import config, main, selfcheck
from app.db import normalize_database_url


def test_refuses_to_start_on_render_without_external_services(monkeypatch):
    monkeypatch.delenv("STORAGE", raising=False)
    bad = dataclasses.replace(config.settings, on_render=True, database_configured=False, supabase_url="", supabase_key="")
    monkeypatch.setattr(main, "settings", bad)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        main.check_production_config()
    ok = dataclasses.replace(bad, database_configured=True)  # PDFs en la BD por defecto
    assert ok.storage_backend == "db"
    monkeypatch.setattr(main, "settings", ok)
    main.check_production_config()  # no lanza


def test_dotenv_loader_does_not_override(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('# comentario\nFOO_TEST=desde_env\nBAR_TEST="con comillas"\nYA_DEFINIDA=nueva\n', encoding="utf-8")
    monkeypatch.setenv("YA_DEFINIDA", "original")
    monkeypatch.delenv("FOO_TEST", raising=False)
    monkeypatch.delenv("BAR_TEST", raising=False)
    config._load_dotenv(env)
    import os

    assert os.environ["FOO_TEST"] == "desde_env" and os.environ["BAR_TEST"] == "con comillas"
    assert os.environ["YA_DEFINIDA"] == "original"


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("mysql://u:p@h:3306/db", "mysql+pymysql://u:p@h:3306/db?charset=utf8mb4"),
        ("mariadb://u:p@h/db", "mysql+pymysql://u:p@h/db?charset=utf8mb4"),
        ("mysql+pymysql://u:p@h/db?ssl_ca=/x", "mysql+pymysql://u:p@h/db?ssl_ca=/x&charset=utf8mb4"),
        ("mysql+pymysql://u:p@h/db?charset=utf8mb4", "mysql+pymysql://u:p@h/db?charset=utf8mb4"),
        ("sqlite:///x.db", "sqlite:///x.db"),
    ],
)
def test_database_url_normalization(raw, expected):
    assert normalize_database_url(raw) == expected


def test_mysql_engine_can_be_built():
    # Sin servidor: solo comprueba que el driver PyMySQL y el dialecto están bien instalados.
    from sqlalchemy import create_engine

    eng = create_engine(normalize_database_url("mysql://u:p@localhost/db"))
    assert eng.dialect.name == "mysql" and eng.dialect.driver == "pymysql"


def test_selfcheck_reports_missing_latex(monkeypatch, capsys):
    monkeypatch.setattr(selfcheck, "latex_available", lambda: False)
    assert selfcheck.main() == 1
    assert "latexmk" in capsys.readouterr().out
