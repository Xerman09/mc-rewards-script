# Microsoft Rewards Automation Agent (PH Optimized)

A background-capable Python + Playwright automation agent built to collect **100% of web-accessible Microsoft Rewards points** daily, tuned specifically for the **Philippines Member / Silver / Gold tier system** and tracking progress toward a **₱500 Puregold Gift Card (11,965 points)**.

> **Scope Note:** This agent automates all browser-accessible tasks (Bing Desktop & Mobile searches, Daily Set, Weekly Streaks / 12-week puzzle stamps, Level-Up tasks, Polls, Quizzes, More Activities, Punch Cards, Default Search Bonus, and Bing Star Bonus engagement). Native app-only tasks like **Read to Earn (+30 pts/day)** on the Bing Mobile App cannot be run via desktop browser, so the agent logs a daily reminder upon completion.

---

## Features

- **Persistent Edge Fingerprint (`src/browser.py`):** Uses a persistent Chromium profile (`./ms_profile`) with Microsoft Edge Desktop and Edge Mobile User-Agents to preserve 2FA/Passkey logins and qualify for the Monthly Default Search Bonus.
- **PH Tier & Puregold Goal Tracker (`src/tracker.py`):** Reads total points, today's earned points, current PH tier (`Member`: 15 pts/day, `Silver`: 30 pts/day, `Gold`: 60 pts/day), remaining search caps, rolling daily average ETA, and alerts you when you reach `11,965` pts (with a reminder to apply your 200-pt Gold monthly redemption voucher).
- **Dynamic PH & Global Search Topics (`src/topics.py`):** Pulls fresh queries daily from Google Trends Philippines RSS and Wikipedia's Random Summary API, backed by a 110+ natural query fallback list and 7-day deduplication (`logs/used_queries.json`).
- **Organic Bing Star Bonus Searcher (`src/searcher.py`):** Types with human keystroke delays (`50ms–140ms`), performs randomized scrolling, simulates organic result clicks (`35%` default chance) with 5–12s dwell time, and occasionally runs natural follow-up queries.
- **Interactive Quiz & Poll Solver (`src/quizzes.py`):** Automatically completes Daily Polls, Lightspeed/Supersonic/Warp Speed quizzes, and "This or That" (with optional Gemini or OpenAI API key support in `config.json`).
- **Full Dashboard Sweeper (`src/dashboard.py`):** Prioritizes Daily Set cards (streak & 12-stamp puzzle protection), monthly tier Level-Up tasks, More Activities, and Punch Cards.
- **Headless Background Daemon (`src/main.py`):** Runs silently with jittered cooldowns (`cooldown_minutes +/- cooldown_jitter_minutes`) until 100% of daily web-accessible points and tasks are complete.

---

## Project Structure

```text
mc-rewards-script/
├── .gitignore            # Ignores ms_profile/, logs/, __pycache__/, .env
├── config.json           # User settings (goal, delays, headless toggle, LLM key)
├── requirements.txt      # Python dependencies
├── README.md             # Setup, usage, and Windows Task Scheduler guide
├── logs/                 # Rotating daily logs, used queries, and goal history
├── ms_profile/           # Persistent Chromium profile directory (gitignored)
└── src/
    ├── __init__.py
    ├── main.py           # CLI entry point (--login, --run, --daemon)
    ├── browser.py        # Persistent Playwright context factory (Edge Desktop & Mobile)
    ├── tracker.py        # Scrapes tier, points, daily caps, & Puregold goal ETA
    ├── topics.py         # Dynamic PH/Global search query fetcher (with local fallback)
    ├── searcher.py       # Organic human-like Bing search runner
    ├── quizzes.py        # Solver for Polls, Quizzes, & This or That
    └── dashboard.py      # Full sweeper for Daily Set, Streaks, More Activities, & Punch Cards
```

---

## Setup & Installation

1. **Prerequisites:** Python **3.10+** installed on Windows.
2. **Install Python dependencies:**
   ```powershell
   pip install -r requirements.txt
   ```
3. **Install Playwright's Chromium browser binary:**
   ```powershell
   python -m playwright install chromium
   ```

---

## Using the GUI (Easiest)

```powershell
python gui.py
```

This opens a local control panel at `http://127.0.0.1:8765` (only reachable from your PC). From there you can:

- **Add an account** by typing a name and clicking **＋ Add**, then click **Sign in** on its card. When you've signed in, click **“I'm signed in”** in the GUI.
- **Run once** or **Start daemon** for one account or all enabled accounts, and **Stop** at any time.
- See each account's **points, today's points, searches, tier, and goal progress**.
- Watch **live logs**, filtered by account if you want.
- Change all `config.json` options in **⚙ Settings**.

Close the terminal window (or press `Ctrl+C`) to quit. Any running job stops too.

---

## First-Time Login (`--login`)

Before running in automated headless mode, sign in once manually so your session cookies (including 2FA / Passkeys) are saved in `./ms_profile`:

