# Regression checks

Host source isolation: `test_shared_service.py`, `test_widget_store.py` and `test_widget_panel.cjs` exercise Codex, DeepSeekRuntime and unknown task separation, batch archival and explicit user session-end confirmation. Confirmation preserves task outcomes and pending review, rejects stale state, and does not infer success from host archival.

Source registration tests verify that classification changes cannot leak data into an older unknown-source view.

Session catalogue: `test_widget_store.py` verifies one row and one count per `session_id`, pagination/search across nested records, and unfinished parallel work when the foreground is complete. `test_widget_panel.cjs` exercises nested record switching, exact historical deep links, historical-title search, foreground changes while its iframe is hidden, and whole-session manual archival without changing the session total. `test_codex_session_binding.py` checks explicit binding, positive archive lookup, domain changes and instance isolation. None of these tests deletes tasks or installs the plugin.








The widget wheel regression checks the intersection of the iframe, scroll container and viewport before sending wheel input.


`node tests/test_widget_panel.cjs` runs the native widget's canonical HTML shell against a real isolated HTTP service in headless Chrome. It checks the live catalogue, fixed instance selection, unchanged `app.html`, automatic refresh, Excel/HTML downloads, the eight-task limit, selected-only inner scrolling, single/tiled switching, dark/light themes, manual sidebar folding through 320–1024 px resizes and task preservation after closing. `test_widget_store.py` covers current/parallel/archive identity, frozen results, read-only selection, cache invalidation, pagination and corrupt-session warnings. `test_shared_service.py` also checks scoped read-only widget credentials, blocked mutations, Origin/Host validation and expiry. These checks do not launch the user's browser or prove native AppKit behavior; native window and export acceptance is a separate macOS check.

Run from the repository root. The backend suite needs only Python 3:

`test_execution_lifecycle.py` replays single-attempt/multiple-run rejection, automatic failed/blocked closeout, exact run identity across retries, late and conflicting receipts, durable rejected-closeout recovery, bounded structured split decisions and real supervised subprocess exits. Workers and receipts use isolated temporary session directories; no existing task or service is changed. `test_execution_lifecycle_app.cjs` checks the live task rows and offline exports against the same isolated backend. See [execution lifecycle protocol](../docs/protocol/execution-lifecycle.md) for managed versus caller-declared receipts and host limits.

```sh
python3 -m unittest discover -s tests -v
```

The browser suite uses Playwright and an installed Chrome, runs the actual `app.html` in an iframe, and connects a simulated MCP Apps parent to the actual Python server:

```sh
node tests/test_app.cjs
node tests/test_plan_operations_app.cjs
node tests/test_interaction.cjs
node tests/test_export.cjs
node tests/test_export_river.cjs
node tests/test_view_mode_regressions.cjs
node tests/test_app_audit_regressions.cjs
node tests/test_shared_service_app.cjs
node tests/test_responsibility_app.cjs
node tests/test_history_loading_app.cjs
node tests/test_request_queue_app.cjs
node tests/test_parallel_roots_app.cjs
node tests/test_parallel_archive_app.cjs
node tests/test_handoff_closure_app.cjs
node tests/test_selective_view_app.cjs
node tests/test_record_loading_app.cjs
```

The live workspace regression is `node tests/test_package_distribution_app.cjs`. It creates 16 groups and 128 leaves through the real backend, checks scoped filtering and search, opens the relevant record, switches between outstanding results, and returns from archived history. Set `TASK_PROGRESS_BROWSER_ARTIFACTS` to record the served panel at 320, 390, 768, and 1280 pixels in both host themes.

`node tests/test_dense_packages_app.cjs` covers a single package with 128 tasks, uneven packages with 240/3/5 tasks, and a 1000-task layout stress case at 320, 390, and 1280 pixels in both themes. It checks matrix cell geometry, 10-item global pagination, 24-item historical tree pagination, full-set search and filtering, focus jumps, refresh retention, independent historical pages, and opening an initially empty history tab while a snapshot refresh is in flight. Its screenshots use the production HTML and an isolated backend; they are not native host screenshots.

`node tests/test_task_detail_ux.cjs` covers accepted/resolved, pending review, running, failed, accepted-but-open, rejected, synthesized groups, and archived tasks at 320/390/900 px in both themes. It checks plain default results, hidden raw metadata, preserved failure reasons, and real evidence/attempt/review/title-history disclosures, capturing 48 default views plus 8 expanded-record views. It uses the isolated real backend and a simulated MCP Apps host, not a native host. `TASK_PROGRESS_BROWSER_ARTIFACTS` selects its evidence directory.

