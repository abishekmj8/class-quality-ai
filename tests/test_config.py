from pydantic import SecretStr

from classq.config import Settings, with_user_keys


def _server(**overrides: object) -> Settings:
    # _env_file=None keeps a developer's local .env out of the test.
    return Settings(_env_file=None, gemini_api_key="server-gemini", **overrides)  # type: ignore[call-arg]


def _secret(value: SecretStr | None) -> str | None:
    return value.get_secret_value() if value else None


def test_user_key_overrides_server_key() -> None:
    s = with_user_keys(
        _server(), gemini_api_key="  mine  ", groq_api_key="", allow_server_keys=True
    )
    assert _secret(s.gemini_api_key) == "mine"


def test_server_keys_kept_when_access_granted() -> None:
    s = with_user_keys(_server(), gemini_api_key="", groq_api_key="", allow_server_keys=True)
    assert _secret(s.gemini_api_key) == "server-gemini"
    assert s.available_providers() == ["gemini"]


def test_server_keys_withheld_without_access() -> None:
    s = with_user_keys(
        _server(groq_api_key="server-groq"),
        gemini_api_key="",
        groq_api_key="my-groq",
        allow_server_keys=False,
    )
    assert s.gemini_api_key is None
    assert _secret(s.groq_api_key) == "my-groq"
    assert s.available_providers() == ["groq"]


def test_original_settings_untouched() -> None:
    base = _server()
    with_user_keys(base, gemini_api_key="mine", groq_api_key="", allow_server_keys=False)
    assert _secret(base.gemini_api_key) == "server-gemini"
