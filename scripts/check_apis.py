#!/usr/bin/env python3
"""Quick health check for LogicArb external APIs and local solver dependencies."""

import json
import os
import sys
import time
import urllib.request
from pathlib import Path


def load_dotenv_if_present() -> None:
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def http_get_json(url: str, headers: dict | None = None, timeout: float = 8.0):
    req_headers = {"User-Agent": "LogicArb-HealthCheck/1.0", "Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_polymarket() -> bool:
    print("1) Checking Polymarket Gamma & CLOB Orderbook APIs (No API key required)...")
    try:
        t0 = time.time()
        events = http_get_json(
            "https://gamma-api.polymarket.com/events?active=true&closed=false&limit=20"
        )
        gamma_ms = (time.time() - t0) * 1000
        multi_events = []
        for e in events:
            live_mkts = [
                m for m in e.get("markets", [])
                if m.get("enableOrderBook")
                and not m.get("closed", False)
                and m.get("active", True)
                and m.get("acceptingOrders", True)
                and m.get("clobTokenIds")
            ]
            if len(live_mkts) >= 2:
                multi_events.append((e, live_mkts))

        print(
            f"   [OK] Gamma API ({gamma_ms:.0f} ms): fetched {len(events)} active events, "
            f"{len(multi_events)} have >=2 LIVE order-accepting sub-markets."
        )
        if not multi_events:
            print("   [WARN] No multi-market orderbook events in top 20 batch.")
            return True

        sample_event, live_mkts = multi_events[0]
        sample_mkt = live_mkts[0]
        token_ids = json.loads(sample_mkt["clobTokenIds"])
        title = sample_event.get("title", "")
        question = sample_mkt.get("question", "")
        rules_len = len(sample_mkt.get("description", "") or "")
        print(f"   Sample Event   : {title} ({len(live_mkts)} live sub-markets)")
        for idx, lm in enumerate(live_mkts[:4]):
            print(f"     - Sub-market {idx+1}: {lm.get('question')}")
        print(f"   Resolution Text: {rules_len} chars available")

        for side_label, token_id in [("YES", token_ids[0]), ("NO", token_ids[1])]:
            t1 = time.time()
            book = http_get_json(f"https://clob.polymarket.com/book?token_id={token_id}")
            clob_ms = (time.time() - t1) * 1000
            asks = sorted(book.get("asks", []), key=lambda x: float(x["price"]))
            bids = sorted(book.get("bids", []), key=lambda x: float(x["price"]), reverse=True)
            best_ask = f"{asks[0]['price']} (size={asks[0]['size']})" if asks else "empty"
            best_bid = f"{bids[0]['price']} (size={bids[0]['size']})" if bids else "empty"
            print(
                f"   [OK] CLOB [{side_label}] ({clob_ms:.0f} ms): "
                f"best_bid={best_bid} | best_ask={best_ask} | levels={len(bids)}b/{len(asks)}a"
            )
        return True
    except Exception as exc:
        print(f"   [FAIL] Polymarket check failed: {exc}")
        return False


def check_llm() -> bool:
    print("\n2) Checking LLM API Key & Connectivity...")
    candidates = [
        ("GEMINI_API_KEY", "Google Gemini"),
        ("GOOGLE_API_KEY", "Google Gemini"),
        ("OPENAI_API_KEY", "OpenAI"),
        ("ANTHROPIC_API_KEY", "Anthropic Claude"),
        ("OPENROUTER_API_KEY", "OpenRouter"),
        ("DEEPSEEK_API_KEY", "DeepSeek"),
    ]
    found = [(var, label) for var, label in candidates if os.environ.get(var)]
    if not found:
        print("   [MISSING] No LLM API key found in environment or .env yet.")
        print("             Supported vars: GEMINI_API_KEY, OPENAI_API_KEY, ANTHROPIC_API_KEY, OPENROUTER_API_KEY")
        return False

    for var, label in found:
        key = os.environ[var]
        print(f"   Found {var} ({label}) — testing live JSON generation...")
        try:
            t0 = time.time()
            if var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
                url = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
                payload = {
                    "model": "gemini-3.5-flash-lite",
                    "messages": [
                        {
                            "role": "user",
                            "content": (
                                "Determine logical relation between Market A ('Kraken IPO by June 30, 2027?') "
                                "and Market B ('Kraken IPO by March 31, 2027?'). "
                                "Reply ONLY in JSON with keys: relation, confidence, reasoning."
                            ),
                        }
                    ],
                    "response_format": {"type": "json_object"},
                }
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {key}",
                    },
                    method="POST",
                )
            elif var in ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "DEEPSEEK_API_KEY"):
                base = {
                    "OPENAI_API_KEY": "https://api.openai.com/v1/chat/completions",
                    "OPENROUTER_API_KEY": "https://openrouter.ai/api/v1/chat/completions",
                    "DEEPSEEK_API_KEY": "https://api.deepseek.com/chat/completions",
                }[var]
                model = {
                    "OPENAI_API_KEY": "gpt-4o-mini",
                    "OPENROUTER_API_KEY": "openai/gpt-4o-mini",
                    "DEEPSEEK_API_KEY": "deepseek-chat",
                }[var]
                payload = {
                    "model": model,
                    "messages": [{"role": "user", "content": 'Reply ONLY with JSON: {"status":"ok"}'}],
                    "response_format": {"type": "json_object"},
                }
                req = urllib.request.Request(
                    base,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {key}",
                    },
                    method="POST",
                )
            elif var == "ANTHROPIC_API_KEY":
                payload = {
                    "model": "claude-3-5-haiku-latest",
                    "max_tokens": 32,
                    "messages": [{"role": "user", "content": 'Reply ONLY with JSON: {"status":"ok"}'}],
                }
                req = urllib.request.Request(
                    "https://api.anthropic.com/v1/messages",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "x-api-key": key,
                        "anthropic-version": "2023-06-01",
                    },
                    method="POST",
                )
            with urllib.request.urlopen(req, timeout=15) as resp:
                resp_json = json.loads(resp.read().decode("utf-8"))
            content = (
                resp_json["choices"][0]["message"]["content"].strip()
                if "choices" in resp_json
                else str(resp_json)[:120]
            )
            print(f"   [OK] {label} responded in {(time.time()-t0)*1000:.0f} ms!")
            print(f"   Sample Output  : {content}")
            return True
        except Exception as exc:
            print(f"   [FAIL] {var} test failed: {exc}")
    return False


def check_local_solvers() -> None:
    print("\n3) Checking Local Math/Logic Solvers (scipy & z3-solver)...")
    for pkg, import_name in [("scipy", "scipy.optimize"), ("z3-solver", "z3")]:
        try:
            __import__(import_name)
            print(f"   [OK] {pkg} is installed.")
        except ImportError:
            print(f"   [NOT INSTALLED YET] {pkg} (install via: pip install {pkg})")


if __name__ == "__main__":
    load_dotenv_if_present()
    poly_ok = check_polymarket()
    llm_ok = check_llm()
    check_local_solvers()
    sys.exit(0 if poly_ok else 1)
