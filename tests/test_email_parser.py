from pathlib import Path

import pytest

from tg_netflix.email_parser import (
    VerifyFlow,
    extract_login_code,
    extract_verify_link,
)
from tg_netflix.errors import NoCodeError, NoLinkError

FIXTURES = Path(__file__).parent / "fixtures"
ARTIFACTS = Path(__file__).parent.parent / "artifacts"


def _load(name: str) -> str:
    return (FIXTURES / name).read_text()


def test_travel_verify_is_code_flow():
    link = extract_verify_link(_load("netflix_travel_verify.html"))
    assert link.flow is VerifyFlow.CODE
    assert link.url.startswith("https://www.netflix.com/account/travel/verify")
    assert "nftoken=ABC123XYZ" in link.url


def test_household_update_is_confirm_flow():
    link = extract_verify_link(_load("netflix_household.html"))
    assert link.flow is VerifyFlow.CONFIRM
    assert "update-primary-location" in link.url
    assert "nftoken=HH-token-987" in link.url


def test_no_matching_link_raises():
    with pytest.raises(NoLinkError):
        extract_verify_link(_load("netflix_no_link.html"))


def test_empty_html_raises():
    with pytest.raises(NoLinkError):
        extract_verify_link("")


def test_rejects_non_netflix_host():
    html = '<a href="https://evil.com/account/travel/verify?nftoken=x">click</a>'
    with pytest.raises(NoLinkError):
        extract_verify_link(html)


def test_rejects_password_reset_link_with_nftoken():
    # Real Netflix code emails also contain a password-change link that
    # carries nftoken. We must not follow those - only the dedicated
    # /account/travel/verify CTA.
    html = (
        '<a href="https://www.netflix.com/password?nftoken=abc&lkid=URL_PASSWORD">'
        "change password</a>"
    )
    with pytest.raises(NoLinkError):
        extract_verify_link(html)


def test_rejects_browse_link_without_path_match():
    html = '<a href="https://www.netflix.com/browse?g=xyz">Netflix</a>'
    with pytest.raises(NoLinkError):
        extract_verify_link(html)


@pytest.mark.skipif(
    not (ARTIFACTS / "last_netflix_email.html").exists(),
    reason="real artifact not present",
)
def test_real_artifact_code_email():
    html = (ARTIFACTS / "last_netflix_email.html").read_text()
    link = extract_verify_link(html)
    assert link.flow is VerifyFlow.CODE
    assert "/account/travel/verify" in link.url
    assert "nftoken=" in link.url


@pytest.mark.skipif(
    not (ARTIFACTS / "last_netflix_email1.html").exists(),
    reason="real artifact not present",
)
def test_real_artifact_household_email():
    html = (ARTIFACTS / "last_netflix_email1.html").read_text()
    link = extract_verify_link(html)
    assert link.flow is VerifyFlow.CONFIRM
    assert "/account/update-primary-location" in link.url
    assert "nftoken=" in link.url


def test_extract_login_code_from_fixture():
    code = extract_login_code(_load("netflix_login_code.html"))
    assert code == "8628"


def test_extract_login_code_no_digits_raises():
    with pytest.raises(NoCodeError):
        extract_login_code("<html><body><p>no digits here</p></body></html>")


def test_extract_login_code_prefers_lrg_number_cell():
    html = """
    <html><body>
      <table><tr>
        <td class="copy lrg-number regular">  1234  </td>
      </tr></table>
      <footer>Call us at 9999 for help.</footer>
    </body></html>
    """
    assert extract_login_code(html) == "1234"


def test_extract_login_code_regex_fallback():
    # No lrg-number cell at all; regex fallback picks the first 4-digit run.
    html = "<html><body><p>Your code is 4321 valid 15 min</p></body></html>"
    assert extract_login_code(html) == "4321"
