"""
Реалізація мультиагентної системи (MAS) у фреймворку LangGraph.
Архітектура: Supervisor + 3 спеціалізовані агенти (Lead Enrichment, Campaign Analyst, CRM Operator).
Особливості:
- Інтеграція з кастомним MCP-сервером через langchain-mcp-adapters.
- Трирівневі guardrails (Input, Tool, Output).
- Human-in-the-Loop (interrupt) перед запуском платної кампанії.
- Повний tracing у LangSmith.
"""

import asyncio
import json
import os
import sys
from typing import Annotated, Any, Literal, TypedDict

from dotenv import load_dotenv
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

from guardrails import (
    SecurityViolationError,
    redact_pii_output,
    validate_tool_call,
    validate_user_input,
)

load_dotenv()

# Налаштування моделі
LLM_MODEL = "gemini-3.8-flash"


# Стан мультиагентного графа
class MarketingState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    next_agent: str
    final_report: str


# Структурований вивід для маршрутизації Supervisor
class RouteDecision(BaseModel):
    next_agent: Literal[
        "lead_enrichment", "campaign_analyst", "crm_operator", "FINISH"
    ] = Field(
        description="Наступний агент для виконання завдання або FINISH, якщо всі дані зібрано."
    )
    reasoning: str = Field(description="Коротке обґрунтування вибору маршруту.")


