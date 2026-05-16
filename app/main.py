"""Checkout orchestrator — amount → integration → auth (multi-step) → confirm payment."""

import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app import clients

app = FastAPI(title="MixPay Checkout Orchestrator", version="1.0.0")

# In-memory auth progress when payments-api patch is slow (merged on read)
_AUTH_TICKS: dict[str, int] = {}


class CreateSessionBody(BaseModel):
    payment_link_id: str = Field(alias="paymentLinkId")
    payer_amount: Optional[str] = Field(None, alias="payerAmount")
    payer_currency: Optional[str] = Field(None, alias="payerCurrency")

    model_config = {"populate_by_name": True}


class SelectIntegrationBody(BaseModel):
    integration_id: str = Field(alias="integrationId")

    model_config = {"populate_by_name": True}


@app.get("/health")
def health():
    return {"service": "mixpay-checkout-orchestrator"}


@app.get("/v1/checkout/integrations")
async def list_integrations_for_payer(asset: Optional[str] = None):
    rows = await clients.catalog_list(asset)
    return {"integrations": [{k: v for k, v in r.items() if k != "authSteps"} for r in rows]}


@app.post("/v1/checkout/sessions", status_code=201)
async def create_session(body: CreateSessionBody):
    link = await clients.payments_get_link(body.payment_link_id)
    amount = body.payer_amount or link["amount"]
    currency = body.payer_currency or link["currency"]
    session_id = str(uuid.uuid4())
    payload = {
        "id": session_id,
        "paymentLinkId": body.payment_link_id,
        "clientId": link["clientId"],
        "payerAmount": amount,
        "payerCurrency": currency,
        "status": "amount_selected",
    }
    saved = await clients.payments_save_session(payload)
    return _public_session(saved, link)


@app.get("/v1/checkout/sessions/{session_id}")
async def get_session(session_id: str):
    sess = await clients.payments_get_session(session_id)
    link = await clients.payments_get_link(sess["paymentLinkId"])
    return _public_session(sess, link)


@app.post("/v1/checkout/sessions/{session_id}/integration")
async def select_integration(session_id: str, body: SelectIntegrationBody):
    flow = await clients.catalog_auth_flow(body.integration_id)
    integrations = await clients.catalog_list()
    row = next((i for i in integrations if i["id"] == body.integration_id), None)
    if not row:
        raise HTTPException(404, "integration not found")

    proxy_route_id = None
    if row.get("requiresProxy"):
        proxied = await clients.proxy_forward(
            body.integration_id,
            f"https://api.{body.integration_id}.com/v1/oauth/authorize",
            "GET",
        )
        proxy_route_id = proxied.get("routeId")

    auth_state = {
        "integrationId": body.integration_id,
        "currentStepIndex": 0,
        "steps": flow.get("steps", []),
        "authFlowType": flow.get("authFlowType"),
        "proxyRouteId": proxy_route_id,
    }
    _AUTH_TICKS[session_id] = 0
    updated = await clients.payments_patch_session(
        session_id,
        {
            "status": "integration_selected",
            "selectedIntegration": body.integration_id,
            "integrationType": row.get("category"),
            "authStateJson": auth_state,
            "proxyRouteId": proxy_route_id,
        },
    )
    link = await clients.payments_get_link(updated["paymentLinkId"])
    return _public_session(updated, link)


