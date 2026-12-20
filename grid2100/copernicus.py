"""Keep authenticated ECMWF API requests on the selected official origin."""

import re
import warnings
from pathlib import Path
from urllib.parse import urlsplit

import requests
import yaml
from ecmwf.datastores import Client

from .http import PermanentFailure, TransientFailure, retry_seconds

CDS = "https://cds.climate.copernicus.eu/api"
ADS = "https://ads.atmosphere.copernicus.eu/api"


def copernicus_key(url=CDS, credential=None):
    """Read an explicit token, allowing the approved CDS credential for ADS."""
    if url not in (CDS, ADS):
        raise PermanentFailure("Unsupported Copernicus endpoint")
    path = Path(credential or Path.home() / ".cdsapirc").expanduser()
    try:
        cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError, ValueError):
        # YAML parser errors can quote entire lines of the credential file.
        raise PermanentFailure("Cannot read Copernicus credentials") from None
    if not isinstance(cfg, dict) or cfg.get("url") not in (CDS, url):
        raise PermanentFailure("Unexpected Copernicus credential endpoint")
    key = cfg.get("key")
    if not isinstance(key, str) or not key or not all("!" <= c <= "~" for c in key):
        # Missing keys can trigger implicit SDK credential discovery. Invalid
        # headers can include their original value in a Requests exception.
        raise PermanentFailure("Invalid Copernicus credential")
    return key


class _ApiSession(requests.Session):
    def __init__(self, url):
        super().__init__()
        self.trust_env = False
        self._host = urlsplit(url).netloc
        self.origin_rejected = False
        self.retry_after = None

    def send(self, request, **kwargs):
        # Requests only strips Authorization on a change of origin. The SDK
        # uses PRIVATE-TOKEN on redirects and on new requests to API links.
        try:
            parsed = urlsplit(request.url)
            allowed = parsed.scheme == "https" and parsed.netloc in (
                self._host,
                self._host + ":443",
            )
        except ValueError:
            allowed = False
        if not allowed:
            self.origin_rejected = True
            raise PermanentFailure("Copernicus API request left the configured origin")
        response = super().send(request, **kwargs)
        if response.status_code == 429 or (
            response.status_code >= 500 and "Retry-After" in response.headers
        ):
            self.retry_after = response.headers.get("Retry-After", "60")
        return response


def copernicus_client(url=CDS, credential=None):
    """Build an API-only client. Download result bytes in a separate session."""
    key = copernicus_key(url, credential)
    session = _ApiSession(url)
    with warnings.catch_warnings():
        # Client construction fetches catalogue messages and warns with the
        # verbatim exception on failure. The SDK also logs raw JSON replies.
        warnings.filterwarnings("ignore", category=UserWarning, module=r"ecmwf\.datastores\.client")
        client = Client(
            url=url,
            key=key,
            session=session,
            timeout=30,
            maximum_tries=1,
            sleep_max=1,
            progress=False,
            log_callback=lambda *args, **kwargs: None,
        )
    # The SDK treats catalogue failures as optional, even a blocked redirect
    # or rate limit. Stop here before the next authenticated request.
    if session.origin_rejected:
        raise PermanentFailure("Copernicus catalogue request left the configured origin")
    if session.retry_after is not None:
        raise TransientFailure(
            "Copernicus catalogue rate limited", retry_seconds(session.retry_after)
        )
    return client


def job_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-zA-Z_-]{1,128}", value):
        raise PermanentFailure("Unexpected Copernicus job identifier")
    return value