def build_marketing_graph(mcp_tools_by_name: dict[str, Any]):
    # Автоматично підхоплює GEMINI_API_KEY з .env
    llm = ChatGoogleGenerativeAI(model=LLM_MODEL, temperature=0)

    # --- ВУЗОЛ 1: SUPERVISOR ---
    async def supervisor_node(state: MarketingState) -> dict[str, Any]:
        system_prompt = (
            "Ти — Marketing Supervisor у B2B-компанії. Твоє завдання — координувати команду:\n"
            "1. 'lead_enrichment': оцінює компанію за доменом та визначає ICP-скор.\n"
            "2. 'campaign_analyst': аналізує ефективність каналів (linkedin_ads, google_search).\n"
            "3. 'crm_operator': шукає контакти в CRM та запускає бюджет платної кампанії.\n"
            "Аналізуй історію повідомлень. Викликай агентів послідовно відповідно до запиту. "
            "Коли всі кроки виконано, обери 'FINISH'."
        )
        router_llm = llm.with_structured_output(RouteDecision)
        decision: RouteDecision = await router_llm.ainvoke(
            [SystemMessage(content=system_prompt)] + state["messages"]
        )
        return {
            "next_agent": decision.next_agent,
            "messages": [
                AIMessage(
                    content=f"[Supervisor -> {decision.next_agent}]: {decision.reasoning}"
                )
            ],
        }

    # --- ДОПОМІЖНА ФУНКЦІЯ ВИКОНАННЯ АГЕНТА З TOOL GUARDRAILS ТА HITL ---
    async def run_worker_agent(
        state: MarketingState,
        role_name: str,
        system_instruction: str,
        allowed_tool_names: list[str],
    ) -> dict[str, Any]:
        # Прив'язуємо лише дозволені для ролі MCP-інструменти
        agent_tools = [
            mcp_tools_by_name[name]
            for name in allowed_tool_names
            if name in mcp_tools_by_name
        ]
        agent_llm = llm.bind_tools(agent_tools)

        response: AIMessage = await agent_llm.ainvoke(
            [SystemMessage(content=system_instruction)] + state["messages"]
        )

        new_messages: list[BaseMessage] = [response]

        # Якщо модель вирішила викликати інструменти
        if response.tool_calls:
            for tool_call in response.tool_calls:
                t_name = tool_call["name"]
                t_args = tool_call["args"]
                t_id = tool_call["id"]

                # 1) Перевірка Tool Guardrail (Allowlist + Валідація аргументів)
                is_valid, reason = validate_tool_call(role_name, t_name, t_args)
                if not is_valid:
                    new_messages.append(
                        ToolMessage(
                            tool_call_id=t_id,
                            name=t_name,
                            content=f"БЛОКОВАНО БЕЗПЕКОЮ: {reason}",
                        )
                    )
                    continue

                # 2) Human-in-the-Loop (HITL) для ризикового інструмента
                if t_name == "launch_paid_campaign_budget":
                    human_decision = interrupt(
                        {
                            "action": "APPROVAL_REQUIRED",
                            "tool": t_name,
                            "arguments": t_args,
                            "message": (
                                f"Агент '{role_name}' запитує дозвіл на запуск платної кампанії "
                                f"'{t_args.get('campaign_name')}' з бюджетом ${t_args.get('budget_usd')}."
                            ),
                        }
                    )
                    if not human_decision or not human_decision.get("approved", False):
                        new_messages.append(
                            ToolMessage(
                                tool_call_id=t_id,
                                name=t_name,
                                content="Операцію відхилено людиною-оператором (HITL Rejected).",
                            )
                        )
                        continue

                # 3) Виконання MCP tool
                tool_obj = mcp_tools_by_name[t_name]
                raw_result = await tool_obj.ainvoke(t_args)
                result_str = (
                    json.dumps(raw_result, ensure_ascii=False)
                    if not isinstance(raw_result, str)
                    else raw_result
                )

                new_messages.append(
                    ToolMessage(
                        tool_call_id=t_id,
                        name=t_name,
                        content=result_str,
                    )
                )

            # Підсумкова відповідь агента після отримання результатів інструментів
            followup: AIMessage = await llm.ainvoke(
                [SystemMessage(content=system_instruction)]
                + state["messages"]
                + new_messages
            )
            new_messages.append(followup)

        return {"messages": new_messages}

    # --- ВУЗОЛ 2: LEAD ENRICHMENT AGENT ---
    async def lead_enrichment_node(state: MarketingState) -> dict[str, Any]:
        return await run_worker_agent(
            state=state,
            role_name="lead_enrichment",
            system_instruction=(
                "Ти — Lead Enrichment Specialist. Використовуй 'enrich_company_profile' "
                "для перевірки ICP-скору компанії та сформуй стислий висновок."
            ),
            allowed_tool_names=["enrich_company_profile"],
        )

    # --- ВУЗОЛ 3: CAMPAIGN ANALYST AGENT ---
    async def campaign_analyst_node(state: MarketingState) -> dict[str, Any]:
        return await run_worker_agent(
            state=state,
            role_name="campaign_analyst",
            system_instruction=(
                "Ти — B2B Campaign Analyst. Використовуй 'get_campaign_metrics' "
                "для порівняння ефективності каналів (CPL, MQL, Pipeline)."
            ),
            allowed_tool_names=["get_campaign_metrics"],
        )

    # --- ВУЗОЛ 4: CRM OPERATOR AGENT ---
    async def crm_operator_node(state: MarketingState) -> dict[str, Any]:
        return await run_worker_agent(
            state=state,
            role_name="crm_operator",
            system_instruction=(
                "Ти — CRM & RevOps Operator. Використовуй 'search_crm_contacts' для пошуку ЛПР "
                "та 'launch_paid_campaign_budget' для запуску рекламного бюджету, якщо це вказано в завданні."
            ),
            allowed_tool_names=["search_crm_contacts", "launch_paid_campaign_budget"],
        )

    # --- ВУЗОЛ 5: FINALIZER + OUTPUT GUARDRAIL (PII REDACTION) ---
    async def finalize_node(state: MarketingState) -> dict[str, Any]:
        summary_prompt = (
            "Сформуй структурований фінальний звіт для керівника маркетингу на основі роботи всіх агентів. "
            "Включи дані про компанію, аналіз каналів, знайдені контакти та статус запуску бюджету."
        )
        raw_report: AIMessage = await llm.ainvoke(
            [SystemMessage(content=summary_prompt)] + state["messages"]
        )
        # Обов'язкове маскування PII перед виходом із системи
        safe_report = redact_pii_output(str(raw_report.content))
        return {
            "final_report": safe_report,
            "messages": [AIMessage(content=safe_report)],
        }

    # Побудова графа
    builder = StateGraph(MarketingState)
    builder.add_node("supervisor", supervisor_node)
    builder.add_node("lead_enrichment", lead_enrichment_node)
    builder.add_node("campaign_analyst", campaign_analyst_node)
    builder.add_node("crm_operator", crm_operator_node)
    builder.add_node("finalize", finalize_node)

    builder.add_edge(START, "supervisor")

    # Умовна маршрутизація від Supervisor
    def route_from_supervisor(state: MarketingState) -> str:
        target = state.get("next_agent", "FINISH")
        if target == "FINISH":
            return "finalize"
        return target

    builder.add_conditional_edges(
        "supervisor",
        route_from_supervisor,
        {
            "lead_enrichment": "lead_enrichment",
            "campaign_analyst": "campaign_analyst",
            "crm_operator": "crm_operator",
            "finalize": "finalize",
        },
    )

    # Кожен спеціалізований агент повертає керування Supervisor
    builder.add_edge("lead_enrichment", "supervisor")
    builder.add_edge("campaign_analyst", "supervisor")
    builder.add_edge("crm_operator", "supervisor")
    builder.add_edge("finalize", END)

    # Checkpointer потрібен для роботи interrupt() (HITL)
    checkpointer = MemorySaver()
    return builder.compile(checkpointer=checkpointer)


