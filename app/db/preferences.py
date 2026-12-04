"""用户主动保存的常用预算，跨会话生效。"""

from app.db.database import get_conn


def get_budget(user_id: int) -> float | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT budget_max FROM shopping_preferences WHERE user_id = ?", (user_id,)
        ).fetchone()
    return row["budget_max"] if row else None


def set_budget(user_id: int, budget: float | None) -> None:
    with get_conn() as conn:
        if budget is None:
            conn.execute("DELETE FROM shopping_preferences WHERE user_id = ?", (user_id,))
        else:
            conn.execute(
                "INSERT INTO shopping_preferences (user_id, budget_max) VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET budget_max = excluded.budget_max",
                (user_id, budget),
            )
