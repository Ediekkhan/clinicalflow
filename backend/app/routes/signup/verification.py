from __future__ import annotations

from fastapi import APIRouter

from app.routes.helpers import *  # noqa: F403

router = APIRouter(prefix="/api/v1")


@router.post("/signup/verify-phone", response_model=SignupApplicationResponse)
async def verify_signup_phone(
    payload: SignupVerificationRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> SignupApplicationResponse:
    await enforce_rate_limit(request, "signup-verify-phone", settings.auth_rate_limit)
    return await _verify_patient(payload, response, session, "PHONE_OTP")


@router.post("/signup/verify-email", response_model=SignupApplicationResponse)
async def verify_signup_email(
    payload: SignupVerificationRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> SignupApplicationResponse:
    await enforce_rate_limit(request, "signup-verify-email", settings.auth_rate_limit)
    return await _verify_patient(payload, response, session, "EMAIL_OTP")


@router.post("/signup/resend-email", status_code=202)
async def resend_signup_email(
    payload: SignupVerificationResendRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    await enforce_rate_limit(request, "signup-resend-email", 5)
    application = await session.get(SignupApplication, payload.application_id)
    if (
        not application
        or application.application_type != "patient"
        or application.status != "EMAIL_VERIFICATION_REQUIRED"
        or not application.email
    ):
        raise HTTPException(status_code=404, detail="Signup application not found")

    latest = await session.scalar(
        select(VerificationEvent)
        .where(
            VerificationEvent.signup_application_id == application.id,
            VerificationEvent.event_type == "EMAIL_OTP",
        )
        .order_by(VerificationEvent.created_at.desc())
    )
    if latest and latest.created_at.replace(tzinfo=UTC) > utc_now() - timedelta(
        seconds=60
    ):
        raise HTTPException(
            status_code=429,
            detail="Wait 60 seconds before requesting another verification code",
        )

    await session.execute(
        update(VerificationEvent)
        .where(
            VerificationEvent.signup_application_id == application.id,
            VerificationEvent.event_type == "EMAIL_OTP",
            VerificationEvent.status == "PENDING",
        )
        .values(status="REVOKED")
    )
    verification_code = f"{secrets.randbelow(1_000_000):06d}"
    session.add(
        VerificationEvent(
            signup_application_id=application.id,
            event_type="EMAIL_OTP",
            status="PENDING",
            token_hash=token_hash(verification_code),
            expires_at=utc_now() + timedelta(minutes=10),
        )
    )
    session.add(
        OutboxEvent(
            tenant_id=uuid.UUID(settings.operational_tenant_id),
            aggregate_type="SignupApplication",
            aggregate_id=application.id,
            event_type="patient.email_verification_requested",
            recipient_user_id=None,
            payload_json=json.dumps(
                {
                    "channel": "EMAIL",
                    "recipient": application.email,
                    "message": f"Your ClinicalFlow verification code is {verification_code}. It expires in 10 minutes.",
                    "subject": "Verify your ClinicalFlow email",
                    "sender": settings.email_from_address,
                }
            ),
            classification="RESTRICTED",
            status="PENDING",
        )
    )
    await session.commit()
    return {"status": "verification_code_queued"}


@router.get("/signup/status/{application_id}", response_model=SignupApplicationResponse)
async def signup_status(
    application_id: uuid.UUID, session: AsyncSession = Depends(get_db)
) -> SignupApplicationResponse:
    application = await session.get(SignupApplication, application_id)
    if not application:
        raise HTTPException(status_code=404, detail="Signup application not found")
    return SignupApplicationResponse(
        id=application.id,
        reference=application.reference,
        application_type=application.application_type,
        onboarding_type=application.onboarding_type,
        status=application.status,
        submitted_at=application.submitted_at,
        login_path=SIGNUP_LOGIN_PATHS[application.application_type],
        dashboard_path=(
            SIGNUP_DASHBOARD_PATHS[application.application_type]
            if application.status == "ACTIVE"
            else None
        ),
    )