`node tests/test_workspace_navigation_app.cjs` checks the three workspace tabs, keyboard focus, lazy history, revision records, the leaf progress bar, task status and atomic-task compatibility.

Make `playwright` available through normal Node module resolution or set `NODE_PATH` to an existing package directory. `TASK_PROGRESS_BROWSER_CHANNEL` can select another already-installed Playwright channel; it defaults to `chrome`. No dependency or browser is installed by the tests.

Fixtures use temporary session directories and temporary export files. They never read or modify existing task sessions or Downloads. The browser checks exercise real timers, reordered replies, historical iframe mounts, clear/recreate ordering, and the real export click handler. `validate_exports.py` independently checks the generated workbook using ZIP/XML parsing, including synthesis and retry records.

`test_interaction.cjs` also checks focus, text selection and nested scrolling across automatic and changed-state refreshes, keyboard toggles, retry records, theme changes, 280–900 px layouts, transient failures and delayed replacement cards. Set `TASK_PROGRESS_TEST_ARTIFACTS` to an output directory to retain screenshots. `test_export.cjs` uses the real save handler in a child process with an isolated `Path.home()`; it checks leaf task titles and Unicode filename boundaries. `test_export_river.cjs` saves and opens a real offline report with three current plans, nested tasks, retry/review records and repeated archived task IDs. It verifies collapsed defaults, main-path visibility, nested/bulk/keyboard controls, river/table switching, OLD→NEXT replan provenance, safe literal hostile text, complete table records, 320–1280 px layouts and reduced motion. Readability checks expand a seven-level tree with a long mixed-language title, verify capped indentation and node boundaries, complete status badges on an independent line, distinct direct-child/bottom-level counts, and compact start-only/end-only/missing/cross-day time summaries with raw timestamp tooltips. Attention checks cover fixed semantic colors across all six themes, current-only leaf counts, collapsed parent badges, matching table states and neutral history/cancellation/unrecorded acceptance. Theme checks cover six light palettes, the porcelain-blue default under a dark OS, per-report preference persistence, invalid or unavailable storage and preservation of view/disclosure state. It retains `/tmp/task-progress-export-preview.html` for visual inspection; SQLite-only boundaries are checked by `test_history_loading_app.cjs`. Run browser scripts sequentially; each normally takes less than one minute.

The simulated host captures export-save requests; the backend save function is tested separately. This is not a native Codex host or Excel end-to-end test. Keep generated logs, runtime snapshots and manual audit evidence locally; they are not part of the regression suite or release source.

`test_plan_operations.py` validates isolated running snapshots, idempotent retries, safe dependency/order/group edits, stale and unsafe rejection, old data compatibility and preservation through replanning and task archive. `test_plan_operations_app.cjs` exercises lazy display of snapshots and revisions in Chrome with an isolated server.

`test_app_audit_regressions.cjs` reads the packaged HTML through `resources/read`, verifies manifest version injection, checks linear and failed/cancelled delivery summaries and root acceptance records, freezes archived elapsed time, and replays a fullscreen registration that executes after the real 15-second RPC timeout. Set `TASK_PROGRESS_BROWSER_ARTIFACTS` to retain its screenshots, exported HTML and protocol trace. The backend `test_state_revision_fixes.py` covers persistent initialization keys, linear attempt isolation, and stale mode registrations; `test_hook_runtime.py` checks both hooks with a configured Python and an otherwise empty PATH.

`test_shared_service.py` uses a real isolated HTTP daemon to verify concurrent clients, identical JSON-RPC IDs, session isolation, initialization idempotency, authentication, duplicate-daemon exclusion, and graceful/crash restart persistence. `test_service_manager.py` uses temporary homes, real loopback health fixtures, and a fake launchctl runner to test install/upgrade rollback and ownership checks without modifying the user's service. `test_shared_service_app.cjs` connects the real browser UI through HTTP, exercises two chats and fullscreen restoration, and confirms every response comes from one daemon. Set `TASK_PROGRESS_BROWSER_ARTIFACTS` to retain its screenshot and result. The browser host is simulated; native Codex transport acceptance is recorded separately in the review evidence.

For native transport acceptance, run `python3 -B tests/check_codex_http_transport.py --codex /absolute/path/to/codex`. It starts two disposable app-server clients and an isolated HTTP daemon, discovers tools, and reads the UI resource without creating chats or sending model turns. Add `--installed` to verify the installed plugin's transport and existing shared service, or `--output result.json` to save the credential-free result.

