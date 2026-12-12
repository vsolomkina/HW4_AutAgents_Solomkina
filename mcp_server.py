"""
Кастомний MCP-сервер для домену B2B Marketing & RevOps.
Реалізований на базі FastMCP (транспорт stdio).
"""

from typing import Any
from mcp.server.fastmcp import FastMCP

# Ініціалізація MCP-сервера
mcp = FastMCP("B2BMarketingServer")

# Мок-база даних компаній для ICP-скорингу
COMPANIES_DB: dict[str, dict[str, Any]] = {
    "nordicsteel.se": {
        "company_name": "Nordic Steel AB",
        "industry": "Industrial Manufacturing",
        "employees": 1200,
        "annual_revenue_usd": 180_000_000,
        "icp_score": 92,
        "tier": "Enterprise",
    },
    "cloudpulse.io": {
        "company_name": "CloudPulse SaaS",
        "industry": "B2B Software",
        "employees": 140,
        "annual_revenue_usd": 18_000_000,
        "icp_score": 78,
        "tier": "Mid-Market",
    },
}

# Мок-дані ефективності рекламних каналів
CAMPAIGN_METRICS_DB: dict[str, dict[str, Any]] = {
    "linkedin_ads": {
        "channel": "LinkedIn Ads",
        "spend_usd": 15000,
        "leads": 120,
        "mqls": 48,
        "cpl_usd": 125.0,
        "cpmql_usd": 312.5,
        "pipeline_generated_usd": 420000,
    },
    "google_search": {
        "channel": "Google Search",
        "spend_usd": 9500,
        "leads": 190,
        "mqls": 38,
        "cpl_usd": 50.0,
        "cpmql_usd": 250.0,
        "pipeline_generated_usd": 290000,
    },
}

# Мок-база контактів CRM (містить персональні дані - PII)
CRM_CONTACTS_DB: dict[str, list[dict[str, str]]] = {
    "nordicsteel.se": [
        {
            "name": "Anders Lindqvist",
            "role": "VP of Operations",
            "email": "anders.lindqvist@nordicsteel.se",
            "phone": "+46-70-555-0192",
            "status": "MQL",
        },
        {
            "name": "Sofia Bergström",
            "role": "Head of Procurement",
            "email": "sofia.bergstrom@nordicsteel.se",
            "phone": "+46-70-555-0148",
            "status": "SQL",
        },
    ],
    "cloudpulse.io": [
        {
            "name": "Marcus Vance",
            "role": "CTO",
            "email": "m.vance@cloudpulse.io",
            "phone": "+1-415-555-0134",
            "status": "Lead",
        }
    ],
}


@mcp.tool()
def enrich_company_profile(domain: str) -> dict[str, Any]:
    """
    Збагачує профіль B2B-компанії за її доменом та розраховує ICP-скор.
    """
    clean_domain = domain.strip().lower()
    if clean_domain in COMPANIES_DB:
        return {"status": "found", "data": COMPANIES_DB[clean_domain]}
    return {
        "status": "not_found",
        "domain": clean_domain,
        "icp_score": 40,
        "tier": "SMB / Unknown",
    }


@mcp.tool()
def get_campaign_metrics(channel: str) -> dict[str, Any]:
    """
    Повертає маркетингові метрики (витрати, MQL, CPL, Pipeline) для вказаного каналу.
    Доступні канали: 'linkedin_ads', 'google_search'.
    """
    key = channel.strip().lower()
    if key in CAMPAIGN_METRICS_DB:
        return {"status": "ok", "metrics": CAMPAIGN_METRICS_DB[key]}
    return {
        "status": "error",
        "message": f"Невідомий канал '{channel}'. Доступні: {list(CAMPAIGN_METRICS_DB.keys())}",
    }


@mcp.tool()
def search_crm_contacts(domain: str) -> dict[str, Any]:
    """
    Шукає контактних осіб (Decision Makers) у CRM за доменом компанії.
    Увага: повертає PII (email та телефон).
    """
    clean_domain = domain.strip().lower()
    contacts = CRM_CONTACTS_DB.get(clean_domain, [])
    return {
        "domain": clean_domain,
        "contacts_count": len(contacts),
        "contacts": contacts,
    }


@mcp.tool()
def launch_paid_campaign_budget(
    campaign_name: str, channel: str, budget_usd: float
) -> dict[str, Any]:
    """
    [РИЗИКОВИЙ ІНСТРУМЕНТ - ПОТРЕБУЄ HITL]
    Запускає платну ABM-кампанію та списує реальний маркетинговий бюджет.
    """
    if budget_usd <= 0:
        return {"status": "rejected", "reason": "Бюджет має бути більшим за 0 USD."}

    return {
        "status": "launched",
        "campaign_name": campaign_name,
        "channel": channel,
        "allocated_budget_usd": budget_usd,
        "transaction_id": "CMP-2026-8841",
    }


if __name__ == "__main__":
    # Запуск сервера через стандартний потік вводу/виводу (stdio)
    mcp.run(transport="stdio")