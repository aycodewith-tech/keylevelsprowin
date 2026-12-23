AYTRADES KEYLEVELS - Windows build
==================================

This folder is the same app as the macOS reference copy, prepared for Windows. The
scanner, the detectors, the trade maths, the risk gate, the auto-trader, the alerts,
the chart and the dashboard are the same code. What is Windows-specific is listed
under "What is different in this build" below.

README.md stays the full manual for every feature. This file is the Windows setup,
what changed for Windows, and how to prove it works on your machine.

1. What you need
----------------
* Windows 10 or 11, 64-bit.
* Python 3.11, 64-bit, from python.org (3.10+ works; 3.11 x64 is what is tested).
* Microsoft Edge WebView2 Runtime - already present on current Windows 10/11; the
  preflight tells you if it is missing and where to get it.
* The desktop MetaTrader 5 terminal, installed and signed in to your broker account,
  with "Algo Trading" enabled in the terminal (the toolbar button must be green).

2. First run
------------
Double-click **Run Windows.cmd**. It
  1. creates a local .venv-win on first use,
  2. installs requirements.txt into it (pywebview, mcp, MetaTrader5, Pillow, plus
     pythonnet and pywin32 which those pull in on Windows),
  3. runs win_preflight.py and stops if anything FAILED, so a setup problem is named
     instead of the window silently refusing to open,
  4. starts the app.

Check the setup at any time without launching the window:

    Check Windows.cmd                  setup check only
    Check Windows.cmd --live           setup check + one read-only MT5 scan
    Check Windows.cmd --live --connection local      force the local terminal

or from a Command Prompt inside this folder:

    .venv-win\Scripts\python.exe win_preflight.py --live

Every line prints PASS / WARN / FAIL / SKIP and the exit code is 1 if anything FAILED.
The check is read-only: it never reaches the order path.

3. Command line
---------------
    "Run Windows.cmd"                    start the dashboard
    "Run Windows.cmd" --device           print detected OS, WebView and connection order
    "Run Windows.cmd" --check            one read-only MT5 scan, prints a JSON summary
    "Run Windows.cmd" --check --connection local     force the local MetaTrader5 bindings
    "Run Windows.cmd" --check --connection mcp       force the ARIA MCP transport

A healthy --check prints status "Live", account true, transport "Local MT5" and a
candle count for all seven frames (D1 H8 H4 H1 M15 M5 M1).

4. Which MetaTrader 5 transport is used
---------------------------------------
* **auto** (default on Windows): the local MetaTrader5 python bindings first; if they
  are unavailable, the ARIA `metatrader` stdio MCP server from %USERPROFILE%\.aria\
  mcp_servers.json.
* **local**: only the bindings. This is the normal Windows path - orders, "Enter now"
  and View chart all go through the terminal directly.
* **mcp**: only the ARIA MCP server.

Set the env var AYTRADES_MT5_EXEC=mcp to force orders (ticket / Enter now / View chart)
over MCP while the scanner still uses the bindings.

The terminal is looked up in this order: %AYTRADES_MT5_TERMINAL%, %MT5_PATH%, then
C:\Program Files\MetaTrader 5\terminal64.exe. If your terminal lives anywhere else
(broker-branded installs such as FTMO MetaTrader 5), set AYTRADES_MT5_TERMINAL to the
full path of its terminal64.exe. The preflight prints the path it will use, and suggests
any terminal64.exe it finds in a Program Files sub-folder.

5. Where your settings live
---------------------------
    %LOCALAPPDATA%\AYTRADES KEYLEVELS\state.json

Separate from the macOS file (~/.aytrades-keylevels/state.json), so the two installs
never overwrite each other. Delete the file to start from defaults.

6. What is different in this build
----------------------------------
Everything below is the only functional difference from the macOS reference copy:

