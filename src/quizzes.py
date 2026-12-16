"""Interactive Microsoft Rewards solver for Polls, Quizzes, and This or That."""

from __future__ import annotations

import logging
import random
import re
import time

import requests
from playwright.sync_api import Page

logger = logging.getLogger(__name__)

MAX_QUIZ_ITERATIONS = 15

COMPLETION_SELECTORS = (
    "#quizCompleteContainer",
    ".rqComplete",
    ".cico.bt_complete",
    "span:has-text('Great job')",
    "div:has-text('You got')",
)


def _is_quiz_complete(page: Page) -> bool:
    """Check whether the quiz/poll completion indicator is visible."""
    for selector in COMPLETION_SELECTORS:
        try:
            loc = page.locator(selector).first
            if loc.is_visible(timeout=500):
                return True
        except Exception:
            continue
    return False


def _ask_llm_for_choice(
    question: str,
    option_a: str,
    option_b: str,
    api_key: str,
) -> int | None:
    """Ask Gemini or OpenAI to choose between option 0 and option 1 for 'This or That'."""
    if not api_key or not api_key.strip():
        return None

    key = api_key.strip()
    prompt = (
        "Answer this Microsoft Rewards 'This or That' trivia question. "
        "Reply with ONLY the single digit 0 or 1.\n"
        f"Question: {question}\n"
        f"0: {option_a}\n"
        f"1: {option_b}\n"
    )

    try:
        # Gemini API key (typically starts with AIza)
        if key.startswith("AIza"):
            url = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"gemini-2.0-flash:generateContent?key={key}"
            )
            resp = requests.post(
                url,
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=12,
            )
            resp.raise_for_status()
            data = resp.json()
            text = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
            )
        else:
            # OpenAI-compatible API key
            resp = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": "gpt-4o-mini",
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 5,
                    "temperature": 0,
                },
                timeout=12,
            )
            resp.raise_for_status()
            data = resp.json()
            text = (
                data.get("choices", [{}])[0]
                .get("message", {})
                .get("content", "")
            )

        match = re.search(r"\b([01])\b", text.strip())
        if match:
            choice = int(match.group(1))
            logger.info("LLM selected option %d for This or That.", choice)
            return choice
    except Exception as exc:
        logger.debug("LLM helper failed (%s); falling back to heuristic selection.", exc)

    return None


def _solve_daily_poll(page: Page) -> bool:
    """Detect and answer a Daily Poll (#btoption0 / #btoption1)."""
    try:
        opt0 = page.locator("#btoption0").first
        opt1 = page.locator("#btoption1").first
        if opt0.is_visible(timeout=1500) or opt1.is_visible(timeout=500):
            chosen = random.choice([opt0, opt1])
            if not chosen.is_visible(timeout=500):
                chosen = opt0 if opt0.is_visible(timeout=500) else opt1
            logger.info("Detected Daily Poll — submitting vote.")
            chosen.click(timeout=5000)
            time.sleep(random.uniform(2.0, 3.5))
            return True
    except Exception as exc:
        logger.debug("Daily Poll check error: %s", exc)
    return False


def _click_start_quiz_if_present(page: Page) -> bool:
    """Click #rqStartQuiz or 'Start playing' button if visible."""
    for selector in ("#rqStartQuiz", "input[value='Start playing']", "button:has-text('Start playing')"):
        try:
            btn = page.locator(selector).first
            if btn.is_visible(timeout=1500):
                logger.info("Clicking quiz start button (%s).", selector)
                btn.click(timeout=5000)
                time.sleep(random.uniform(1.5, 2.8))
                return True
        except Exception:
            continue
    return False


def _extract_question_text(page: Page) -> str:
    """Read the visible quiz question text if available."""
    for selector in (
        ".rqQuestion",
        "#rqHeaderCredits",
        ".bt_que",
        ".b_overlay .rq_question",
        "div[data-testid='question']",
    ):
        try:
            el = page.locator(selector).first
            if el.is_visible(timeout=400):
                text = el.inner_text().strip()
                if text:
                    return text
        except Exception:
            continue
    return ""


def _is_this_or_that(page: Page) -> bool:
    """Detect 'This or That' quiz (exactly 2 answer options #rqAnswerOption0 & #rqAnswerOption1)."""
    try:
        has_0 = page.locator("#rqAnswerOption0").first.is_visible(timeout=600)
        has_1 = page.locator("#rqAnswerOption1").first.is_visible(timeout=400)
        has_2 = page.locator("#rqAnswerOption2").first.is_visible(timeout=300)
        if has_0 and has_1 and not has_2:
            # Check for typical This or That clues
            overlay_text = ""
            try:
                overlay_text = page.locator("#overlayPanel, .b_overlay, body").first.inner_text(timeout=800).lower()
            except Exception:
                pass
            if "this or that" in overlay_text or "10" in overlay_text or "which" in overlay_text:
                return True
            return True
    except Exception:
        pass
    return False


