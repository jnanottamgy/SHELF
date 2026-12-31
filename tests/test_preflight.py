"""The refusal to start a production site that cannot sign anybody in safely.

Every setting here **degrades silently** when it is missing, which is the
reason the check exists at all. A site with no ``SESSION_SECRET`` starts,
serves, and looks healthy -- while signing its visitor cookies with a value
printed in this repository. Nothing would ever surface that in a log.
"""

from pathlib import Path

import pytest
from dotenv import dotenv_values

from shelf import preflight
from shelf.config import Settings

SECRET = "a-real-secret-of-a-sensible-length-0123456789"
FILLED = {
    "database_url": "postgresql+psycopg://u:p@localhost/db",
    "session_secret": SECRET,
    "google_client_id": "client-id",
    "google_client_secret": "client-secret",
    "site_url": "https://shelf.example",
    "whatsapp_display_number": "919999999999",
    "whatsapp_chat_url": "",
    "r2_account_id": "account",
    "r2_access_key_id": "id",
    "r2_secret_access_key": "secret",
    "r2_bucket_name": "bucket",
}


def _settings(**overrides: object) -> Settings:
    return Settings(**{**FILLED, **overrides})  # type: ignore[arg-type]


class TestRefusingToStart:
    def test_a_fully_configured_production_site_starts(self) -> None:
        preflight.check(_settings(app_env="prod"))

    @pytest.mark.parametrize("name", sorted(set(preflight.REQUIRED) - {"whatsapp_chat_url"}))
    @pytest.mark.parametrize("blank", ["", "   "])
    def test_production_refuses_while_any_one_is_blank(self, name: str, blank: str) -> None:
        with pytest.raises(preflight.Misconfigured) as refused:
            preflight.check(_settings(app_env="prod", **{name: blank}))
        assert name.upper() in str(refused.value)

    def test_it_names_every_blank_at_once(self) -> None:
        """One restart per missing value is how a deploy afternoon disappears."""
        config = _settings(app_env="prod", session_secret="", google_client_id="")

        with pytest.raises(preflight.Misconfigured) as refused:
            preflight.check(config)

        assert "SESSION_SECRET" in str(refused.value)
        assert "GOOGLE_CLIENT_ID" in str(refused.value)

    def test_development_warns_and_carries_on(self) -> None:
        """Working on the site must not require a Google account."""
        preflight.check(_settings(app_env="dev", session_secret="", google_client_id=""))

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("session_secret", "short-enough-to-guess"),
            ("session_secret", preflight.DEV_SESSION_SECRET),  # printed in this repository
            ("site_url", "http://shelf.example"),
            ("site_url", "shelf.example"),
            ("whatsapp_display_number", "12345"),
            ("whatsapp_display_number", "022 2222 2222"),  # a landline
        ],
    )
    def test_a_value_that_is_there_and_wrong_is_refused_too(self, name: str, value: str) -> None:
        with pytest.raises(preflight.Misconfigured) as refused:
            preflight.check(_settings(app_env="prod", **{name: value}))
        assert name.upper() in str(refused.value)

    def test_the_refusal_never_prints_what_was_set(self) -> None:
        """It goes to a log, and this is where the secrets are."""
        config = _settings(app_env="prod", session_secret="hunter2", google_client_secret="#x9")
        with pytest.raises(preflight.Misconfigured) as refused:
            preflight.check(config)
        assert "hunter2" not in str(refused.value)
        assert "x9" not in str(refused.value)


class TestAValueThatIsReallyAComment:
    """``LEGAL_ENTITY=   # registered name`` sets it to "# registered name". Nothing is blank,
    so the site started, and published that as the company running it."""

    @pytest.mark.parametrize("name", ["legal_entity", "r2_bucket_name", "support_phone"])
    def test_production_refuses_it(self, name: str) -> None:
        with pytest.raises(preflight.Misconfigured) as refused:
            preflight.check(_settings(app_env="prod", **{name: "# what it is"}))
        assert f"{name.upper()} starts with #" in str(refused.value)

    def test_the_example_file_has_none(self) -> None:
        example = Path(__file__).resolve().parent.parent / ".env.example"
        values = dotenv_values(example)
        assert len(values) > 30
        assert [name for name, value in values.items() if "#" in (value or "")] == []


class TestTheAssistantsNumber:
    @pytest.mark.parametrize(
        "typed", ["+91 99999 99999", "99999-99999", "099999 99999", "919999999999"]
    )
    def test_typed_any_way_it_is_one_number_and_one_address(self, typed: str) -> None:
        config = _settings(app_env="prod", whatsapp_display_number=typed)
        assert config.whatsapp_display_number == "919999999999"
        assert config.whatsapp_chat_url == "https://wa.me/919999999999"
        preflight.check(config)

    def test_an_address_set_by_hand_is_kept(self) -> None:
        config = _settings(whatsapp_chat_url="https://shelf.example/chat")
        assert config.whatsapp_chat_url == "https://shelf.example/chat"

    def test_no_address_is_made_from_a_number_that_is_not_one(self) -> None:
        assert _settings(whatsapp_display_number="12345").whatsapp_chat_url == ""


class TestTheSigningKey:
    def test_a_configured_secret_is_used_as_given(self) -> None:
        assert preflight.session_secret(_settings()) == SECRET

    def test_development_falls_back_to_a_stable_placeholder(self) -> None:
        """Stable, not random: a per-boot key would sign every dev out on
        every reload, and they would learn to distrust the sign-out."""
        first = preflight.session_secret(_settings(app_env="dev", session_secret=""))
        second = preflight.session_secret(_settings(app_env="dev", session_secret=""))

        assert first == second == preflight.DEV_SESSION_SECRET

    def test_the_placeholder_can_never_be_returned_in_production(self) -> None:
        """The check above raises first, so this is the second lock on the
        same door -- and the one that holds if somebody adds a code path that
        builds the middleware without calling check()."""
        with pytest.raises(preflight.Misconfigured):
            preflight.session_secret(_settings(app_env="prod", session_secret=""))
