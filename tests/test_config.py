from pydantic import SecretStr

from classq.config import Settings, UserOverrides, with_user_keys


def _server(**overrides: object) -> Settings:
    # _env_file=None keeps a developer's local .env out of the test.
    return Settings(_env_file=None, gemini_api_key="server-gemini", **overrides)  # type: ignore[call-arg]


def _secret(value: SecretStr | None) -> str | None:
    return value.get_secret_value() if value else None


def test_user_key_overrides_server_key() -> None:
    s = with_user_keys(
        _server(), UserOverrides(api_keys={"gemini": "  mine  "}), allow_server_keys=True
    )
    assert _secret(s.gemini_api_key) == "mine"


def test_server_keys_kept_when_access_granted() -> None:
    s = with_user_keys(_server(), UserOverrides(), allow_server_keys=True)
    assert _secret(s.gemini_api_key) == "server-gemini"
    assert s.available_providers() == ["gemini"]


def test_server_keys_withheld_without_access() -> None:
    s = with_user_keys(
        _server(groq_api_key="server-groq"),
        UserOverrides(api_keys={"anthropic": "my-claude"}),
        allow_server_keys=False,
    )
    assert s.gemini_api_key is None
    assert s.groq_api_key is None
    assert s.available_providers() == ["anthropic"]


def test_original_settings_untouched() -> None:
    base = _server()
    with_user_keys(base, UserOverrides(api_keys={"gemini": "mine"}), allow_server_keys=False)
    assert _secret(base.gemini_api_key) == "server-gemini"


def test_custom_provider_needs_url_and_model() -> None:
    keys_only = with_user_keys(
        _server(), UserOverrides(api_keys={"custom": "k"}), allow_server_keys=False
    )
    assert "custom" not in keys_only.available_providers()
    complete = with_user_keys(
        _server(),
        UserOverrides(
            api_keys={"custom": "k"}, custom_base_url="https://x.example/v1", custom_model="m"
        ),
        allow_server_keys=False,
    )
    assert complete.available_providers() == ["custom"]
    assert complete.custom_model == "m"


def test_server_custom_key_never_sent_to_visitor_url() -> None:
    server = _server(
        custom_api_key="server-custom", custom_base_url="https://trusted/v1", custom_model="m"
    )
    s = with_user_keys(
        server, UserOverrides(custom_base_url="https://attacker/v1"), allow_server_keys=True
    )
    assert s.custom_api_key is None
    assert "custom" not in s.available_providers()
