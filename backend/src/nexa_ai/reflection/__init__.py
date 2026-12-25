"""Nexa-AI Verification & Self-Correction module (`reflection`)."""

from nexa_ai.reflection.verification import (
    TurnVerificationResult,
    VerificationIssue,
    VerificationSeverity,
    VerificationStatus,
    build_self_correction_request,
    qualify_turn_response,
    verify_turn_response,
)

MODULE_STATUS = "active"

__all__ = [
    "MODULE_STATUS",
    "TurnVerificationResult",
    "VerificationIssue",
    "VerificationSeverity",
    "VerificationStatus",
    "build_self_correction_request",
    "qualify_turn_response",
    "verify_turn_response",
]
