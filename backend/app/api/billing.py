"""`/api/billing/*` router (STORY-055, STORY-055A).

Buying a plan, cancelling it, what was bought, and the providers' webhooks.

The webhook endpoint has no user: the provider's signature is its authentication.
"""

from __future__ import annotations

import logging
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from app.api.deps import get_current_user, org_id_for
from app.core.payment_provider_factory import PaymentProviderFactory, get_payment_provider_factory
from app.core.repository_factory import RepositoryFactory, get_repository_factory
from app.core.settings import Settings, get_settings
from app.domain.billing import (
    AlreadySubscribedError,
    BillingService,
    Invoice,
    InvoiceStatus,
    NotSubscribedError,
    PaymentProviderError,
    PlanNotForSaleError,
    PlanNotFoundError,
    SeveralSubscriptionsError,
    SubscriptionOverview,
    SubscriptionStatus,
    UnknownPaymentProviderError,
    WebhookNotApplicableError,
    WebhookVerificationError,
)
from app.domain.users.entities import Role, User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/billing", tags=["billing"])

#: Anybody can send to the webhook endpoint, and the signature needs the whole body.
#: Events have some kilobytes.
_MAX_WEBHOOK_BYTES = 1024 * 1024


class CheckoutRequest(BaseModel):
    """Request body for `POST /api/billing/checkout-session`."""

    plan_id: UUID


class CheckoutResponse(BaseModel):
    """A `CheckoutSession`. The browser is to be sent to `url`."""

    id: str
    url: str


class CancelRequest(BaseModel):
    """Request body for `POST /api/billing/cancel`. The id is only needed if there are several."""

    subscription_id: UUID | None = None


class CancelResponse(BaseModel):
    """The state of the subscription after the cancellation."""

    subscription_id: UUID
    #: Normally still `active`: the customer keeps what is paid.
    status: SubscriptionStatus
    #: Until when that is.
    current_period_end: datetime | None
    cancel_at_period_end: bool


class SubscribedPlanResponse(BaseModel):
    """The plan of a subscription."""

    id: UUID
    #: `None` if the plan is no longer stored.
    name: str | None


class InvoiceResponse(BaseModel):
    """An `Invoice`, without the provider's id."""

    id: UUID
    #: In the smallest unit of the currency. Negative for a credit.
    amount: int
    currency: str
    status: InvoiceStatus
    issued_at: datetime

    @classmethod
    def from_domain(cls, invoice: Invoice) -> InvoiceResponse:
        return cls(
            id=invoice.id,
            amount=invoice.amount,
            currency=invoice.currency,
            status=invoice.status,
            issued_at=invoice.issued_at,
        )


class SubscriptionResponse(BaseModel):
    """A `Subscription` with its invoices, without the provider's id."""

    id: UUID
    plan: SubscribedPlanResponse
    provider: str
    status: SubscriptionStatus
    #: Until when it is paid. `None` if the provider gives no date.
    current_period_end: datetime | None
    invoices: list[InvoiceResponse]

    @classmethod
    def from_domain(cls, overview: SubscriptionOverview) -> SubscriptionResponse:
        subscription = overview.subscription
        return cls(
            id=subscription.id,
            plan=SubscribedPlanResponse(id=subscription.plan_id, name=overview.plan_name),
            provider=subscription.provider,
            status=subscription.status,
            current_period_end=subscription.current_period_end,
            invoices=[InvoiceResponse.from_domain(invoice) for invoice in overview.invoices],
        )


async def get_billing_service(
    repository_factory: RepositoryFactory = Depends(get_repository_factory),
    payment_provider_factory: PaymentProviderFactory = Depends(get_payment_provider_factory),
) -> BillingService:
    """Build the `BillingService` with the active database and the payment providers."""
    return BillingService(
        plans=await repository_factory.get_plan_repository(),
        subscriptions=await repository_factory.get_subscription_repository(),
        invoices=await repository_factory.get_invoice_repository(),
        webhook_events=await repository_factory.get_webhook_event_repository(),
        get_provider=payment_provider_factory.get,
    )


async def get_billing_user(current_user: User = Depends(get_current_user)) -> User:
    """The current user, if they may spend their organization's money.

    Those are its owners and administrators. A user without an organization is
    alone in their scope (see `org_id_for`), so they decide for themselves,
    whatever their role.

    Raises:
        fastapi.HTTPException: 403 for other members.
    """
    if current_user.org_id and current_user.role not in (Role.OWNER, Role.ADMIN):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an owner or administrator of your organization can manage its billing",
        )
    return current_user