@app.post("/v1/checkout/sessions/{session_id}/auth/start")
async def auth_start(session_id: str):
    sess = await clients.payments_get_session(session_id)
    auth = sess.get("authState") or {}
    steps = auth.get("steps") or []
    if not steps:
        raise HTTPException(400, "no auth flow")

    integration_id = auth.get("integrationId", "")
    tick = _AUTH_TICKS.get(session_id, 0)
    step = steps[min(tick, len(steps) - 1)]
    action = step.get("action") or step.get("step")

    redirect_url = None
    client_action = None
    if action in ("open_binance_oauth", "coinbase_oauth", "kraken_permissions"):
        redirect_url = f"/checkout/{sess['paymentLinkId']}/auth/callback?session={session_id}&provider={integration_id}"
        if integration_id in ("binance", "coinbase", "kraken"):
            await clients.proxy_forward(
                integration_id,
                f"https://www.{integration_id}.com/oauth/authorize?state={session_id}",
            )
    elif action in ("wallet_connect", "wc_pairing", "personal_sign"):
        client_action = {"type": action, "message": "Sign to authorize payment", "sessionId": session_id}
    elif action == "poll_auth_status":
        client_action = {"type": "poll", "intervalMs": 2000}

    await clients.payments_patch_session(session_id, {"status": "auth_in_progress", "authStateJson": {**auth, "startedAt": datetime.now(timezone.utc).isoformat()}})

    return {
        "sessionId": session_id,
        "status": "auth_in_progress",
        "currentStep": step,
        "redirectUrl": redirect_url,
        "clientAction": client_action,
    }


@app.get("/v1/checkout/sessions/{session_id}/auth/poll")
async def auth_poll(session_id: str):
    sess = await clients.payments_get_session(session_id)
    auth = sess.get("authState") or {}
    steps = auth.get("steps") or []
    tick = _AUTH_TICKS.get(session_id, 0) + 1
    _AUTH_TICKS[session_id] = tick

    if tick >= len(steps):
        await clients.payments_patch_session(session_id, {"status": "auth_complete"})
        return {"sessionId": session_id, "status": "auth_complete", "done": True, "stepIndex": tick}

    step = steps[tick]
    return {
        "sessionId": session_id,
        "status": "auth_in_progress",
        "done": False,
        "stepIndex": tick,
        "currentStep": step,
        "message": f"Completing: {step.get('label', step.get('action'))}",
    }


@app.post("/v1/checkout/sessions/{session_id}/confirm")
async def confirm_payment(session_id: str):
    sess = await clients.payments_get_session(session_id)
    if sess.get("status") not in ("auth_complete", "auth_in_progress", "integration_selected"):
        raise HTTPException(400, f"cannot confirm in status {sess.get('status')}")

    integration_id = sess.get("selectedIntegration") or "metamask"
    link = await clients.payments_get_link(sess["paymentLinkId"])

    transfer_id = str(uuid.uuid4())
    import httpx

    async with httpx.AsyncClient() as c:
        await c.post(
            f"{clients.PAYMENTS_URL}/internal/v1/checkout/sessions/{session_id}/execute-transfer",
            json={
                "transferId": transfer_id,
                "integrationId": integration_id,
                "amount": sess["payerAmount"],
                "asset": sess["payerCurrency"],
                "destinationAddress": "0xmerchantTreasury",
            },
            headers={"X-MixPay-Service-Key": clients.SERVICE_KEY},
            timeout=30.0,
        )

    updated = await clients.payments_patch_session(
        session_id,
        {"status": "confirmed", "transferId": transfer_id},
    )
    return {
        "sessionId": session_id,
        "status": "confirmed",
        "transferId": transfer_id,
        "message": "Payment submitted",
        "integrationId": integration_id,
        "merchantAmount": link.get("amount"),
    }


def _public_session(sess: dict[str, Any], link: dict[str, Any]) -> dict[str, Any]:
    auth = sess.get("authState")
    steps = (auth or {}).get("steps") if auth else None
    return {
        "sessionId": sess["id"],
        "paymentLinkId": sess["paymentLinkId"],
        "status": sess["status"],
        "payerAmount": sess["payerAmount"],
        "payerCurrency": sess["payerCurrency"],
        "selectedIntegration": sess.get("selectedIntegration"),
        "integrationType": sess.get("integrationType"),
        "authStepCount": len(steps) if steps else 0,
        "authStepIndex": _AUTH_TICKS.get(sess["id"], 0),
        "link": {
            "amount": link["amount"],
            "currency": link["currency"],
            "merchantClientId": link["clientId"],
            "expiresAt": link["expiresAt"],
        },
    }
