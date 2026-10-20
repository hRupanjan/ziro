import pytest

from ziro.memory.secrets import looks_like_secret

POSITIVE = [
    "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----",
    "-----BEGIN OPENSSH PRIVATE KEY-----",
    "-----BEGIN PRIVATE KEY-----",
    "key is sk-" + "a1B2" * 10,
    "sk-ant-api03-" + "x9Y8" * 10,
    "ghp_" + "A" * 36,
    "gho_" + "b" * 36,
    "github_pat_" + "11ABC" * 12,
    "xoxb-" + "1234-" * 6,
    "xoxp-" + "9" * 30,
    "AKIAIOSFODNN7EXAMPLE",
    "AIza" + "Sy" + "a1B2c3D4" * 4,
    "hf_" + "aB3dE5gH7j" * 3,
    "gsk_" + "a1B2c3D4e5" * 5,
    "sk_live_" + "4eC39HqLyjWDarjt" * 2,
    "OPENAI_API_KEY=" + "q" * 20,
    "GITHUB_TOKEN=ghx0123456789abcdef",
    'CLIENT_SECRET="0123456789abcdef0"',
    "DB_PASSWORD=correct-horse-battery",
    "PASSWORD=0123456789abcdef",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc123SIGNATURE",
    "postgres://admin:S3cr3tPass@db.example.com/prod",
    "https://user:hunter2hunter2@example.com/x",
    "Server=db;Uid=sa;Pwd=hunter2secretvalue1;",
    "password: correct-horse-battery-staple",
    "Authorization: Bearer abcdefghijklmnopqrstuvwx",
]

NEGATIVE = [
    "The user keeps the API key in a .env file and never pastes it.",
    "Prefers the task-runner-for-scheduled-jobs approach",  # sk- inside a word
    "risk-assessment-for-the-quarterly-planning-cycle",
    "TOKEN=xxx",
    "API_KEY=changeme",
    "PASSWORD=hunter2",
    "sk-123",
    "hf_hub_download is the helper to use",
    "the gsk_ prefix and sk_live_ prefix mark keys",
    "AIzaSy is the Google key prefix",
    "-----BEGIN PUBLIC KEY-----",
    "AKIA is the AWS key id prefix",
    "See https://example.com/docs for the API",
    "git@github.com:org/repo.git",
    "postgres://localhost:5432/app",
    "https://user@example.com/path",
    "Uses Bearer auth against the API",
    "Bearer token auth is configured in the gateway",
    "password rotation happens quarterly",
    "the eyJ prefix marks a JWT",
]


@pytest.mark.parametrize("text", POSITIVE)
def test_secret_detected(text):
    assert looks_like_secret(text) is True


@pytest.mark.parametrize("text", NEGATIVE)
def test_not_a_secret(text):
    assert looks_like_secret(text) is False


def test_secret_inside_long_body():
    body = "notes\n" * 200 + "deploy uses GITHUB_TOKEN='ghx0123456789abcdef'\n" + "more\n" * 50
    assert looks_like_secret(body) is True
