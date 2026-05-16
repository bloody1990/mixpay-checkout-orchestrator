import os
from typing import Any, Optional

import httpx

SERVICE_KEY = os.getenv("MIXPAY_SERVICE_KEY", "dev-payments-key")
PAYMENTS_URL = os.getenv("MIXPAY_PAYMENTS_API_URL", "http://payments-api:8080")
CATALOG_URL = os.getenv("MIXPAY_CATALOG_URL", "http://integrations-catalog:8000")
PROXY_URL = os.getenv("MIXPAY_PROXY_URL", "http://proxy-gateway:8000")
CATALOG_KEY = os.getenv("MIXPAY_CATALOG_KEY", "dev-catalog-key")
PROXY_KEY = os.getenv("MIXPAY_PROXY_KEY", "dev-proxy-key")


async def catalog_list(asset: Optional[str] = None) -> list[dict[str, Any]]:
    params = {}
    if asset:
        params["asset"] = asset
    async with httpx.AsyncClient() as c:
        r = await c.get(
            f"{CATALOG_URL}/internal/v1/integrations",
            params=params,
            headers={"X-MixPay-Service-Key": CATALOG_KEY},
            timeout=10.0,
        )
        r.raise_for_status()
        return r.json().get("integrations", [])


async def catalog_auth_flow(integration_id: str) -> dict[str, Any]:
    async with httpx.AsyncClient() as c:
        r = await c.get(
            f"{CATALOG_URL}/internal/v1/integrations/{integration_id}/auth-flow",
            headers={"X-MixPay-Service-Key": CATALOG_KEY},
            timeout=10.0,
        )
        r.raise_for_status()
        return r.json()


async def proxy_forward(integration_id: str, upstream_url: str, method: str = "GET") -> dict[str, Any]:
    async with httpx.AsyncClient() as c:
        r = await c.post(
            f"{PROXY_URL}/internal/v1/proxy/forward",
            json={"integration_id": integration_id, "upstream_url": upstream_url, "method": method},
            headers={"X-MixPay-Service-Key": PROXY_KEY},
            timeout=20.0,
        )
        r.raise_for_status()
        return r.json()


async def payments_get_link(link_id: str) -> dict[str, Any]:
    async with httpx.AsyncClient() as c:
        r = await c.get(f"{PAYMENTS_URL}/v1/payment-links/{link_id}", timeout=10.0)
        r.raise_for_status()
        return r.json()


async def payments_save_session(payload: dict[str, Any]) -> dict[str, Any]:
    async with httpx.AsyncClient() as c:
        r = await c.post(
            f"{PAYMENTS_URL}/internal/v1/checkout/sessions",
            json=payload,
            headers={"X-MixPay-Service-Key": SERVICE_KEY},
            timeout=10.0,
        )
        r.raise_for_status()
        return r.json()


async def payments_patch_session(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    async with httpx.AsyncClient() as c:
        r = await c.patch(
            f"{PAYMENTS_URL}/internal/v1/checkout/sessions/{session_id}",
            json=payload,
            headers={"X-MixPay-Service-Key": SERVICE_KEY},
            timeout=10.0,
        )
        r.raise_for_status()
        return r.json()


async def payments_get_session(session_id: str) -> dict[str, Any]:
    async with httpx.AsyncClient() as c:
        r = await c.get(
            f"{PAYMENTS_URL}/internal/v1/checkout/sessions/{session_id}",
            headers={"X-MixPay-Service-Key": SERVICE_KEY},
            timeout=10.0,
        )
        r.raise_for_status()
        return r.json()
