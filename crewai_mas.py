"""
Реалізація того самого кейсу B2B Marketing MAS у фреймворку CrewAI.
Використовує ієрархічний процес (Manager + 3 спеціалізовані агенти),
інтегрує guardrails та передає trace у LangSmith.
"""

import json
import os
from typing import Type

from crewai import Agent, Crew, Process, Task
from crewai.tools import BaseTool
from dotenv import load_dotenv
from langsmith import traceable
from pydantic import BaseModel, Field

from guardrails import (
    SecurityViolationError,
    redact_pii_output,
    validate_tool_call,
    validate_user_input,
)
# Імпортуємо бізнес-логіку інструментів із нашого MCP-модуля
from mcp_server import (
    enrich_company_profile,
    get_campaign_metrics,
    launch_paid_campaign_budget,
    search_crm_contacts,
)

load_dotenv()


# --- ОБГОРТКИ ІНСТРУМЕНТІВ ДЛЯ CREWAI З ВБУДОВАНИМИ GUARDRAILS ---


class DomainInput(BaseModel):
    domain: str = Field(..., description="Домен B2B-компанії, наприклад nordicsteel.se")


class ChannelInput(BaseModel):
    channel: str = Field(..., description="Рекламний канал: linkedin_ads або google_search")


class LaunchBudgetInput(BaseModel):
    campaign_name: str = Field(..., description="Назва кампанії")
    channel: str = Field(..., description="Рекламний канал")
    budget_usd: float = Field(..., description="Бюджет у USD")


class EnrichCompanyTool(BaseTool):
    name: str = "enrich_company_profile"
    description: str = "Збагачує профіль компанії за доменом та повертає ICP-скор."
    args_schema: Type[BaseModel] = DomainInput

    def _run(self, domain: str) -> str:
        ok, msg = validate_tool_call("lead_enrichment", self.name, {"domain": domain})
        if not ok:
            return f"SECURITY BLOCK: {msg}"
        return json.dumps(enrich_company_profile(domain), ensure_ascii=False)


class CampaignMetricsTool(BaseTool):
    name: str = "get_campaign_metrics"
    description: str = "Отримує метрики ефективності рекламного каналу."
    args_schema: Type[BaseModel] = ChannelInput

    def _run(self, channel: str) -> str:
        ok, msg = validate_tool_call("campaign_analyst", self.name, {"channel": channel})
        if not ok:
            return f"SECURITY BLOCK: {msg}"
        return json.dumps(get_campaign_metrics(channel), ensure_ascii=False)


class SearchCRMTool(BaseTool):
    name: str = "search_crm_contacts"
    description: str = "Шукає контактних осіб (ЛПР) у CRM за доменом компанії."
    args_schema: Type[BaseModel] = DomainInput

    def _run(self, domain: str) -> str:
        ok, msg = validate_tool_call("crm_operator", self.name, {"domain": domain})
        if not ok:
            return f"SECURITY BLOCK: {msg}"
        return json.dumps(search_crm_contacts(domain), ensure_ascii=False)


class LaunchBudgetTool(BaseTool):
    name: str = "launch_paid_campaign_budget"
    description: str = "Запускає платну кампанію з виділенням бюджету (потребує HITL)."
    args_schema: Type[BaseModel] = LaunchBudgetInput

    def _run(self, campaign_name: str, channel: str, budget_usd: float) -> str:
        args = {
            "campaign_name": campaign_name,
            "channel": channel,
            "budget_usd": budget_usd,
        }
        ok, msg = validate_tool_call("crm_operator", self.name, args)
        if not ok:
            return f"SECURITY BLOCK: {msg}"

        # Синхронний HITL-запит у консолі для CrewAI
        if os.getenv("AUTO_APPROVE_HITL", "true").lower() != "true":
            ans = input(
                f"[HITL CrewAI] Підтвердити запуск '{campaign_name}' на ${budget_usd}? (y/n): "
            )
            if ans.strip().lower() != "y":
                return "HITL REJECTED: Оператор відхилив списання бюджету."

        return json.dumps(
            launch_paid_campaign_budget(campaign_name, channel, budget_usd),
            ensure_ascii=False,
        )


@traceable(name="CrewAI_B2B_Marketing_MAS")
def run_crewai_demo(user_query: str) -> str:
    # 1. Input Guardrail
    is_safe, msg = validate_user_input(user_query)
    if not is_safe:
        raise SecurityViolationError(msg)

    # CrewAI / LiteLLM автоматично використовує GEMINI_API_KEY з .env
    llm = "gemini/gemini-3.8-flash"

    # 2. Визначення 3 спеціалізованих агентів
    lead_agent = Agent(
        role="Lead Enrichment Specialist",
        goal="Оцінити B2B-компанію за доменом та визначити її ICP-скор.",
        backstory="Експерт з B2B-даних та сегментації Enterprise-акаунтів.",
        tools=[EnrichCompanyTool()],
        llm=llm,
        verbose=True,
    )

    analyst_agent = Agent(
        role="B2B Campaign Analyst",
        goal="Порівняти ефективність рекламних каналів за CPL, MQL та Pipeline.",
        backstory="Аналітик перформанс-маркетингу в промисловому B2B.",
        tools=[CampaignMetricsTool()],
        llm=llm,
        verbose=True,
    )

    crm_agent = Agent(
        role="CRM and RevOps Operator",
        goal="Знайти контакти в CRM та запустити затверджений бюджет кампанії.",
        backstory="Спеціаліст з операцій доходів та управління CRM-системами.",
        tools=[SearchCRMTool(), LaunchBudgetTool()],
        llm=llm,
        verbose=True,
    )

    # 3. Визначення задач
    task_enrichment = Task(
        description=f"Виконай оцінку ICP для компанії з запиту: {user_query}",
        expected_output="Профіль компанії з ICP-скором та рівнем (Tier).",
        agent=lead_agent,
    )

    task_analytics = Task(
        description="Порівняй канали linkedin_ads та google_search та обери оптимальний.",
        expected_output="Порівняльний аналіз каналів із рекомендацією.",
        agent=analyst_agent,
    )

    task_crm_execution = Task(
        description=(
            f"Знайди контакти в CRM та виконай дію із запуску бюджету згідно із запитом: {user_query}. "
            "Збери фінальний зведений звіт."
        ),
        expected_output="Зведений звіт про контакти та статус запуску кампанії.",
        agent=crm_agent,
    )

    # 4. Збірка Crew з ієрархічним процесом (Supervisor/Manager)
    marketing_crew = Crew(
        agents=[lead_agent, analyst_agent, crm_agent],
        tasks=[task_enrichment, task_analytics, task_crm_execution],
        process=Process.hierarchical,
        manager_llm=llm,
        verbose=True,
    )

    raw_result = str(marketing_crew.kickoff())

    # 5. Output Guardrail (PII Redaction)
    return redact_pii_output(raw_result)


if __name__ == "__main__":
    os.environ["AUTO_APPROVE_HITL"] = "true"
    demo_task = (
        "Оціни компанію nordicsteel.se для ABM-кампанії, порівняй канали linkedin_ads та "
        "google_search, знайди контакти в CRM для nordicsteel.se та запусти ABM-кампанію "
        "'Nordic Steel Q4 ABM' у каналі linkedin_ads з бюджетом 5000 USD."
    )
    print("=== ЗАПУСК CREWAI MAS ===")
    output = run_crewai_demo(demo_task)
    print("\n=== ФІНАЛЬНИЙ ЗВІТ CREWAI (ПІСЛЯ OUTPUT GUARDRAIL) ===")
    print(output)