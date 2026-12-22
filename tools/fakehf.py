"""Stand-in for the Hugging Face router, for rehearsals only. Answers like a model would, from the facts it is sent."""

from __future__ import annotations

import json
import os
import re

import uvicorn
from fastapi import FastAPI, Request

app = FastAPI()
LOG = os.environ.get("FAKE_HF_LOG", "/tmp/fakehf.log")
HOST = {"provider": "fakehost", "status": "live", "pricing": {"input": 0.3, "output": 1.2}, "supports_structured_output": True,
        "first_token_latency_ms": 300, "throughput": 120, "context_length": 200000}


@app.get("/v1/models")
async def models():
    ids = ["deepseek-ai/DeepSeek-V4.1-Flash-1214", "moonshotai/Kimi-K3.1-Pro", "zai-org/GLM-5.3"]
    return {"data": [{"id": i, "providers": [HOST | ({"pricing": {"input": 2.0, "output": 10.0}} if "Kimi" in i else {})]} for i in ids]}


def plan(user: str, model: str) -> dict:
    if "Index: NIFTY\n" not in user:
        return {"action": "NO_TRADE", "confidence": 40, "contract": "", "entry_low": 0, "entry_high": 0, "stop": 0, "target1": 0, "target2": 0,
                "valid_minutes": 5, "max_hold_minutes": 60, "thesis": "Range-bound; nothing clear.", "evidence": ["F1", "F2"], "invalidation": [], "risks": []}
    spot = float(re.search(r"last ([\d,]+\.\d+)", user).group(1).replace(",", ""))
    atr = float(re.search(r"\] 15m: .*?ATR ([\d,.]+)", user).group(1).replace(",", ""))
    ces = [(m.group(1), float(m.group(3))) for m in re.finditer(r"\[(C\d+)\] CE (\d+) .*?delta \+?([\d.]+)", user)]
    cid = min(ces, key=lambda c: abs(c[1] - 0.55))[0]
    return {"action": "BUY_CE", "confidence": 74 if "Kimi" in model else 71, "contract": cid,
            "entry_low": round(spot - 0.15 * atr, 1), "entry_high": round(spot + 0.15 * atr, 1), "stop": round(spot - 1.0 * atr, 1),
            "target1": round(spot + 1.8 * atr, 1), "target2": round(spot + 2.6 * atr, 1), "valid_minutes": 10, "max_hold_minutes": 90,
            "thesis": "Higher lows above VWAP with call writers covering; first target below the next resistance.",
            "evidence": ["F1", "F3", "B1", cid], "invalidation": ["5-minute close below the stop"], "risks": ["Time decay if the move stalls"]}


@app.post("/v1/chat/completions")
async def chat(req: Request):
    body = await req.json()
    system, user = body["messages"][0]["content"], body["messages"][1]["content"]
    model = body["model"].split(":")[0]
    if system.startswith("You assess news"):
        stories = json.loads(user)["stories"]
        out = {"items": [{"id": s["id"], "relevant": True, "nifty": 30 if "FII" in s["title"] else 8, "sensex": 30 if "FII" in s["title"] else 8,
                          "banknifty": 25 if "FII" in s["title"] else 12, "horizon": "SHORT_TERM", "category": "FII_DII" if "FII" in s["title"] else "MONETARY_POLICY",
                          "sectors": [], "key_points": [s["title"][:80]], "rationale": "Stand-in assessment."} for s in stories]}
        purpose = "news"
    elif "You manage an open" in system:
        out = {"action": "HOLD", "new_stop": 0, "reason": "Structure intact.", "evidence": ["P1", "F1"]}
        purpose = "manage"
    else:
        out = plan(user, model)
        purpose = "trade"
    with open(LOG, "a") as f:
        f.write(json.dumps({"model": body["model"], "purpose": purpose, "schema": "response_format" in body, "user": user[:6000], "reply": out}) + "\n")
    return {"choices": [{"message": {"role": "assistant", "content": json.dumps(out)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": len(system + user) // 4, "completion_tokens": 350}}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("FAKE_HF_PORT", "9002")), log_level="warning")