Responsibility regressions cover planned executors, explicit reassignment, post-spawn agent binding, result submission, separate main-session acceptance/rejection, dependency gates, and retry invalidation. `test_delegation_policy.py` runs the skill's published JSON examples through public JSON-RPC wire responses against isolated backend state, including sequential complex work delegated to subagents. `test_responsibility_app.cjs` verifies the actual app and offline exports distinguish pending review, rejected work, accepted-but-open reports, resolved results, and legacy records without inventing acceptance history. These checks validate workflow declarations and transitions; they do not authenticate Codex callers or control work performed through other tools.

`test_history_loading_app.cjs` verifies compact polling, on-demand full history, exact snapshot cache binding, delayed full-response rejection, complete HTML/XLSX exports, fail-closed export on unavailable current JSON history, warnings on bounded or unavailable SQLite excerpts, and separate JSON/SQLite read-only provenance. All fixtures and exports are isolated. The SQLite display preserves old status values and does not infer current-protocol acceptance.

Historical running-duration checks install a pre-protocol snapshot into a separate private fixture session and verify task bytes stay unchanged while browsing. Live task replacement fixtures finish their old goal first; they do not use replacement reasons to bypass running-attempt guards. Browser fixture processes isolate both JSON sessions and the legacy SQLite path (or HOME for the HTTP daemon). SQLite-only exports are checked to contain no invented current plan, round, pending status or 0/0 progress.

`test_request_queue.py` covers independent instances, FIFO activation, registration and activation retries, original request/context preservation, cancellation, stale writes, atomic activation failure, and controlled thread interleavings with delayed responses. `test_request_queue_app.cjs` verifies real pending submissions and dependency blocking, accepted progress versus root synthesis, queue visibility, parallel roots, foreground protection, and archived-origin versus current-return guidance. These checks do not prove host-side automatic scheduling; request queues and recovery context are currently outside the HTML/XLSX export scope.

Parallel roots now render directly in the task network. `test_parallel_roots_app.cjs` verifies sibling placement, instance-scoped duplicate node IDs, stable expansion, independent review states, foreground activation, cached payload placeholders and cancelled requests. The request-queue browser test uses the same inline roots instead of a preview switch. Backend projection tests ensure all roots share one captured revision and that reads do not change stored nodes or include recursive history.

Resolved parallel roots move into task history after every node is resolved and root synthesis is complete. Open, failed and cancelled work stays visible until an explicit parent closure review or accepted handoff closes it; original outcomes stay unchanged. `test_request_queue.py` covers frozen acceptance snapshots, explicit retry/reappearance, stale writes, read-only projection of old completed instances, history pagination and deduplication across foreground activation. `test_parallel_archive_app.cjs` verifies lazy history, independent disclosure/export keys for repeated acceptances of the same instance, compact refresh and complete HTML/XLSX evidence. Instances remain addressable by their original ID; only an explicit retry may reopen a completed instance. These are isolated backend and Chrome checks, not native Codex host acceptance.

`test_handoff_closure.py` covers pending-to-accepted handoff reconciliation, a target in an archived instance's old epoch, a cancelled source leaf with no attempt, rejected/stale/self/cyclic/incomplete mappings, source result bindings, cancellation closure continue/accept decisions, unchanged nodes, frozen retry archives, unresolved dependency protection and selective audit receipts/queries. Run it with `python3 -m unittest discover -s tests -p test_handoff_closure.py -v`. `test_handoff_closure_app.cjs` runs the real app and isolated server in Chrome, checks two resolved plus one cancelled parent waiting for synthesis, then handoff/closure history and complete HTML/XLSX acceptance evidence. No live session or shared service is involved.

The request-queue browser test also checks collapsed context with a visible queue count, concise task rows retaining role, bound agent, model and reasoning effort, a result summary on task expansion with separately collapsed execution/binding/review/evidence details, full records on demand, refresh persistence, and disclosure isolation when the task instance changes.

Selective-query checks use raw wire responses, not a helper that expands receipts into snapshots. `test_selective_query_wire.py` covers overview/tree/tasks/records/context/history/full, pagination and revision mismatch, complete selected-instance records, compact peers, and paginated ready dependencies. `test_tool_response_performance.py` measures serialized UTF-8 response bytes on fixed synthetic fixtures; it does not measure model tokens or native Codex message-expansion latency. Mutation and render receipts must not contain task trees, summaries, evidence, or request bodies.

