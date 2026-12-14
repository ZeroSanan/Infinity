"""pytest config. The older suites are plain scripts (python3 tests/<file>.py) that
call sys.exit at import, so pytest must not collect them."""
collect_ignore = [
    "test_level_watcher.py",
    "test_price_alerts.py",
    "test_movers.py",
    "test_mover_events.py",
]
