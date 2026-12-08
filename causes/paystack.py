"""
Paystack API integration helpers.

Uses `requests` (not urllib): Paystack sits behind Cloudflare, which blocks the
default Python-urllib client signature with error 1010.
"""
import hashlib
import hmac
import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

PAYSTACK_API_BASE = 'https://api.paystack.co'
_HEADERS_UA = 'JCF-App/1.0 (+https://jancosmicfoundation.org)'


def _get_secret_key():
    key = getattr(settings, 'PAYSTACK_SECRET_KEY', '')
    if not key:
        raise ValueError('PAYSTACK_SECRET_KEY is not configured')
    return key


def _headers():
    return {
        'Authorization': f'Bearer {_get_secret_key()}',
        'Content-Type': 'application/json',
        'User-Agent': _HEADERS_UA,
    }


# The payment channels the app may ask the checkout to open on (D-66,
# D-230). Paystack's own names.
CHANNELS = ('mobile_money', 'card')


def initialize_transaction(email, amount_pesewas, reference=None,
                           metadata=None, callback_url=None,
                           channels=None) -> dict | None:
    """
    Initialize a Paystack transaction (server-side; secret stays here).
    Returns {authorization_url, access_code, reference} on success, else None.

    `channels` limits the hosted page to those payment methods (e.g.
    ['mobile_money']), so it opens on the one the member chose; unknown
    names are dropped. `callback_url` is where Paystack sends the browser
    when the payment is done (the app's in-app checkout closes there).
    https://paystack.com/docs/api/transaction/#initialize
    """
    payload = {
        'email': email,
        'amount': int(amount_pesewas),
        'currency': 'GHS',
    }
    if reference:
        payload['reference'] = reference
    if metadata:
        payload['metadata'] = metadata
    if callback_url:
        payload['callback_url'] = callback_url
    if channels:
        allowed = [c for c in channels if c in CHANNELS]
        if allowed:
            payload['channels'] = allowed

    try:
        resp = requests.post(
            f'{PAYSTACK_API_BASE}/transaction/initialize',
            json=payload, headers=_headers(), timeout=20,
        )
        body = resp.json()
    except (requests.RequestException, ValueError):
        logger.exception('Paystack initialize failed')
        return None

    if body.get('status') is True:
        return body['data']
    logger.warning('Paystack initialize: %s', body.get('message'))
    return None


def verify_transaction(reference: str, failure: dict | None = None) -> dict | None:
    """
    Verify a transaction with Paystack.
    Returns the full `data` dict on success, or None on failure.

    When the transaction exists but is not successful and `failure` is a
    dict, it is filled with what Paystack said: `status` (failed,
    abandoned, reversed, ongoing, pending, ...), `gateway_response` (the
    bank's or network's words, e.g. "Declined") and `channel`. Left empty
    when Paystack could not be reached.
    https://paystack.com/docs/api/transaction/#verify
    """
    try:
        resp = requests.get(
            f'{PAYSTACK_API_BASE}/transaction/verify/{reference}',
            headers=_headers(), timeout=20,
        )
        body = resp.json()
    except (requests.RequestException, ValueError):
        logger.exception('Paystack verify request failed for ref=%s', reference)
        return None

    data = body.get('data') if isinstance(body.get('data'), dict) else {}
    if body.get('status') is True and data.get('status') == 'success':
        return data

    if failure is not None and body.get('status') is True and data.get('status'):
        failure.update({
            'status': str(data.get('status') or ''),
            'gateway_response': str(data.get('gateway_response') or '')[:255],
            'channel': str(data.get('channel') or ''),
        })

    logger.warning(
        'Paystack verify: transaction %s not successful — status=%s',
        reference,
        data.get('status'),
    )
    return None


def validate_webhook_signature(payload: bytes, signature: str) -> bool:
    """
    Validate the X-Paystack-Signature header using HMAC SHA-512.
    """
    expected = hmac.new(
        _get_secret_key().encode(),
        payload,
        digestmod=hashlib.sha512,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


# --- Plans and subscriptions (monthly giving, 18.13–18.16, D-66) ---------

def _call(method, path, payload=None):
    """One Paystack call -> its `data`, or None (logged) when it failed."""
    try:
        resp = requests.request(
            method, f'{PAYSTACK_API_BASE}{path}',
            json=payload, headers=_headers(), timeout=20,
        )
        body = resp.json()
    except (requests.RequestException, ValueError):
        logger.exception('Paystack %s %s failed', method, path)
        return None
    if body.get('status') is True:
        return body.get('data') if body.get('data') is not None else {}
    logger.warning('Paystack %s %s: %s', method, path, body.get('message'))
    return None


def create_plan(name, amount_pesewas, interval='monthly') -> dict | None:
    """POST /plan -> {plan_code, …}. One plan per monthly amount is kept by
    `causes.monthly.plan_code_for`, so a partner's amount change never moves
    anyone else's gift.
    https://paystack.com/docs/api/plan/#create"""
    return _call('POST', '/plan', {
        'name': name, 'interval': interval,
        'amount': int(amount_pesewas), 'currency': 'GHS',
    })


def create_subscription(customer, plan_code, authorization_code,
                        start_date=None) -> dict | None:
    """POST /subscription -> {subscription_code, email_token, …}.
    `start_date` (ISO 8601) is the first charge; the same day each month
    after that.
    https://paystack.com/docs/api/subscription/#create"""
    payload = {'customer': customer, 'plan': plan_code,
               'authorization': authorization_code}
    if start_date:
        payload['start_date'] = start_date
    return _call('POST', '/subscription', payload)


def disable_subscription(code, email_token) -> bool:
    """POST /subscription/disable. True when Paystack stopped it.
    https://paystack.com/docs/api/subscription/#disable"""
    return _call('POST', '/subscription/disable',
                 {'code': code, 'token': email_token}) is not None


def fetch_subscription(code) -> dict | None:
    """GET /subscription/:code (email_token, next_payment_date, status)."""
    return _call('GET', f'/subscription/{code}')


def subscription_manage_link(code) -> str | None:
    """GET /subscription/:code/manage/link -> Paystack's own page where the
    partner changes the card (JCF never sees it)."""
    data = _call('GET', f'/subscription/{code}/manage/link')
    return (data or {}).get('link') or None
