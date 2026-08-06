#!/usr/bin/env python3
"""
Ohio Lottery Scratch-Off Scraper + Ranking (GitHub Actions ready)
"""

import time
import json
import re
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any

import pandas as pd
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

# ============== CONFIG ==============
BASE_URL = "https://www.ohiolottery.com"
SCRATCH_OFFS_URL = f"{BASE_URL}/games/scratch-offs"

DELAY_SECONDS = 2.5
OUTPUT_DIR = Path("ohio_scratch_data")
OUTPUT_DIR.mkdir(exist_ok=True)

MIN_PRICE = 1
PREFER_TOP_PRIZE_REMAINING = True
WEIGHT_TOP_PRIZE = 0.45
WEIGHT_OVERALL_ODDS = 0.25
WEIGHT_PRICE = 0.15
WEIGHT_MID_PRIZE_DEPTH = 0.15

USER_AGENT = (
    "Mozilla/5.0 (compatible; OhioScratchResearchBot/1.0; research use only)"
)

# ============== HELPERS ==============
def clean_money(text: str) -> float:
    if not text:
        return 0.0
    text = re.sub(r"[^\d.]", "", text.replace(",", ""))
    try:
        return float(text)
    except ValueError:
        return 0.0

def parse_odds(text: str) -> float:
    if not text:
        return 999.0
    match = re.search(r"1\s*in\s*([\d.]+)", text, re.I)
    if match:
        return float(match.group(1))
    return 999.0

# ============== SCRAPING ==============
def get_all_game_links(page) -> List[str]:
    page.goto(SCRATCH_OFFS_URL, wait_until="networkidle", timeout=60000)
    time.sleep(DELAY_SECONDS)

    links = page.eval_on_selector_all(
        "a[href*='/games/scratch-offs/']",
        "elements => elements.map(e => e.href)"
    )

    game_links = []
    seen = set()
    for link in links:
        if not link or link in seen:
            continue
        if re.search(r"/\d+|game|#|scratch-offs/.+/.+", link, re.I):
            game_links.append(link)
            seen.add(link)

    print(f"Found {len(game_links)} candidate game links")
    return game_links

def scrape_game_page(page, url: str) -> Dict[str, Any] | None:
    try:
        page.goto(url, wait_until="networkidle", timeout=45000)
        time.sleep(DELAY_SECONDS)

        name = page.locator("h1").first.inner_text(timeout=5000).strip()

        game_num_text = page.locator("text=/Game Number|#\\d+/i").first.inner_text(timeout=3000)
        game_number_match = re.search(r"#?(\d+)", game_num_text)
        game_number = game_number_match.group(1) if game_number_match else "unknown"

        odds_text = page.locator("text=/Overall odds of winning/i").first.inner_text(timeout=3000)
        overall_odds = parse_odds(odds_text)

        price = 0.0
        price_match = re.search(r"\$(\d+)", name)
        if price_match:
            price = float(price_match.group(1))

        prizes = []
        rows = page.locator("table tr, .prize-row, [class*='prize']").all()
        for row in rows:
            try:
                cells = row.locator("td, th, span, div").all_inner_texts()
                if len(cells) >= 2:
                    amount = clean_money(cells[0])
                    remaining = int(re.sub(r"[^\d]", "", cells[1]) or 0)
                    if amount > 0:
                        prizes.append({"amount": amount, "remaining": remaining})
            except Exception:
                continue

        if not prizes:
            text = page.content()
            matches = re.findall(r"\$\s*([\d,]+\.?\d*)\s*.*?(\d+)", text)
            for amt, rem in matches[:20]:
                amount = clean_money(amt)
                remaining = int(rem)
                if amount >= 5:
                    prizes.append({"amount": amount, "remaining": remaining})

        unique = {}
        for p in prizes:
            unique[p["amount"]] = p["remaining"]
        prizes = [{"amount": k, "remaining": v} for k, v in sorted(unique.items(), reverse=True)]

        top_prize = prizes[0]["amount"] if prizes else 0.0
        top_remaining = prizes[0]["remaining"] if prizes else 0

        return {
            "url": url,
            "name": name,
            "game_number": game_number,
            "price": price,
            "overall_odds": overall_odds,
            "top_prize": top_prize,
            "top_remaining": top_remaining,
            "prizes": prizes,
            "scraped_at": datetime.now().isoformat(),
        }

    except PlaywrightTimeout:
        print(f"Timeout on {url}")
        return None
    except Exception as e:
        print(f"Error scraping {url}: {e}")
        return None

