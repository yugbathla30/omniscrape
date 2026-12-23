import pytest
from pydantic import ValidationError

from omniscrape.config import Settings
from omniscrape.contracts import FieldSpec, JobConfig, SchemaSpec, check_identity


@pytest.mark.parametrize(
    "identity", ["Acme Research data@acme.com", "AcmeBot/1.0 (+https://acme.com/bot)", ""]
)
def test_honest_identities(identity):
    assert check_identity(identity) == identity


@pytest.mark.parametrize(
    "identity",
    [
        "Mozilla/5.0 (Windows NT 10.0) Chrome/130 me@acme.com",
        "Googlebot/2.1 (+http://www.google.com/bot.html)",
        "Acme Research",
        "Zoë zoe@acme.com",
        "x\ny a@b.com\x00",
    ],
)
def test_identities_that_pose_as_someone_else_or_name_no_contact(identity):
    with pytest.raises(ValueError):
        check_identity(identity)


def test_identity_becomes_the_user_agent():
    settings = Settings(secret_key="x" * 40)
    assert settings.for_identity("Acme a@acme.com").user_agent == "Acme a@acme.com"
    assert settings.for_identity("") is settings


def test_addresses_are_completed_and_checked():
    assert JobConfig(start_urls=["example.com ", "https://example.com"]).start_urls == ["https://example.com"]
    for bad in ("ftp://example.com", "javascript://x", ""):
        with pytest.raises(ValidationError):
            JobConfig(start_urls=[bad])


def test_field_names_are_cleaned_and_unique():
    assert FieldSpec(name="  Job Title ").name == "job_title"
    with pytest.raises(ValidationError):
        SchemaSpec(fields=[FieldSpec(name="a b"), FieldSpec(name="A-B")])


def test_bad_regular_expressions_are_refused():
    with pytest.raises(ValidationError):
        JobConfig(start_urls=["example.com"], include_patterns=["re:("])
