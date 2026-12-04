"""本地选品、跨窗口预算记忆与直接结算。"""

import json

import pytest
from fastapi.testclient import TestClient

from app.agent import loop
from app.config import settings
from app.db.database import init_db
from app.llm import config_store
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "shop.db"))
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(config_store, "CONFIG_PATH", tmp_path / "model.json")
    monkeypatch.setattr(loop, "_sessions", {})
    with TestClient(app) as client:
        yield client


def search(client, message, user_id=1, session_id="tab"):
    response = client.post("/api/chat", json={
        "message": message, "user_id": user_id, "session_id": session_id,
    })
    response.raise_for_status()
    events = [json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: ")]
    return events[-1]["done"]


def test_budget_persistence_override_and_clear(client):
    assert client.post("/api/preferences", json={"budget_max": -1}).status_code == 422
    client.post("/api/preferences", json={"budget_max": 250}).raise_for_status()
    init_db()
    assert client.get("/api/preferences").json()["budget_max"] == 250
    cards = search(client, "蓝牙耳机", session_id="new-tab")["recommendations"]
    assert cards and max(card["price"] for card in cards) <= 250
    for query in ["蓝牙耳机，预算不限", "蓝牙耳机，预算500"]:
        assert max(card["price"] for card in search(client, query)["recommendations"]) > 250
    ranged = search(client, "蓝牙耳机，预算300到500")["recommendations"]
    assert ranged and all(300 <= card["price"] <= 500 for card in ranged)
    assert client.get("/api/preferences", params={"user_id": 2}).json()["budget_max"] is None
    assert max(card["price"] for card in search(client, "蓝牙耳机", user_id=2)["recommendations"]) > 250
    client.post("/api/preferences", json={"budget_max": None}).raise_for_status()
    assert client.get("/api/preferences").json()["budget_max"] is None
    assert max(card["price"] for card in search(client, "蓝牙耳机")["recommendations"]) > 250


def test_local_search_to_checkout(client):
    cards = search(client, "小米蓝牙耳机，500元以内")["recommendations"]
    assert cards and all(c["price"] <= 500 and c["brand"] == "小米" for c in cards)
    product_id = cards[0]["product_id"]
    assert client.get(f"/api/products/{product_id}").json()["id"] == product_id
    client.post("/api/cart/add", json={"product_id": product_id}).raise_for_status()
    assert "已生成" in client.post("/api/cart/checkout", json={}).json()["message"]
    assert "购物车是空的" in client.post("/api/cart/checkout", json={}).json()["message"]
    order, = client.get("/api/orders").json()["orders"]
    assert order["total_price"] == cards[0]["price"]
    assert "支付成功" in client.post("/api/orders/pay", json={"order_id": order["id"]}).json()["message"]
