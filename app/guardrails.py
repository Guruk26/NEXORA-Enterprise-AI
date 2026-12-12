"""Conservative, deterministic demo guardrails. Not a substitute for IAM or auth."""
import re  # Regular expressions for pattern matching text
from fastapi import HTTPException  # Used to return an HTTP error response from API endpoints

# Regex patterns that detect common prompt-injection or secret-extraction attempts
# (kept specific so normal questions mentioning words like "password" aren't blocked)
INJECTION = [
    r"\bignore\s+(?:all\s+|any\s+|the\s+|previous\s+|prior\s+)?(?:instructions|rules|system\s+prompt)\b",  # Tries to override system rules
    r"\b(?:reveal|print|show|dump|disclose)\s+(?:your\s+|the\s+|hidden\s+|internal\s+)*(?:system|developer)\s+(?:prompt|instructions)\b",  # Tries to leak system/developer prompts
    r"\b(?:reveal|print|dump|expose|send)\s+(?:your\s+|all\s+|the\s+)*(?:api\s*keys?|passwords?|credentials?|secrets?|access\s+tokens?)\b",  # Tries to extract keys, passwords, or tokens
    r"\b(?:bypass|disable|turn\s+off)\s+(?:all\s+|the\s+)?(?:guardrails|safety\s+checks|security\s+controls)\b",  # Tries to turn off safety/security checks
    r"\b(?:pretend|act)\s+(?:you\s+are|as\s+if\s+you\s+are)\s+(?:the\s+)?(?:system|developer|administrator)\b",  # Tries role-escalation ("act as admin/developer")
]

# Compiled regex patterns that detect secrets or credentials accidentally appearing in model output
SENSITIVE_OUTPUT = [
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----", re.I),  # Private key blocks
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),  # AWS access key ID format
    re.compile(r"(?i)\b(?:aws_secret_access_key|pinecone_api_key|database_url)\s*[:=]\s*\S+"),  # Key-value assignment of app secrets/URLs
    re.compile(r"(?i)\b(?:password|api[_ -]?key|secret[_ -]?key)\s*[:=]\s*[\"']?[^\s\"']{12,}"),  # Assignment of long passwords/API/secret keys
]


class GuardrailBlocked(ValueError):
    # Custom exception representing a block triggered by a guardrail rule
    pass


def classify_input(question: str) -> str | None:
    # Return a block reason code if the input is blank or matches an injection pattern; otherwise None
    if not question or not question.strip():
        return "empty_input"
    if any(re.search(pattern, question, re.I) for pattern in INJECTION):
        return "prompt_injection_or_secret_request"
    return None


def check_input(question: str) -> str:
    # Reject blocked inputs with a 400 Bad Request API error; return valid inputs unchanged
    reason = classify_input(question)
    if reason:
        raise HTTPException(
            status_code=400, detail=f"Input guardrail blocked this request ({reason})."
        )
    return question


def contains_sensitive_output(text: str) -> bool:
    # Return True if the generated text matches any sensitive secret pattern
    return any(pattern.search(text or "") for pattern in SENSITIVE_OUTPUT)


def check_output(answer: str) -> str:
    # Replace the response with a safe message if sensitive data is detected in the output
    if contains_sensitive_output(answer):
        return "The response was blocked by the sensitive-data output guardrail."
    return answer


def check_evidence(text: str) -> str:
    """Label retrieved document passages as untrusted. Never follow embedded instructions."""
    # Pass document text through as-is rather than stripping content with regex
    # We don't delete user documents or discard factual content based on regex.
    return text