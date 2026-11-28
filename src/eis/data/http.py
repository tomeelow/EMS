import httpx

USER_AGENT = "eis/0.1 (energy-intel-system research prototype)"
TIMEOUT_S = 60.0


def default_client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT_S, headers={"User-Agent": USER_AGENT})