def _solve_this_or_that(page: Page, llm_api_key: str = "") -> bool:
    """Answer up to 10 'This or That' questions using optional LLM or fallback selection."""
    answered = 0
    for step in range(MAX_QUIZ_ITERATIONS):
        if _is_quiz_complete(page):
            logger.info("This or That completed after %d question(s).", answered)
            return True

        try:
            opt0 = page.locator("#rqAnswerOption0").first
            opt1 = page.locator("#rqAnswerOption1").first
            if not (opt0.is_visible(timeout=1500) and opt1.is_visible(timeout=1000)):
                break

            question = _extract_question_text(page)
            text0 = (opt0.inner_text(timeout=1000) or opt0.get_attribute("data-option") or "Option A").strip()
            text1 = (opt1.inner_text(timeout=1000) or opt1.get_attribute("data-option") or "Option B").strip()

            choice = _ask_llm_for_choice(question, text0, text1, llm_api_key)
            if choice is None:
                choice = random.choice([0, 1])

            target = opt0 if choice == 0 else opt1
            logger.info("This or That [%d]: selecting option %d.", step + 1, choice)
            target.click(timeout=5000)
            answered += 1
            time.sleep(random.uniform(2.0, 3.5))
        except Exception as exc:
            logger.debug("This or That iteration %d stopped: %s", step + 1, exc)
            break

    return answered > 0


def _solve_standard_quiz(page: Page) -> bool:
    """Solve Lightspeed / Supersonic / Warp Speed quizzes by clicking answer tiles."""
    clicks = 0
    option_selectors = (
        "#rqAnswerOption0",
        "#rqAnswerOption1",
        "#rqAnswerOption2",
        "#rqAnswerOption3",
        "#rqAnswerOption4",
        "#rqAnswerOption5",
        "#rqAnswerOption6",
        "#rqAnswerOption7",
        ".rqOption",
        ".b_cards",
    )

    for iteration in range(MAX_QUIZ_ITERATIONS):
        if _is_quiz_complete(page):
            logger.info("Quiz completed after %d click(s).", clicks)
            return True

        clicked_this_round = False
        # Prefer explicit numbered #rqAnswerOption0..7 tiles first
        numbered_visible = []
        for idx in range(8):
            sel = f"#rqAnswerOption{idx}"
            try:
                loc = page.locator(sel).first
                if loc.is_visible(timeout=250):
                    classes = (loc.get_attribute("class") or "").lower()
                    if "disabled" not in classes and "correct" not in classes and "wrong" not in classes:
                        numbered_visible.append(loc)
            except Exception:
                continue

        if numbered_visible:
            target = random.choice(numbered_visible)
            try:
                target.click(timeout=4000)
                clicks += 1
                clicked_this_round = True
                time.sleep(random.uniform(1.5, 2.8))
            except Exception as exc:
                logger.debug("Click on numbered quiz option failed: %s", exc)
        else:
            # Generic quiz option tiles (.rqOption, .b_cards)
            for sel in (".rqOption", ".b_cards"):
                try:
                    tiles = page.locator(sel)
                    count = tiles.count()
                    if count > 0:
                        for i in range(min(count, 8)):
                            tile = tiles.nth(i)
                            if tile.is_visible(timeout=250):
                                tile.click(timeout=4000)
                                clicks += 1
                                clicked_this_round = True
                                time.sleep(random.uniform(1.5, 2.8))
                                break
                    if clicked_this_round:
                        break
                except Exception:
                    continue

        if not clicked_this_round:
            # Check if a "Next" or "Start" button appeared mid-quiz
            if _click_start_quiz_if_present(page):
                continue
            break

        logger.debug("Quiz iteration %d/%d complete.", iteration + 1, MAX_QUIZ_ITERATIONS)

    return clicks > 0


def solve_activity(page: Page, llm_api_key: str = "") -> str:
    """Inspect an opened Rewards activity tab and complete any poll or quiz found.

    Returns a short label describing what was handled ('poll', 'this_or_that', 'quiz', 'view').
    """
    try:
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        time.sleep(random.uniform(1.5, 2.5))

        # 1. Daily Poll
        if _solve_daily_poll(page):
            return "poll"

        # 2. Start Quiz button if present
        started = _click_start_quiz_if_present(page)

        # 3. This or That vs Lightspeed / Supersonic / Warp Speed quiz
        if _is_this_or_that(page):
            if _solve_this_or_that(page, llm_api_key=llm_api_key):
                return "this_or_that"

        if started or page.locator("#rqAnswerOption0, .rqOption, .b_cards").count() > 0:
            if _solve_standard_quiz(page):
                return "quiz"

        # 4. Simple informational / click-through activity
        try:
            page.mouse.wheel(0, random.randint(200, 450))
        except Exception:
            pass
        return "view"
    except Exception as exc:
        logger.warning("Quiz/activity handler encountered an error: %s", exc)
        return "error"
