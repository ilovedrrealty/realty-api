"""Explicit public opt-in; one private confirmation slot, never a digest worker."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from hashlib import sha256
from hmac import compare_digest, new as hmac_new
from html import escape
import json
import re
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import load_only

from config import settings
from models.newsletter import NewsletterSubscription as Subscription
from models.user import User

CONSENT_VERSION = "property_updates_weekly_v1"
CONSENT_SOURCE = "blog_newsletter"
CONSENT_TEXT = {
    "en": "I agree to receive DR property updates and practical guides by email from I Love DR Realty, at most once a week. I can unsubscribe at any time.",
    "es": "Acepto recibir por correo novedades inmobiliarias de la República Dominicana y guías prácticas de I Love DR Realty, como máximo una vez por semana. Puedo cancelar mi suscripción en cualquier momento.",
}
CONSENT_TEXT_SHA256 = {language: sha256(value.encode("utf-8")).hexdigest() for language, value in CONSENT_TEXT.items()}
CONFIRMATION_LIFETIME = timedelta(hours=20)
SEND_INTERVAL = timedelta(minutes=5)
CLAIM_LIFETIME = timedelta(seconds=30)
TRANSPORT = httpx.Timeout(connect=3, read=10, write=5, pool=1)
ABSOLUTE_TRANSPORT_SECONDS = 15
MAX_ACK_BYTES = 16384
COPY = {
    "en": ("Confirm your iLoveDR Realty newsletter signup",
           "Confirm DR property updates and practical guides by email, at most once a week.",
           "Confirm subscription", "Cancel or unsubscribe"),
    "es": ("Confirma tu suscripción al boletín de iLoveDR Realty",
           "Confirma novedades inmobiliarias y guías prácticas por correo, como máximo una vez por semana.",
           "Confirmar suscripción", "Cancelar o darme de baja"),
}


class ConfirmationUnavailable(Exception):
    """No durable subscribe receipt can be returned."""


@dataclass(frozen=True)
class DeliveryOutcome:
    outcome: str
    code: str | None = None
    provider_id: str | None = None


@dataclass(frozen=True)
class Claim:
    row_id: UUID
    nonce: UUID
    reference: UUID
    digest: str
    token: UUID
    body: bytes


def now_utc():
    return datetime.now(timezone.utc)


def newsletter_page():
    url = settings.landing_url.rstrip("/")
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname.encode("idna").decode("ascii") if parsed.hostname else ""
        port = parsed.port
    except (ValueError, UnicodeError):
        raise ConfirmationUnavailable() from None
    if parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment or not parsed.hostname:
        raise ConfirmationUnavailable()
    if (not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label) for label in hostname.split("."))
            or (port is not None and not 1 <= port <= 65535)):
        raise ConfirmationUnavailable()
    if parsed.scheme != "https" and not (parsed.scheme == "http" and settings.environment == "development"
                                         and parsed.hostname in {"localhost", "127.0.0.1"}):
        raise ConfirmationUnavailable()
    return url + "/newsletter/"


def require_intake_configuration():
    # Existing mail/customer flags or merely possessing a key never enable this.
    if not settings.newsletter_intake_enabled or not settings.newsletter_confirmation_delivery_enabled:
        raise ConfirmationUnavailable()
    sender = settings.email_from
    address = parseaddr(sender)[1] if isinstance(sender, str) else ""
    if (not settings.resend_api_key or not settings.jwt_secret or not isinstance(sender, str)
            or not 1 <= len(sender) <= 320 or any(ord(c) < 32 or ord(c) == 127 for c in sender)
            or not re.fullmatch(r"[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+", address)):
        raise ConfirmationUnavailable()
    return newsletter_page()


def action_token(row_id, action, nonce=None):
    message = f"ildr-newsletter:v1:{action}:{row_id}:{nonce or ''}"
    signature = hmac_new(settings.jwt_secret.encode(), message.encode(), sha256).hexdigest()
    return f"{row_id}.{signature}"


def confirmation_message(email, language, row_id, nonce, page):
    confirm = escape(page + "#confirm=" + action_token(row_id, "confirm", nonce), quote=True)
    unsubscribe = escape(page + "#unsubscribe=" + action_token(row_id, "unsubscribe"), quote=True)
    subject, instructions, confirm_label, cancel_label = COPY[language]
    html = (f'<p>{instructions}</p><p><a href="{confirm}">{confirm_label}</a></p>'
            f'<p><a href="{unsubscribe}">{cancel_label}</a></p>')
    return {"from": settings.email_from, "to": [email], "subject": subject, "html": html}


def payload_bytes(payload):
    if (not isinstance(payload, dict) or set(payload) != {"from", "to", "subject", "html"}
            or any(not isinstance(payload[k], str) for k in ("from", "subject", "html"))
            or not isinstance(payload["to"], list) or len(payload["to"]) != 1
            or not isinstance(payload["to"][0], str)):
        raise ValueError("newsletter_payload_shape")
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(raw) > 16384:
        raise ValueError("newsletter_payload_size")
    return raw


async def _exchange(body, reference):
    try:
        async with asyncio.timeout(ABSOLUTE_TRANSPORT_SECONDS):
            async with httpx.AsyncClient(timeout=TRANSPORT, follow_redirects=False, trust_env=False) as client:
                async with client.stream("POST", "https://api.resend.com/emails", content=body, headers={
                    "Authorization": f"Bearer {settings.resend_api_key}", "Content-Type": "application/json",
                    "Idempotency-Key": f"ildr-newsletter-confirm-{reference}",
                }) as response:
                    if not 200 <= response.status_code < 300:
                        return DeliveryOutcome("needs_review", "provider_non_success")
                    if response.headers.get("content-encoding", "identity").lower() not in ("", "identity"):
                        return DeliveryOutcome("needs_review", "provider_encoding")
                    if response.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
                        return DeliveryOutcome("needs_review", "provider_ack_invalid")
                    length = response.headers.get("content-length")
                    if length is not None and (not length.isascii() or not length.isdigit() or int(length) > MAX_ACK_BYTES):
                        return DeliveryOutcome("needs_review", "provider_ack_size")
                    pieces, size = [], 0
                    async for chunk in response.aiter_raw(chunk_size=2048):
                        size += len(chunk)
                        if size > MAX_ACK_BYTES:
                            return DeliveryOutcome("needs_review", "provider_ack_size")
                        pieces.append(chunk)
                    value = json.loads(b"".join(pieces).decode("utf-8"), object_pairs_hook=_unique_pairs)
                    identifier = value.get("id") if isinstance(value, dict) and set(value) == {"id"} else None
                    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,199}", identifier):
                        return DeliveryOutcome("needs_review", "provider_ack_invalid")
                    return DeliveryOutcome("accepted", provider_id=identifier)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        return DeliveryOutcome("known_unsent", "connection_not_established")
    except (httpx.HTTPError, TimeoutError, ValueError, UnicodeError):
        return DeliveryOutcome("needs_review", "provider_outcome_unknown")


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_provider_field")
        result[key] = value
    return result


def send_confirmation(body, reference):
    # Independent final send guard; the durable row preflight runs immediately before this.
    try:
        require_intake_configuration()
    except ConfirmationUnavailable:
        return DeliveryOutcome("known_unsent", "delivery_paused")
    return asyncio.run(_exchange(body, reference))


def _clear_active(row):
    row.confirmation_nonce = None
    row.confirmation_payload = None
    row.confirmation_expires_at = None


def _clear_claim(row):
    row.delivery_claim_token = None
    row.delivery_claim_until = None


def _generation(identifier, email, language, now, page):
    nonce, reference = uuid4(), uuid4()
    payload = confirmation_message(email, language, identifier, nonce, page)
    return dict(language=language, status="pending", consent_at=now, consent_version=CONSENT_VERSION,
                consent_source=CONSENT_SOURCE, consent_text_sha256=CONSENT_TEXT_SHA256[language],
                confirmation_nonce=nonce, confirmation_payload=payload, confirmation_expires_at=now + CONFIRMATION_LIFETIME,
                delivery_reference=reference, delivery_payload_sha256=sha256(payload_bytes(payload)).hexdigest(),
                delivery_outcome="prepared", delivery_attempt_count=0, delivery_first_attempt_at=None,
                delivery_claim_token=None, delivery_claim_until=None, delivery_provider_id=None,
                delivery_error_code=None, last_attempt_at=None, provider_accepted_at=None)


def _prepare(db, email, language, page):
    now = now_utc()
    row = db.scalar(select(Subscription).where(Subscription.email == email).with_for_update())
    if row is None:
        identifier = uuid4()
        db.execute(insert(Subscription).values(id=identifier, email=email, version=0,
            **_generation(identifier, email, language, now, page)).on_conflict_do_nothing(index_elements=[Subscription.email]))
        row = db.scalar(select(Subscription).where(Subscription.email == email).with_for_update())
    if row.suppressed_at or row.status == "subscribed":
        if row.confirmation_expires_at and row.confirmation_expires_at <= now:
            _clear_active(row)
            row.version += 1
        db.commit()
        return None
    if row.delivery_outcome in {"dispatching", "needs_review"}:
        if row.delivery_outcome == "dispatching" and (not row.delivery_claim_until or row.delivery_claim_until <= now):
            row.delivery_outcome, row.delivery_error_code = "needs_review", "claim_expired"
            row.version += 1
        if row.confirmation_expires_at and row.confirmation_expires_at <= now:
            _clear_active(row)
            row.version += 1
        db.commit()
        return None
    if row.last_attempt_at and now - row.last_attempt_at < SEND_INTERVAL:
        db.commit()
        return None
    if row.status == "unsubscribed" or not row.confirmation_nonce or not row.confirmation_expires_at or row.confirmation_expires_at <= now:
        for name, value in _generation(row.id, row.email, language, now, page).items():
            setattr(row, name, value)
        row.version += 1
    if row.delivery_outcome in {"accepted", "recipient_confirmed"} or row.delivery_attempt_count >= 4:
        db.commit()
        return None
    try:
        body = payload_bytes(row.confirmation_payload)
        if sha256(body).hexdigest() != row.delivery_payload_sha256:
            raise ValueError("newsletter_payload_hash")
    except ValueError:
        row.delivery_outcome, row.delivery_error_code = "needs_review", "payload_inconsistent"
        row.version += 1
        db.commit()
        return None
    row.delivery_outcome = "dispatching"
    row.delivery_claim_token, row.delivery_claim_until = uuid4(), now + CLAIM_LIFETIME
    row.delivery_first_attempt_at = row.delivery_first_attempt_at or now
    row.delivery_attempt_count += 1
    row.last_attempt_at = now
    row.version += 1
    claim = Claim(row.id, row.confirmation_nonce, row.delivery_reference, row.delivery_payload_sha256,
                  row.delivery_claim_token, body)
    db.commit()  # The complete request/reference/body/hash and claim precede any HTTP.
    return claim


def _preflight(db, claim):
    row = db.scalar(select(Subscription).where(Subscription.id == claim.row_id).with_for_update())
    owned = row and row.delivery_reference == claim.reference and row.delivery_claim_token == claim.token
    if not owned or row.delivery_outcome != "dispatching":
        db.commit()
        return False
    if not row.delivery_claim_until or row.delivery_claim_until <= now_utc():
        row.delivery_outcome, row.delivery_error_code = "needs_review", "claim_expired"
        row.version += 1
        db.commit()
        return False
    try:
        require_intake_configuration()
        eligible = (row.status == "pending" and not row.suppressed_at and row.confirmation_nonce == claim.nonce
                    and row.confirmation_expires_at and row.confirmation_expires_at > now_utc())
    except ConfirmationUnavailable:
        eligible = False
    if not eligible:
        # This exact in-process owner has not called transport. Never downgrade another hold.
        row.delivery_outcome, row.delivery_error_code = "known_unsent", "preflight_not_dispatched"
        _clear_claim(row)
        row.version += 1
        db.commit()
        return False
    try:
        valid = (payload_bytes(row.confirmation_payload) == claim.body
                 and row.delivery_payload_sha256 == claim.digest and sha256(claim.body).hexdigest() == claim.digest)
    except ValueError:
        valid = False
    if not valid:
        row.delivery_outcome, row.delivery_error_code = "needs_review", "payload_inconsistent"
        row.version += 1
    db.commit()  # No row lock is retained across transport.
    return bool(valid)


def _record_outcome(db, claim, result):
    row = db.scalar(select(Subscription).where(Subscription.id == claim.row_id).with_for_update())
    if (not row or row.delivery_reference != claim.reference or row.delivery_payload_sha256 != claim.digest
            or row.delivery_claim_token != claim.token or row.delivery_outcome == "recipient_confirmed"):
        db.commit()
        return
    row.delivery_outcome, row.delivery_error_code = result.outcome, result.code
    if result.outcome == "accepted":
        row.delivery_provider_id, row.provider_accepted_at = result.provider_id, now_utc()
    if result.outcome != "needs_review":
        _clear_claim(row)
    row.version += 1
    # A late result changes only its matching delivery evidence, never consent or active fields.
    db.commit()


def subscribe(db, *, email, language, consent_version):
    page = require_intake_configuration()  # Before any new-table query, including deduplication.
    if language not in CONSENT_TEXT or consent_version != CONSENT_VERSION:
        raise ConfirmationUnavailable()
    try:
        claim = _prepare(db, email.casefold(), language, page)
    except Exception:
        db.rollback()
        raise ConfirmationUnavailable() from None
    if claim is None:
        return
    try:
        if not _preflight(db, claim):
            return
        try:
            result = send_confirmation(claim.body, claim.reference)
            if (not isinstance(result, DeliveryOutcome)
                    or result.outcome not in {"accepted", "known_unsent", "needs_review"}
                    or (result.outcome == "accepted" and (result.code is not None or not isinstance(result.provider_id, str)
                        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,199}", result.provider_id)))
                    or (result.outcome == "known_unsent" and result.code not in {"connection_not_established", "delivery_paused"})):
                result = DeliveryOutcome("needs_review", "transport_result_invalid")
        except Exception:
            result = DeliveryOutcome("needs_review", "transport_result_unknown")
        _record_outcome(db, claim, result)
    except Exception:
        # Request/claim already committed. Process/DB uncertainty stays dispatching and
        # becomes a hold on a later request; it is never permission to send again.
        db.rollback()


def finish(db, *, action, token):
    if action not in {"confirm", "unsubscribe"}:
        return None
    try:
        identifier = UUID(token.partition(".")[0])
    except (ValueError, AttributeError):
        return None
    row = db.scalar(select(Subscription).where(Subscription.id == identifier).with_for_update())
    if row is None or (action == "confirm" and not row.confirmation_nonce):
        return None
    nonce = row.confirmation_nonce if action == "confirm" else None
    if not compare_digest(token, action_token(row.id, action, nonce)):
        return None
    now = now_utc()
    if action == "confirm":
        if not row.confirmation_expires_at or row.confirmation_expires_at <= now:
            _clear_active(row)
            if row.delivery_outcome == "dispatching":
                row.delivery_outcome, row.delivery_error_code = "needs_review", "confirmation_expired_inflight"
            row.version += 1
            db.commit()
            return None
        if row.suppressed_at or row.status == "unsubscribed":
            return None
        if row.status == "pending":
            row.status, row.subscribed_at = "subscribed", now
            row.delivery_outcome, row.delivery_error_code = "recipient_confirmed", None
            row.confirmation_payload = None
            _clear_claim(row)
            row.version += 1
    elif row.status != "unsubscribed":
        row.status, row.unsubscribed_at = "unsubscribed", now
        _clear_active(row)
        row.version += 1
    status = row.status
    db.commit()
    return status


def _admin(db, actor):
    current = db.scalar(select(User).where(User.id == actor.id).with_for_update().execution_options(populate_existing=True))
    if current is None or current.role != "admin" or current.status != "active" or not current.email_verified:
        raise HTTPException(403, "Admin access required")
    return current


def _metadata(row):
    local, _, domain = row.email.partition("@")
    return dict(id=str(row.id), email_masked=(local[:1] or "*") + "***@" + (domain[:1] or "*") + "***",
                language=row.language, status=row.status, consent_at=row.consent_at,
                consent_version=row.consent_version, delivery_outcome=row.delivery_outcome,
                delivery_attempt_count=row.delivery_attempt_count, last_attempt_at=row.last_attempt_at,
                provider_accepted_at=row.provider_accepted_at, delivery_error_code=row.delivery_error_code,
                suppressed_at=row.suppressed_at, suppression_reason=row.suppression_reason,
                suppressed_by=str(row.suppressed_by) if row.suppressed_by else None, version=row.version)


def admin_page(db, actor, *, limit, offset):
    _admin(db, actor)
    total = db.scalar(select(func.count()).select_from(Subscription))
    rows = db.scalars(select(Subscription).options(load_only(
        Subscription.id, Subscription.email, Subscription.language, Subscription.status, Subscription.consent_at,
        Subscription.consent_version, Subscription.delivery_outcome, Subscription.delivery_attempt_count,
        Subscription.last_attempt_at, Subscription.provider_accepted_at, Subscription.delivery_error_code,
        Subscription.suppressed_at, Subscription.suppression_reason, Subscription.suppressed_by, Subscription.version,
        raiseload=True)).order_by(Subscription.consent_at.desc(), Subscription.id).limit(limit).offset(offset)).all()
    return dict(items=[_metadata(row) for row in rows], total=total, limit=limit, offset=offset)


def suppress(db, actor, identifier, *, expected_version, reason):
    current = _admin(db, actor)
    row = db.scalar(select(Subscription).where(Subscription.id == identifier).with_for_update())
    if row is None:
        raise HTTPException(404, "Newsletter record not found")
    if row.version != expected_version:
        raise HTTPException(409, "Newsletter record changed; refresh before suppressing")
    if row.suppressed_at is None:
        row.suppressed_at, row.suppression_reason, row.suppressed_by = now_utc(), reason, current.id
        _clear_active(row)
        row.version += 1
    result = _metadata(row)
    db.commit()
    return result
