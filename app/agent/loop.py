"""Function Calling 主循环。

单轮对话流程：组装带实时上下文的系统提示词 -> 调用模型 ->
模型请求工具则执行并把结果回填 -> 直到模型给出最终文本。
会话历史只保留 user/assistant 文本，工具消息不落历史，控制长度。

上下文隔离：对话历史按前端会话（session_id）存放，购物车/订单等
业务状态按 user_id 存放。同一账号开多个浏览器窗口时，各窗口的
对话互不干扰（语义与真实电商一致：会话独立，账号数据共享）。
"""

from app.agent import tools
from app.agent.prompts import build_system_prompt
from app.cart import service as cart_service
from app.llm.client import llm

MAX_STEPS = 6          # 单轮最多工具往返次数，防止死循环
HISTORY_LIMIT = 20     # 保留的最近历史条数
MAX_SESSIONS = 100     # 内存中最多保留的会话数，超出后丢弃最早的

# 会话键 -> 历史消息。演示环境用进程内存；多机部署时替换为 Redis 等外部存储
_sessions: dict[str, list[dict]] = {}


def _session_key(user_id: int, session_id: str) -> str:
    """会话隔离键：优先前端 session_id，缺省回退到用户级（脚本/测试场景）。"""
    account = f"user:{user_id}"
    return f"{account}:{session_id.strip()}" if session_id and session_id.strip() else account


def run_turn_stream(user_id: int, user_message: str, session_id: str = "", *, local_search: bool = False):
    """流式处理一轮用户输入，产出事件字典。

    事件格式：
    - {"delta": "文本增量"}          正文 token，可直接推给前端渲染
    - {"done": {...}}               结束时的业务快照（回复/购物车/推荐/提醒）

    工具调用轮次不产生 delta 之外的额外事件：模型决定调用工具前若已输出
    文本，那些文本已经流给前端，最终回复会把它们一并计入历史。
    """
    cart_service.refresh_order_status()  # 每轮先推进订单状态，保证上下文准确

    session_key = _session_key(user_id, session_id)
    if session_key not in _sessions and len(_sessions) >= MAX_SESSIONS:
        oldest = next(iter(_sessions))
        del _sessions[oldest]
        tools.forget_session(oldest)
    history = _sessions.setdefault(session_key, [])
    current = {"role": "user", "content": user_message}
    previous_cards = tools.get_last_recommendations(session_key)

    reply_parts: list[str] = []
    if local_search:
        query = user_message.strip()
        if 0 < len(query) <= 200:
            result = tools.search_products(user_id, tools.SearchArgs(query=query), session_key)
            reply_parts.append(result.question or result.summary)
        else:
            reply_parts.append("请输入 1 至 200 个字的商品需求。")
        yield {"delta": reply_parts[0]}
    else:
        messages = [{"role": "system", "content": build_system_prompt(user_id)}, *history, current]
        for chunk in _model_reply(user_id, session_key, messages):
            reply_parts.append(chunk)
            yield {"delta": chunk}

    reply = "".join(reply_parts).strip() or "这一轮没有收到回复，请换个说法再试一次。"
    history.extend([current, {"role": "assistant", "content": reply}])
    del history[:-HISTORY_LIMIT]
    cards = tools.get_last_recommendations(session_key)
    yield {
        "done": {
            "reply": reply,
            "cart": cart_service.get_cart(user_id),
            "recommendations": cards if cards is not previous_cards else [],
            "reminders": cart_service.list_reminders(user_id, unread_only=True),
        }
    }


def _model_reply(user_id: int, session_key: str, messages: list[dict]):
    for _step in range(MAX_STEPS):
        round_content: list[str] = []
        round_tool_calls = None
        for event in llm.stream_chat(messages, tools=tools.TOOL_SCHEMAS, purpose="agent"):
            if "content" in event:
                round_content.append(event["content"])
                yield event["content"]
            elif "tool_calls" in event:
                round_tool_calls = event["tool_calls"]

        text = "".join(round_content)
        if not round_tool_calls:
            break  # 没有工具调用说明是最终回复

        messages.append({"role": "assistant", "content": text, "tool_calls": round_tool_calls})
        for call in round_tool_calls:
            result = tools.execute_tool(user_id, call["function"]["name"], call["function"]["arguments"], session_key)
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})


def run_turn(user_id: int, user_message: str, session_id: str = "") -> dict:
    """非流式封装：跑完整个回合，只返回最终业务快照。"""
    final: dict = {}
    for event in run_turn_stream(user_id, user_message, session_id):
        if "done" in event:
            final = event["done"]
    return final
