"""Tests for credential loading."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from mycli.common.creds import load_creds


@pytest.fixture(autouse=True)
def _setup_cred_dir(tmp_path, monkeypatch):
    """Ensure tests use tmp_path for config dir."""
    monkeypatch.setenv("MYCLI_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("MYCLI_OPENSEARCH_CRED_PROFILE", raising=False)
    monkeypatch.delenv("MYCLI_MYTOKEN_CRED_PROFILE", raising=False)


class TestBasicAuth:
    def test_username_password(self, tmp_path):
        creds_file = tmp_path / "mytool-creds.toml"
        creds_file.write_text('[default]\nusername = "admin"\npassword = "secret"\n')

        creds = load_creds("mytool")
        assert creds == {"username": "admin", "password": "secret"}


class TestTokenAuth:
    def test_api_key_token(self, tmp_path):
        creds_file = tmp_path / "mytool-creds.toml"
        creds_file.write_text('[default]\nendpoint = "https://api.example.com"\napi_key = "sk-abc123"\n')

        creds = load_creds("mytool")
        assert creds["api_key"] == "sk-abc123"
        assert creds["endpoint"] == "https://api.example.com"

    def test_bearer_token(self, tmp_path):
        creds_file = tmp_path / "mytool-creds.toml"
        creds_file.write_text('[default]\ntoken = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"\n')

        creds = load_creds("mytool")
        assert creds["token"] == "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"

    def test_access_token(self, tmp_path):
        creds_file = tmp_path / "mytool-creds.toml"
        creds_file.write_text('[default]\naccess_token = "ghp_xxxxxxxxxxxx"\n')

        creds = load_creds("mytool")
        assert creds["access_token"] == "ghp_xxxxxxxxxxxx"


class TestProfiles:
    def test_named_profile(self, tmp_path):
        creds_file = tmp_path / "mytool-creds.toml"
        creds_file.write_text('''
[default]
username = "admin"

[staging]
username = "staging-admin"
api_key = "sk-staging"
''')

        creds = load_creds("mytool", profile="staging")
        assert creds["username"] == "staging-admin"
        assert creds["api_key"] == "sk-staging"

    def test_missing_profile_returns_empty(self, tmp_path):
        creds_file = tmp_path / "mytool-creds.toml"
        creds_file.write_text('[default]\nusername = "admin"\n')

        creds = load_creds("mytool", profile="nonexistent")
        assert creds == {}


class TestEnvOverride:
    def test_env_overrides_file_creds(self, tmp_path, monkeypatch):
        creds_file = tmp_path / "mytool-creds.toml"
        creds_file.write_text('[default]\nusername = "admin"\npassword = "file-pass"\n')

        monkeypatch.setenv("MYCLI_MYTOOL_CRED_PASSWORD", "env-pass")

        creds = load_creds("mytool")
        assert creds["username"] == "admin"
        assert creds["password"] == "env-pass"

    def test_env_override_username(self, tmp_path, monkeypatch):
        creds_file = tmp_path / "mytool-creds.toml"
        creds_file.write_text('[default]\npassword = "secret"\n')

        monkeypatch.setenv("MYCLI_MYTOOL_CRED_USERNAME", "env-admin")

        creds = load_creds("mytool")
        assert creds["username"] == "env-admin"
        assert creds["password"] == "secret"

    def test_env_profile_override(self, tmp_path, monkeypatch):
        creds_file = tmp_path / "mytool-creds.toml"
        creds_file.write_text('''
[default]
username = "admin"

[prod]
username = "prod-admin"
''')

        monkeypatch.setenv("MYCLI_MYTOOL_CRED_PROFILE", "prod")
        creds = load_creds("mytool")
        assert creds["username"] == "prod-admin"


class TestMixedAuth:
    def test_username_and_token(self, tmp_path):
        creds_file = tmp_path / "mytool-creds.toml"
        creds_file.write_text('[default]\nusername = "admin"\napi_key = "sk-key"\ntoken = "jwt-token"\n')

        creds = load_creds("mytool")
        assert creds["username"] == "admin"
        assert creds["api_key"] == "sk-key"
        assert creds["token"] == "jwt-token"