* **Orders now attach to the configured terminal.** `tickets.mt5_link()` called
  `MetaTrader5.initialize()` with no path, and the scanner (`local_mt5.py`) only honoured
  AYTRADES_MT5_TERMINAL. A terminal found through MT5_PATH or installed outside the
  default folder could therefore be scanned but not traded. Both now resolve the path
  through one helper (`link_status.terminal_path()`, the same one the Connection panel
  shows) and pass it to `initialize(..., timeout=12000)`.
* **win_preflight.py + Check Windows.cmd** - the setup checker described above.
* **Run Windows.cmd** runs the preflight on a normal (no-argument) launch. Argument
  runs such as --check are passed straight to app.py unchanged.
* **test_windows_e2e.py** - a 7-test end-to-end run of the Windows path (see below).
* **Broker minimum stop distance (shared fix, also in the reference copy).** The local
  MetaTrader5 bindings send SL/TP inside the market order, so the broker rejects the whole
  order when a level is too close (10016 Invalid stops) - nothing is left open. The fix
  matters on the ARIA MCP link, where SL/TP are attached after the fill: trading.build now
  refuses a ticket that sits inside SYMBOL_TRADE_STOPS_LEVEL (measured from the Bid for a
  BUY and the Ask for a SELL, exactly how MT5 checks it), the answer of modify_position is
  read from its data block, and a filled position whose stop is still refused is flattened
  by execution.send instead of being left unprotected. On Windows the same pre-check runs
  against the real symbol_info().trade_stops_level, so the refusal is shown in the ticket
  instead of coming back from the broker.

Nothing else was touched: the detectors, ticket maths, risk gate, order sender, auto
trader, alert rules and the whole dashboard are byte-for-byte the reference code.

7. Auto-trade and alerts on Windows
-----------------------------------
Same rules as the macOS build:

* **Confirmation mode** (Auto tab and the alert panel): *single step* - one switched-on
  step is enough to trade/alert; *multi-step* - every switched-on step must confirm in
  order, highest timeframe first.
* **Risk gate**: trade entry risk settings cap the risk per trade
  (`max_risk_pct`) and the broker has a minimum lot. On a small account the minimum
  0.01 lot can risk more than your ceiling, and the gate will refuse the order and say
  why in the Auto-trade log. That is the setting, not a bug.
* Auto-trade only runs while the dashboard window is open.
* **One-click escape from a multi-step block** (Auto tab): when Multi-step confirmation is on and a
  switched-on step has nothing ticked, that step can never confirm and nothing fires. The note now says
  exactly that ("Multi-step confirmation is ON and nothing is ticked for ...") and a **Use single step
  instead** button sits next to it; one click saves Confirmation mode = Single step, which is what the
  saved settings had been left on (multi) when the Auto tab kept asking for the Daily and H4 steps.

8. How this build was verified, and what is NOT verified
--------------------------------------------------------
Verified on the machine this folder was built on (macOS 15.7.9, Python 3.11.1), with a
fake MetaTrader5 module standing in for the terminal:

* `python -m unittest discover` - full suite, see the run counts reported with delivery.
* `test_windows_e2e.py` - 7 tests that run the real chain with only the bindings faked:
  local scan of all seven frames, one switched-on step producing an auto signal, the
  ticket maths, the account gate, `execution.send` -> `order_check` -> `order_send`, the
  stop loss and take profit verified on the resulting position, a second order refused
  by the open-position limit, "Enter now", the Chart tab / View chart renderer, the
  terminal path reaching `initialize()`, and the Windows branch of the preflight.
* `win_preflight.py` on both the macOS branch and a simulated Windows branch.

NOT verified here, because this machine cannot run it:

* an actual Windows desktop run - the Edge WebView2 window, the .cmd launchers, and
  winsound alert sound,
* a live attach to a real terminal64.exe and a real broker fill.

Those are exactly what the preflight and `--check --connection local` confirm on your
Windows machine. Run `Check Windows.cmd --live` there: every line should be PASS and
the scan should print status "Live" with all seven frames.