```powershell
python src/main.py --login
```

1. A visible browser window will open to `https://rewards.bing.com/`.
2. Sign in to your Microsoft account and wait for the Rewards dashboard to load.
3. Return to the terminal and press **Enter** to save the session and close the browser.

---

## Usage

### Single Batch Run (`--run`)
Sweeps the dashboard, checks remaining caps, and runs one cooldown-safe batch of organic searches:
```powershell
python src/main.py --run
```

### Full-Day Background Daemon (`--daemon`)
Runs silently in the background with randomized cooldowns (`20 +/- 5 min` by default) until **100% of daily search caps and dashboard tasks are complete**, logs your Puregold goal ETA, and exits cleanly:
```powershell
python src/main.py --daemon
```

### Debugging With Visible Browser (`--headed`)
Override `headless: true` for a single run to watch the browser live:
```powershell
python src/main.py --run --headed
```

---

## Managing Multiple Accounts

You can configure multiple isolated profiles inside `config.json` under the `"accounts"` array. Each account gets its own persistent browser directory (`ms_profile/<name>/`), query deduplication history (`logs/<name>/used_queries.json`), and goal ETA tracker (`logs/<name>/goal_history.json`).

```json
{
  "headless": true,
  "cooldown_minutes": 20,
  "cooldown_jitter_minutes": 5,
  "account_delay_min_sec": 30,
  "account_delay_max_sec": 90,
  "accounts": [
    {
      "name": "main",
      "profile_dir": "./ms_profile/main",
      "goal_name": "PHP 500 Puregold Gift Card",
      "goal_points": 11965
    },
    {
      "name": "account2",
      "profile_dir": "./ms_profile/account2",
      "goal_name": "PHP 500 Puregold Gift Card",
      "goal_points": 11965
    }
  ]
}
```

1. **List configured accounts:**
   ```powershell
   python src/main.py --list-accounts
   ```
2. **Sign in to each account once:**
   ```powershell
   python src/main.py --account main --login
   python src/main.py --account account2 --login
   ```
3. **Run a single account or all enabled accounts sequentially:**
   ```powershell
   python src/main.py --account main --run
   python src/main.py --all --daemon
   ```
   *(Set `"enabled": false` on any account entry to temporarily skip it during `--all` runs.)*

---

## Configuration (`config.json`)

| Key | Default | Description |
| --- | --- | --- |
| `headless` | `true` | Run Chromium invisibly without stealing window focus |
| `goal_name` | `"PHP 500 Puregold Gift Card"` | Display name for your reward goal |
| `goal_points` | `11965` | Target points for ETA calculation and redemption alert |
| `batch_size_desktop` | `4` | Max desktop searches per cooldown cycle |
| `batch_size_mobile` | `4` | Max mobile-emulated searches per cooldown cycle |
| `cooldown_minutes` | `20` | Base wait time between daemon cycles |
| `cooldown_jitter_minutes` | `5` | Random `+/-` jitter applied to each cooldown |
| `account_delay_min_sec` / `account_delay_max_sec` | `30` / `90` | Random stagger delay between switching accounts |
| `organic_click_chance` | `0.35` | Probability of clicking and dwelling on a Bing search result |
| `min_delay_sec` / `max_delay_sec` | `6` / `14` | Random delay range between individual searches |
| `profile_dir` | `"./ms_profile"` | Directory for persistent browser cookies/session |
| `llm_api_key` | `""` | Optional Gemini (`AIza...`) or OpenAI (`sk-...`) API key for "This or That" |

---

## Windows Task Scheduler Setup (Fully Automatic Daily Runs)

To run `--daemon` automatically every morning in the background with **no visible console window**:

1. Open **Task Scheduler** (`taskschd.msc`) and click **Create Task...**
2. **General tab:**
   - Name: `Microsoft Rewards Daily Daemon`
   - Select **Run only when user is logged on** (keeps access to your user profile cleanly).
3. **Triggers tab:**
   - Click **New...** -> Begin the task: **Daily** (e.g., `8:30 AM`) or **At log on**.
   - Check **Delay task for up to (random delay): 30 minutes** for extra natural timing.
4. **Actions tab:**
   - Click **New...** -> Action: **Start a program**
   - **Program/script:** `pythonw.exe` (use the full path from `where.exe pythonw`, e.g. `C:\Users\<You>\AppData\Local\Python\...\pythonw.exe`)
   - **Add arguments:** `src\main.py --daemon`
   - **Start in:** `C:\path\to\mc-rewards-script` (the folder containing `config.json`)
5. **Conditions & Settings tabs:**
   - Check **Start only if the following network connection is available: Any connection**.
   - Check **Run task as soon as possible after a scheduled start is missed**.
   - Set **If the task is already running:** `Do not start a new instance`.
6. Click **OK** to save. You can monitor progress anytime in `logs/agent.log`.