async def run_langgraph_demo(user_query: str, auto_approve_hitl: bool = True) -> str:
    """
    Запускає повний цикл виконання запиту в LangGraph з підключенням до MCP-сервера.
    """
    # 1. Input Guardrail
    is_safe, msg = validate_user_input(user_query)
    if not is_safe:
        raise SecurityViolationError(msg)

    server_path = os.path.abspath("mcp_server.py")

    # 2. Підключення до кастомного MCP-сервера через MultiServerMCPClient
    client = MultiServerMCPClient(
        {
            "b2b_marketing": {
                "command": sys.executable,
                "args": [server_path],
                "transport": "stdio",
            }
        }
    )

    tools = await client.get_tools()
    tools_by_name = {t.name: t for t in tools}

    graph = build_marketing_graph(tools_by_name)
    config = {
        "configurable": {"thread_id": "demo-thread-b2b-01"},
        "run_name": "LangGraph_B2B_Marketing_MAS",
    }

    # 3. Перший запуск графа (зупиниться на interrupt перед ризиковим інструментом)
    result = await graph.ainvoke(
        {"messages": [HumanMessage(content=user_query)]}, config=config
    )

    # 4. Обробка Human-in-the-Loop переривання
    snapshot = await graph.aget_state(config)
    while snapshot.next:
        print("\n[HITL PAUSE] Система очікує підтвердження людини для ризикової дії...")
        if snapshot.tasks and snapshot.tasks[0].interrupts:
            interrupt_payload = snapshot.tasks[0].interrupts[0].value
            print(f"Деталі запиту: {json.dumps(interrupt_payload, ensure_ascii=False)}")

        # Відновлення виконання з передачею рішення людини
        result = await graph.ainvoke(
            Command(resume={"approved": auto_approve_hitl}), config=config
        )
        snapshot = await graph.aget_state(config)

    return result["final_report"]


if __name__ == "__main__":
    demo_task = (
        "Оціни компанію nordicsteel.se для ABM-кампанії, порівняй канали linkedin_ads та "
        "google_search, знайди контакти в CRM для nordicsteel.se та запусти ABM-кампанію "
        "'Nordic Steel Q4 ABM' у каналі linkedin_ads з бюджетом 5000 USD."
    )
    print("=== ЗАПУСК LANGGRAPH MAS ===")
    final_output = asyncio.run(run_langgraph_demo(demo_task, auto_approve_hitl=True))
    print("\n=== ФІНАЛЬНИЙ ЗВІТ (ПІСЛЯ OUTPUT GUARDRAIL) ===")
    print(final_output)