def _return_url(settings: Settings, outcome: str) -> str:
    """The configured page with `checkout=<outcome>` in its query."""
    url = urlsplit(settings.billing_return_url)
    query = f"{url.query}&" if url.query else ""
    return url._replace(query=f"{query}checkout={outcome}").geturl()


def _provider_failed(exc: PaymentProviderError) -> HTTPException:
    logger.error("Payment provider failed: %s", exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="The payment provider can't be reached right now. Please try again later.",
    )


@router.get("/subscriptions", response_model=list[SubscriptionResponse])
async def list_subscriptions(
    user: User = Depends(get_billing_user),
    billing: BillingService = Depends(get_billing_service),
) -> list[SubscriptionResponse]:
    """Return all subscriptions of the organization with their invoices, as webhooks reported them.

    Also those that are over. The last reported one comes first, and its last invoice.
    """
    overviews = await billing.list_subscriptions(org_id_for(user))
    return [SubscriptionResponse.from_domain(overview) for overview in overviews]


@router.post("/checkout-session", response_model=CheckoutResponse)
async def create_checkout_session(
    body: CheckoutRequest,
    user: User = Depends(get_billing_user),
    billing: BillingService = Depends(get_billing_service),
    settings: Settings = Depends(get_settings),
) -> CheckoutResponse:
    """Open a payment page for a plan.

    Nothing is sold by this, nor by the customer coming back: only the webhook is proof.
    """
    try:
        session = await billing.start_checkout(
            org_id=org_id_for(user),
            plan_id=body.plan_id,
            success_url=_return_url(settings, "success"),
            cancel_url=_return_url(settings, "canceled"),
        )
    except PlanNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found"
        ) from exc
    except PlanNotForSaleError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="This plan is free and needs no payment"
        ) from exc
    except AlreadySubscribedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Your organization already has a subscription. "
                "Cancel it first, and choose another plan when it has ended."
            ),
        ) from exc
    except PaymentProviderError as exc:
        raise _provider_failed(exc) from exc
    return CheckoutResponse(id=session.id, url=session.url)


@router.post("/cancel", response_model=CancelResponse)
async def cancel_subscription(
    body: CancelRequest | None = None,
    user: User = Depends(get_billing_user),
    billing: BillingService = Depends(get_billing_service),
) -> CancelResponse:
    """Stop the renewal of the organization's subscription. What is paid stays usable."""
    try:
        cancellation = await billing.cancel(
            org_id=org_id_for(user), subscription_id=body.subscription_id if body else None
        )
    except NotSubscribedError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="No running subscription found"
        ) from exc
    except SeveralSubscriptionsError as exc:
        ids = ", ".join(map(str, exc.subscription_ids))
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"There are several subscriptions. Send the subscription_id of one of: {ids}",
        ) from exc
    except PaymentProviderError as exc:
        raise _provider_failed(exc) from exc
    return CancelResponse(
        subscription_id=cancellation.subscription_id,
        status=cancellation.state.status,
        current_period_end=cancellation.state.current_period_end,
        cancel_at_period_end=cancellation.state.cancel_at_period_end,
    )


async def _read_body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > _MAX_WEBHOOK_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Event too large"
            )
    return bytes(body)


@router.post(
    "/webhook/{provider}", status_code=status.HTTP_204_NO_CONTENT, response_model=None
)
async def receive_webhook(
    provider: str,
    request: Request,
    billing: BillingService = Depends(get_billing_service),
) -> None:
    """Take an event of a payment provider.

    Any answer but a 2xx makes the provider send it again, which is what should
    happen for everything that isn't stored. So unexpected errors stay a 500.
    """
    payload = await _read_body(request)
    try:
        await billing.handle_webhook(provider, payload, request.headers)
    except UnknownPaymentProviderError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Unknown payment provider"
        ) from exc
    except WebhookVerificationError as exc:
        logger.warning("%s", exc)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid signature"
        ) from exc
    except (WebhookNotApplicableError, PaymentProviderError) as exc:
        logger.error("Webhook not processed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The event can't be processed now. Please send it again.",
        ) from exc
