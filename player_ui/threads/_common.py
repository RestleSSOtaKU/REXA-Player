"""Shared constants/helpers for REXA thread modules."""
import os

APP_VERSION = "0.5.5"
try:
    from lfm_keys import LFM_API_KEY, LFM_API_SECRET
except ImportError:
    LFM_API_KEY = os.environ.get("LFM_API_KEY", "")
    LFM_API_SECRET = os.environ.get("LFM_API_SECRET", "")
GITHUB_RELEASES_API = "https://api.github.com/repos/RestleSSOtaKU/REXA-Player/releases/latest"


def _ssl_context():
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _urlopen_resilient(req, timeout=8):
    import urllib.request, urllib.error
    ctx = _ssl_context()
    last_err = None
    for use_proxy in (True, False):
        try:
            if use_proxy:
                return urllib.request.urlopen(req, timeout=timeout, context=ctx)
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                urllib.request.HTTPSHandler(context=ctx)
            )
            return opener.open(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except Exception as err:
            last_err = err
    raise RuntimeError(f"{last_err} [{req.full_url}]")


def _parse_ver(tag):
    clean = str(tag or "").strip().lstrip("vV")
    parts = []
    for p in clean.split("."):
        digits = "".join(c for c in p if c.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])
