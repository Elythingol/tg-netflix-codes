class CodeFetchError(Exception):
    """Base class for anything that should surface as 'no code found'."""


class NoEmailError(CodeFetchError):
    """No Netflix email found within the configured age window."""


class NoLinkError(CodeFetchError):
    """Netflix email found, but it contained no recognisable verify link."""


class NoCodeError(CodeFetchError):
    """Verify page opened, but no code could be extracted from it."""


class NetflixLoginError(CodeFetchError):
    """Automated Netflix login failed (bad creds, unexpected challenge)."""


class NetflixAuthExpiredError(CodeFetchError):
    """Netflix session expired and automated relogin did not recover it."""