def scrape_all() -> List[Dict[str, Any]]:
    games = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(user_agent=USER_AGENT)
        page = context.new_page()

        links = get_all_game_links(page)
        for i, link in enumerate(links, 1):
            print(f"[{i}/{len(links)}] {link}")
            data = scrape_game_page(page, link)
            if data and data["price"] >= MIN_PRICE:
                games.append(data)
            time.sleep(DELAY_SECONDS)

        browser.close()
    return games

# ============== RANKING ==============
def score_game(game: Dict[str, Any]) -> float:
    if game["top_remaining"] == 0 and PREFER_TOP_PRIZE_REMAINING:
        return 0.0

    top_score = min(game["top_remaining"] * 15, 40)
    odds_score = max(0, 40 - game["overall_odds"] * 4)
    price_score = min(game["price"] * 1.5, 20)
    mid_depth = sum(1 for p in game["prizes"] if 50 <= p["amount"] <= 5000 and p["remaining"] > 10)
    mid_score = min(mid_depth * 5, 20)

    score = (
        WEIGHT_TOP_PRIZE * top_score +
        WEIGHT_OVERALL_ODDS * odds_score +
        WEIGHT_PRICE * price_score +
        WEIGHT_MID_PRIZE_DEPTH * mid_score
    )
    return round(min(score, 100), 1)

def generate_reasoning(game: Dict[str, Any], rank: int) -> str:
    reasons = []
    if game["top_remaining"] > 0:
        reasons.append(f"Still has {game['top_remaining']} top prize(s) of ${game['top_prize']:,.0f} remaining")
    else:
        reasons.append("Top prize(s) appear depleted")

    reasons.append(f"Published overall odds: 1 in {game['overall_odds']:.2f}")
    reasons.append(f"Ticket price ${game['price']:.0f}")

    mid = [p for p in game["prizes"] if 100 <= p["amount"] <= 10000 and p["remaining"] > 5]
    if mid:
        reasons.append(f"Solid mid-tier prizes still available ({len(mid)} tiers)")

    if game["price"] >= 10:
        reasons.append("Higher price point often has better historical payout %")

    return (
        f"Rank #{rank}: {game['name']} (Game #{game['game_number']})\n"
        f"  Score: {game['score']}/100\n"
        f"  Why consider it: " + "; ".join(reasons) + ".\n"
        f"  Caveat: Remaining counts are based on claims. All lottery games have negative long-term expected value."
    )

def rank_and_report(games: List[Dict[str, Any]]) -> None:
    for g in games:
        g["score"] = score_game(g)

    ranked = sorted(games, key=lambda x: x["score"], reverse=True)

    print("\n" + "=" * 70)
    print(f"Ohio Scratch-Off Ranking – {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print("=" * 70)

    for i, g in enumerate(ranked[:15], 1):
        print(generate_reasoning(g, i))
        print("-" * 50)

    ts = datetime.now().strftime("%Y%m%d_%H%M")
    json_path = OUTPUT_DIR / f"ohio_scratch_{ts}.json"
    with open(json_path, "w") as f:
        json.dump(ranked, f, indent=2)

    df = pd.DataFrame([{
        "rank": i,
        "name": g["name"],
        "game_number": g["game_number"],
        "price": g["price"],
        "overall_odds": g["overall_odds"],
        "top_prize": g["top_prize"],
        "top_remaining": g["top_remaining"],
        "score": g["score"],
    } for i, g in enumerate(ranked, 1)])
    csv_path = OUTPUT_DIR / f"ohio_scratch_summary_{ts}.csv"
    df.to_csv(csv_path, index=False)

    print(f"\nFull data saved to {json_path}")
    print(f"Summary CSV: {csv_path}")

def job():
    print(f"\n[{datetime.now()}] Starting scrape...")
    games = scrape_all()
    if games:
        rank_and_report(games)
    else:
        print("No games scraped – check selectors and site availability.")

if __name__ == "__main__":
    job()