`test_selective_view_app.cjs` checks the app-only read path, bootstrap loading, receipt refresh and identity rows. `test_record_loading_app.cjs` checks lazy record cache identity, concurrent requests, late peer replies and retry after failure. The app can consume old snapshots, but an already-mounted old iframe must be reopened for new JavaScript; saved old tool messages cannot shrink retroactively. `test_hook_runtime.py` also checks selective-query reminders on startup, resume, compaction, forks and new prompts. These remain isolated source/Chrome checks; installation and native host behavior require separate evidence.

`test_auto_display.py` and `test_auto_display_app.cjs` cover one-time latest render intent consumption, concurrent mounts, existing fullscreen leases, teardown, close/poll/replay, explicit reopening, initialize/bootstrap ordering, capability refusal and actual-mode replies. The app test uses real Chrome and a simulated host connected to the actual isolated backend; it does not establish native Codex tab visibility or prevent a host from briefly creating historical surfaces before JavaScript starts.

`test_dynamic_numbering_app.cjs` verifies multi-level numbering, reversed prerequisites, current child-order/dependency changes, inserted prerequisites, inherited group and cross-branch constraints, valid interleaving branches, same-ID parallel isolation, hierarchy changes, actual backend replanning/history, and a real backend insertion with its badge and reason. Some reorder snapshots remain synthetic. It uses real Chrome and the isolated backend; node identity, expansion, focus and selection survive reordering, including the older-host DOM-move fallback. No native host claim is made.

时间生命周期回归：`python3 tests/test_time_lifecycle.py` 验证临时会话中的开始、直接收尾、拆分、重试及综合验收失效；`node tests/test_time_lifecycle.cjs` 验证派生时间和跨尝试累计（可设置 `TASK_PROGRESS_REFERENCE_SNAPSHOT` 只读核对真实冻结样本）；`node tests/test_time_lifecycle_app.cjs` 验证在线详情、延迟历史加载、离线时间线/表格/XLSX 与隔离导出文件安全。

`node tests/test_realistic_time_axis.cjs` 使用独立的 20 节点模拟数据，核对 17 组父子时间及像素包含关系、统一刻度、重试间等待与累计执行、重规划、未开始任务和响应式布局。设置 `TASK_PROGRESS_DEMO_DIR` 可保留正式导出的 HTML、模拟数据 JSON、验证结果与桌面/笔记本截图；默认保持主任务展开入口、子任务收起。

`test_dsh_bundle.py` covers the DeepSeekRuntime (dsh) packaging in `plugins/task-progress/dsh`. Packaging cases assert that the bundle version follows `.codex-plugin/plugin.json`, that it ships one `cordis.patch.yml` row for its own package, that no `@deepseek-ai/*` import or dependency exists (a linked profile bundle cannot resolve those in this dsh version), and that `app.html`, `server.py` and the skill bodies are referenced from the Codex plugin instead of being copied. Behaviour cases run the real ES modules through Node: JSON Schema `required[]` becomes `required: true` in the DSH parameter dialect, unknown `anyOf` branches keep their type, server text becomes the tool value and rendered content, server-side `isError` surfaces as a tool error, the shipped skills register with a directory `resourceBase` and stripped frontmatter, and the exported `createPanelRoute` serves `app.html` at 200 with the version placeholder replaced, returns `404` for other paths and relays JSON-RPC — preserving ids, answering notifications with `202` and mapping relay failures to `502`. Nothing here starts Python, touches `~/.cache/task-progress` or requires an installed dsh profile, so it does not verify the live card, the panel inside the Web GUI or Codex-side installation.

`test_dependency_navigation_app.cjs` checks the visible plan tree against an isolated backend: dependency numbers, branch reveal, notification/manual/actual timer refresh, wrapped trace text, single-edge switching, endpoint error below 3 px, and touch interactions at 320/360/430 px. It also checks missing/resolved targets, parallel instance identity and snapshot refresh.

`test_progress_motion_app.cjs` uses projected progress snapshots to check synchronized bar/number interpolation, uninterrupted retargeting, unchanged refreshes, decreasing progress, immediate ARIA target values, reduced motion, plan switches, idle animation cleanup and teardown. Run with `node tests/test_progress_motion_app.cjs` in the same browser environment.

The dependency-navigation regression also starts and ends real main-session attempts to exercise serial waiting (`main_session_waiting_on`) independently of graph blocking. It checks the separate caption, numbered links to earlier/later rows, occupant changes, refresh retention, touch, and release on finished/open outcomes without changing graph readiness. `test_blocked_reason_tree.cjs` checks both waiting kinds on the visible tree.
