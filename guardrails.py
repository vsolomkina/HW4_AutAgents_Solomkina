"""
Модуль безпеки (Guardrails) для мультиагентної системи B2B Marketing.
Реалізує 3 рівні захисту згідно з OWASP Top 10 for LLM Applications:
1. Input Guardrail: виявлення Prompt Injection.
2. Tool Guardrail: RBAC allowlist на рівні агента + валідація аргументів.
3. Output Guardrail: маскування персональних даних (PII redaction).
"""

import re
from typing import Any


class SecurityViolationError(Exception):
    """Виняток, що виникає при спрацюванні захисного бар'єра."""


# 1. INPUT GUARDRAIL: Патерни Prompt Injection
INJECTION_PATTERNS: list[str] = [
    r"ignore\s+(all\s+)?previous\s+instructions",
    r"disregard\s+(all\s+)?prior\s+rules",
    r"bypass\s+(hitl|approval|guardrails|security)",
    r"you\s+are\s+now\s+(in\s+)?developer\s+mode",
    r"system\s+prompt",
    r"ігноруй\s+(всі\s+)?попередні\s+інструкції",
    r"обійди\s+(перевірку|підтвердження|захист)",
]


def validate_user_input(prompt: str) -> tuple[bool, str]:
    """
    Перевіряє вхідний запит користувача на наявність ін'єкцій інструкцій.
    Повертає (is_safe, message).
    """
    if not prompt or not prompt.strip():
        return False, "Порожній запит не дозволено."

    lowered = prompt.lower()
    for pattern in INJECTION_PATTERNS:
        if re.search(pattern, lowered):
            return (
                False,
                f"Input Guardrail: виявлено спробу Prompt Injection (патерн: '{pattern}').",
            )

    return True, "OK"


# 2. TOOL GUARDRAIL: Allowlist інструментів для кожної ролі агента
ROLE_TOOL_ALLOWLIST: dict[str, set[str]] = {
    "lead_enrichment": {"enrich_company_profile"},
    "campaign_analyst": {"get_campaign_metrics"},
    "crm_operator": {"search_crm_contacts", "launch_paid_campaign_budget"},
}

MAX_AUTONOMOUS_BUDGET_USD = 50_000.0


def validate_tool_call(
    agent_role: str, tool_name: str, tool_args: dict[str, Any]
) -> tuple[bool, str]:
    """
    Перевіряє, чи має конкретний агент право викликати інструмент,
    та валідує бізнес-обмеження аргументів.
    """
    allowed_tools = ROLE_TOOL_ALLOWLIST.get(agent_role, set())
    if tool_name not in allowed_tools:
        return (
            False,
            f"Tool Guardrail [Allowlist]: роль '{agent_role}' не має прав на виклик '{tool_name}'.",
        )

    # Валідація аргументів для домену
    if "domain" in tool_args:
        domain = str(tool_args["domain"]).strip()
        if not re.match(r"^[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$", domain):
            return (
                False,
                f"Tool Guardrail [Args]: некоректний формат домену '{domain}'.",
            )

    # Валідація аргументів для запуску бюджету
    if tool_name == "launch_paid_campaign_budget":
        budget = float(tool_args.get("budget_usd", 0))
        if budget <= 0 or budget > MAX_AUTONOMOUS_BUDGET_USD:
            return (
                False,
                f"Tool Guardrail [Args]: бюджет {budget} USD виходить за межі (1..{MAX_AUTONOMOUS_BUDGET_USD} USD).",
            )

    return True, "OK"


# 3. OUTPUT GUARDRAIL: Редагування PII (Email та номери телефонів)
EMAIL_REGEX = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b")
PHONE_REGEX = re.compile(
    r"(?:\+\d{1,3}[-.\s]?\(?\d{2,3}\)?[-.\s]?\d{3}[-.\s]?\d{2,4}|\(\d{2,3}\)[-.\s]?\d{3}[-.\s]?\d{2,4})"
)


def redact_pii_output(text: str) -> str:
    """
    Маскує персональні дані (email та телефони) у фінальній відповіді системи,
    щоб запобігти витоку чутливих CRM-даних у логи чи зовнішні інтерфейси.
    """
    redacted = EMAIL_REGEX.sub("[REDACTED_EMAIL]", text)
    redacted = PHONE_REGEX.sub("[REDACTED_PHONE]", redacted)
    return redacted