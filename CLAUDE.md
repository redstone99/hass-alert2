# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Alert2 is a Home Assistant custom integration (`custom_components/alert2`) that replaces the
built-in `alert` integration with richer templating, event-based firing, dynamic generators,
supersede/priority logic, automation actions, and a companion web UI card. README.md provides
extensive documentation on the high-level design, features and usage. Recipes.md provides
additional usage examples. CONTRIBUTING.md and AI_POLICY.md set expectations for contributions
(concise, readable code; all tests passing; PRs must attribute the AI tool used).

Domain constant: `alert2`. Alert entities live in `alert2.*`; generator entities live in `sensor.*`.

The version lives in two places that must stay in sync: `version` in
`custom_components/alert2/manifest.json` and `const VERSION = '...'` near the top of
`custom_components/alert2/frontend/alert2.js` (machine-read by `binary_sensor.py::getUiVersion`,
so keep that line's format).

**Whenever you change `alert2.js`, increment `const INTERNAL_VERSION` near the top of that file**

## Commands

```bash
# One-time env setup (creates venv, installs deps, ensures a config/ dir for HA)
scripts/setup.sh

# Manual dependency install
pip install -r requirements.txt -r requirements_test.txt

# Run the full test suite (config in pyproject.toml; testpaths = tests)
pytest

# Run a single test file
pytest tests/test_t1.py

# Run a single test
pytest tests/test_t1.py::test_name

# Run with debug logging
pytest --log-cli-level=DEBUG

# Load the integration source from a different HA config checkout
JTESTDIR=/path/to/ha/config pytest --show-capture=no tests/test_t1.py

# Lint / type-check (no repo-specific config committed; run with defaults)
ruff check custom_components/alert2
mypy custom_components/alert2
```

There is no build step — this is a Python HA custom component plus a single hand-written JS file
(`frontend/alert2.js`), deployed by copying `custom_components/alert2/` into a Home Assistant
`custom_components` directory (or via HACS).

CI:
- `.github/workflows/unittest.yml` — installs `requirements.txt` + `requirements_test.txt` on
  Python 3.14 and runs `pytest`, on push to master, on PRs, and every 3 days (to catch HA
  upstream breakage).
- `.github/workflows/validate.yml` — HACS and hassfest manifest validation.

Frontend tests (`tests/frontend/t.html`, `t2.html`) are not run by `pytest` or CI. They run in a
web browser against a dummy HA server, so running them requires a browser:

1. One-time, after each install or upgrade of `pytest-homeassistant`: the dummy server needs a
   real HTTP server, so in `venv/lib/python3.*/site-packages/pytest_homeassistant/plugins.py`
   change the decorator on `def disable_http_server` from `@pytest.fixture(autouse=True)` to
   `@pytest.fixture(autouse=False)`. Without this the server fails at startup with an assertion
   saying HTTP did not start. Reinstalling or upgrading the package undoes the change.
2. Start the server (listens on port 50005 and runs until stopped with Ctrl-C; start it in the
   background if you need to keep working):
   ```bash
   pytest --show-capture=no tests/dummy_server.py
   ```
3. Open http://localhost:50005/jtest/t.html and http://localhost:50005/jtest/t2.html in a
   browser. Each page runs its tests on load; the `Test: ...` heading at the top ends with
   `Test: All done` on success or `Test: Ended with errors` on failure. Failing assertions are
   logged to the browser console (`assert failed ...`), so open the dev tools to see details.
4. `t2.html` changes stored UI data on the server. If it reports `Server data not empty. Needs
   restart`, stop the server and start it again before reloading the page.

`dummy_server.py` serves `tests/frontend/` at `/jtest` and `custom_components/alert2/frontend/`
at `/js`, bypasses auth, and exposes `POST /api/alert2test/tcheck` so pages can reset config, set
entity states, and read UI store data.

## Architecture

### Central coordinator

`Alert2Data` (`__init__.py`), stored in `hass.data[DOMAIN]`, owns everything:
- `alerts` — `{domain: {name: ConditionAlert}}`
- `tracked` — `{domain: {name: EventAlert}}`
- `generators` — `{name: AlertGenerator}`
- `component` / `sensorComponent` — `EntityComponent`s for the `alert2` and `sensor` domains
- `supersedeMgr`, `supersedeNotifyMgr`, `delayedNotifierMgr`, `uiMgr`

Startup: `async_setup()` (YAML) and `async_setup_entry()` (config entry) both call `init2()`,
which is idempotent (guarded against double-init) and is also called again on `alert2.reload`.
`init2()` applies built-in defaults, then YAML defaults, then merges UI-stored settings, declares
the three built-in internal alerts, starts `DelayedNotifierMgr` (30s startup grace period so
notify platforms finish loading), installs an asyncio exception handler, and registers services.
`processConfig()` then loads YAML alerts/tracked and UI-created alerts, and schedules entity
registry GC after a 10s delay. Alerts with `early_start=false` only start watching after
`EVENT_HOMEASSISTANT_STARTED`.

Other setup pieces:
- `config_flow.py` — trivial single-instance config flow (no options).
- `binary_sensor.py` — loaded automatically (no user YAML needed); creates
  `binary_sensor.alert2_ha_startup_done`, whose attributes carry `start_time`,
  `manifest_version` and `js_version` (the latter parsed from `alert2.js`).
- `Alert2Data.setup_frontend()` — serves `frontend/` at `/alert2/frontend` and registers
  `alert2.js?v=<manifest version>` as a Lovelace resource (storage mode), falling back to
  `add_extra_js_url` in YAML mode. The card's UI code lives entirely in `frontend/alert2.js`.
- Services are declared in `services.yaml` and registered in `init2()`: `reload`, `report`,
  `notification_control`, `ack`, `unack`, `toggle_ack`, `manual_on`, `manual_off`, `ack_all`,
  `get_display_msg`, `action_control`.

### Entity model (`entities.py`)

Three alert entity types, all deriving from `AlertCommon(Entity)` → `AlertBase(AlertCommon,
RestoreEntity)`:

- **`EventAlert`** — fires on a HA trigger spec plus optional condition template. State is the
  ISO timestamp of last fire, or `"has never fired"`. An `EventAlert` with no trigger is a
  "tracked" alert, fired only via the `report()` Python API (used for `alert2.error` etc.).
- **`ConditionAlert`** — on/off state driven by `condition`, `threshold` (numeric hysteresis),
  or split `condition_on`/`condition_off`/`trigger_on`/`trigger_off`. Supports `supersedes`,
  `delay_on_secs`, `done_notifier`, `done_message`, `reminder_message`, and `actions_on` — an HA
  script (`script.Script`, with `mode`/`max` options) run each time the alert starts firing,
  controllable via the `alert2.action_control` service (`run`/`cancel`). `actions_on` needs async
  validation, done in `config.async_validate_condition_alert()` after the voluptuous pass.
- **`AlertGenerator(AlertCommon, SensorEntity)`** — wraps a Jinja2 `generator:` template that
  produces a list; for each element it incrementally creates/destroys child `EventAlert` or
  `ConditionAlert` entities (not recreated wholesale on every list change). Lives in `sensor.*`,
  not `alert2.*`. Injects `genElem`/`genEntityId`/`genIdx`/`genGroups`/`genRaw` into child
  templates, and must use `rawConfig` (not the already-processed config) when building children,
  to avoid double-interpreting template fields.

Supporting classes in `entities.py`: `TriggerCond` (wraps `async_initialize_triggers` plus an
optional condition template), `Tracker` (wraps `async_track_template_result`, handles Bool/Str/
Float/List coercion, blocks template self-reference to avoid feedback loops), `MovingSum`
(10-bucket sliding-window counter backing throttling).

Supersede classes live in `__init__.py`: `SupersedeMgr` is a directed graph (`supersedesMap`/
`supersededByMap`) with transitive traversal and cycle detection — when touching supersede logic,
keep both maps consistent. `SupersedeNotifyMgr` resolves near-simultaneous firings between related
alerts using an `asyncio.Event` + `asyncio.wait_for(timeout=debounce_secs)` so a higher-priority
alert can preempt a lower one's notification.

### Notification pipeline

```
report() / trigger fires
  → AlertBase._notify_pre_debounce()      builds message, updates last_fired_time
  → SupersedeNotifyMgr.processNotify()    waits debounce_secs if a superseding alert may fire
  → AlertBase._notify_post_debounce()     can_notify_now() checks snooze/throttle/reminder timing,
                                           resolves notifier list via notifierTemplateToList()
  → hass.services.async_call('notify', ...)
```

`_notify_pre_debounce()` does not itself call `async_write_ha_state()` or `reminder_check()` —
callers must do both. Both new entity-platform notifiers (`notify.send_message`, matched via
entity registry) and legacy service-based notifiers are supported; `notifierExists()` checks both.
`NotificationReason` enum: `Fire`, `ReminderOn`, `StopFiring`, `Summary`, `SnoozeEnded`,
`ReminderToAck`. `last_tried_notify_time` is persisted in `extra_state_attributes` and restored
across restarts alongside `last_notified_time`. Reminder scheduling (`reminder_frequency_mins`, escalating intervals) is
centralized in `AlertBase.reminder_check()`, which cancels/reschedules on every state change,
ack, snooze, or throttle transition.

### Config schemas (`config.py`)

Voluptuous schemas: `DEFAULTS_SCHEMA`, `SINGLE_TRACKED_SCHEMA`, `SINGLE_ALERT_SCHEMA_EVENT_{NO_GEN,GEN}`,
`SINGLE_ALERT_SCHEMA_CONDITION_{NO_GEN,GEN}`, `TOP_LEVEL_SCHEMA`. `check_off()` enforces that
`condition`/`threshold` are mutually exclusive with `condition_on`/`condition_off`. Custom
validators: `boolTemplate`, `floatTemplate`, `jtemplate`, `jstringList`, `jProtectedTrigger`,
`jProtectedGeneratorTrigger`. `JTemplate` extends `template_helper.Template` to move `domains` →
`domains_lifecycle` (avoids expensive state tracking for generator templates) and adds the
`entity_regex` Jinja2 filter — use `JTemplate` for generator templates, `cv.template` for regular
alert templates.

### UI layer (`ui.py`)

`UiMgr` persists UI-created alerts and global settings via HA's `Store` (key `alert2.ui`), serves
`POST /api/alert2/manageAlert` (load/create/update/delete/validate/search), and WebSocket commands
for alert listing, top-config, and entity navigation. Config layering is YAML overridden by UI
settings, merged in `Alert2Data.noteUiUpdate()` — never mutate `rawYamlBaseTopConfig` directly.
`loadAlertBlock` in `__init__.py` processes alerts in two passes (supersedes registration, then
entity declaration) to support forward references between alerts.

### Internal error reporting

`util.report(domain, name, message)` fires the `alert2_report` HA bus event, handled by
`Alert2Data.handle_event_report`. Three internal alerts are auto-declared unless
`skip_internal_errors: true`: `alert2.error`, `alert2.warning`, `alert2.global_exception`
(throttled 20/60min by default). Use `reportIfSafe()` inside `alert2.error` handling itself to
avoid infinite recursion.

### Entity IDs and keys

Entity IDs are always `alert2.<slugify(domain + "_" + name)>`, generated by
`getPreferredEntityId(domain, name)`. `domain` + `name` (not `entity_id`) is the logical key for
every alert everywhere in the codebase.

### Task helpers

`create_task()` vs `create_background_task()` (in `util.py`) both wrap HA task creation with
exception reporting and tracking in `global_tasks`. Prefer `create_background_task` for
long-running loops, `create_task` for one-shot work.

## Testing notes

- Tests use `pytest-homeassistant` (the HA-published package; module `pytest_homeassistant`,
  e.g. `from pytest_homeassistant.common import MockConfigEntry`) — not the older
  `pytest-homeassistant-custom-component`. Its version tracks HA's, and `requirements_test.txt`
  leaves it unpinned so it pulls a matching `homeassistant`.
- `pyproject.toml` sets `asyncio_mode = "auto"` (plain `async def test_*`, no marker), puts the
  repo root on `pythonpath`, and passes `-p no:respx` so HA can install its httpx alias before
  respx is imported.
- `conftest.py` provides the `service_calls` fixture (a `CallCollector` that monkeypatches
  `ServiceRegistry.async_call` to record `notify.*` calls, then still forwards them), an autouse
  `global_setup_teardown` fixture, and a `pytest_runtest_setup` hook that re-enables sockets for
  localhost only. `JTESTDIR`, if set, is prepended to `sys.path` to load the integration from
  another checkout.
- `test_t1.py` and `test_ui.py` each define their own autouse `auto_check_empty_calls` (asserts no
  unprocessed notify calls remain at test end — pop every expected notification via
  `service_calls.popNotify*`) and `auto_enable_custom_integrations` fixtures. Tests that
  deliberately raise uncaught exceptions must be added to `IGNORE_UNCAUGHT_EXCEPTIONS` there.
- In tests, follow the alert naming convention used by the existing tests: alert names are `t1`, `t2`,
  etc. (e.g. `{ 'domain': 'test', 'name': 't1', ... }`), not descriptive or ad hoc names.
- Both test files set `alert2.gGcDelaySecs = 0.1` to speed up entity registry GC; `test_ui.py`
  also sets `ui.SAVE_DELAY = 0`.
- `test_t1.py` covers core alert types, generators, supersede, throttle, snooze, reload, actions;
  `test_ui.py` covers the REST/WebSocket UI layer. Frontend tests (`tests/frontend/t.html`,
  `t2.html`) run in a browser via `dummy_server.py` — see Commands.

## External developer API

Other integrations can fire Alert2 event alerts programmatically:

```python
from custom_components.alert2 import declareEventMulti
await declareEventMulti([{'domain': 'my_integration', 'name': 'connection_lost'}])

from custom_components.alert2.util import report
report('my_integration', 'connection_lost', 'Lost connection to device XYZ')
```

`report()` is synchronous and thread-safe (uses `loop.call_soon_threadsafe()`), so it can be
called from worker threads.
