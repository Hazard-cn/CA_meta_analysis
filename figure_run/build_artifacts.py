"""Offline delivery assembly; no provider client is constructed."""
from .common import ORIGINAL, ROOT, RUN, DRY, REPORTS, FLAGS, iso, read, write, sha256, textfile
from .prepare import prepare

def main():
    references = [
        ('extraction_v6/transport.py', 'figure_run/transport.py', 'Adapted exact Responses count/create arguments, image messages, sanitized failure artifacts and usage settlement; added required retries and image manifests.'),
        ('extraction_v6/budget.py', 'figure_run/budget.py', 'Retained Standard cost and maximum reservation formulas and dispatch trace boundary; implemented independent integer-nanodollar ledger and contract deadlines.'),
        ('extraction_v6/legacy/production_budget.py', 'figure_run/budget.py', 'Adapted BEGIN IMMEDIATE reservation/settlement pattern; removed other providers, currency conversion, waves and unrelated per-paper policies.'),
        ('extraction_v6/launch.py', 'figure_run/launch.py', 'Adapted hidden getpass and single model preflight; added required resume, ramp-up, refill, deadlines and explicit slot approval.'),
        ('extraction_v6/schema.py', 'figure_run/schema.py', 'Reimplemented strict-schema helpers with explicit types, all-required closed objects and figure-specific fields; no legacy scientific schema reused.'),
        ('extraction_v6/packet.py', 'figure_run/packet.py', 'Adapted native-text usability and PyMuPDF rendering concepts; new inventory JPEG/full-page PNG/crop pipeline with contract DPI and padding.'),
    ]
    manifest = {'generated_at': iso(), 'original_project_read_only': True,
                'files': [{'source_path': str(ORIGINAL / src), 'source_sha256': sha256(ORIGINAL / src),
                           'destination': dest, 'destination_sha256': sha256(ROOT / dest),
                           'copy_kind': 'adapted_reference_not_whole_file_copy', 'modification_note': note}
                          for src, dest, note in references], **FLAGS}
    write(ROOT / 'figure_run/SOURCE_MANIFEST.json', manifest)
    policy = prepare()
    policy_hash = sha256(RUN / 'run_policy.json')
    prefix = '& C:\\Python314\\python.exe -B -m figure_run.'
    launch = prefix + 'launch --policy-sha256 ' + policy_hash
    execute = launch + ' --execute --authorize-total-usd 107'
    commands = f'''# Runner commands

Run these commands in interactive PowerShell from this exact worktree:

```powershell
Set-Location -LiteralPath '{ROOT}'
```

Offline self-check (no prompt, no network):

```powershell
{launch}
```

Execute only after the coordinator reviews the build:

```powershell
{execute}
```

The exact hidden prompt is `OpenAI key (hidden): `. The launcher never reads a key from an environment variable, file or credential store. It strips surrounding whitespace and prints only character count, whether whitespace was removed, and whether the key starts with sk-. It makes one non-generating model preflight before creating a ledger or dispatching papers.

Resume the SAME ledger and cap:

```powershell
{execute} --resume
```

Terminal paper statuses are skipped. Stopped/in-progress papers retain their frozen inventory, successful figure/panel results and all existing reservations. STOP_NEW_REQUESTS, hard_stop.json and deadlines are never cleared automatically. A resume command cannot bypass them. No new paper is admitted after 2026-12-01T10:50:48Z, no new request is dispatched after 2026-12-01T11:04:48Z, and starting after the 2026-12-01T11:10:48Z cutoff is refused.

Stop new admissions and dispatches while allowing in-flight calls to settle:

```powershell
{prefix}stop "Coordinator requested stop"
```

Ctrl+C has the same effect. Wait for the launcher to finalize rather than terminating its process.

Regenerate progress and REPORT offline:

```powershell
{prefix}report
```

Default paper slots={policy['paper_slots']}; figure concurrency per paper={policy['figure_concurrency']}; global in-flight cap={policy['paper_slots'] * policy['figure_concurrency']}. Any explicit `--paper-slots N` requires `--confirm-user-approved-slots`, with 1<=N<={policy['max_user_approved_paper_slots']}, and may be used only after the user's separate approval of that slot count. No override is needed for the default launch.

Offline tests and isolated real-PDF mock run:

```powershell
& C:\\Python314\\python.exe -B -m unittest discover -s figure_run/tests -v
{prefix}dry_run --output-label another_offline_verification
```

Existing dry-run labels are preserved, never overwritten. All test and mock recognition artifacts stay under `{DRY}`. No test uses a provider connection. source_accuracy_verified=false; analysis_ready=false.
'''
    textfile(REPORTS / 'RUN_COMMANDS.md', commands)
    from .launch import self_check
    self_check(RUN, policy_hash)
    check_text = 'PASS: policy, queue, code, run state and deadline verified offline; no prompt, no network.\n'
    textfile(REPORTS / 'SELF_CHECK_OUTPUT.txt', check_text)
    dry = read(REPORTS / 'DRY_RUN_EVIDENCE.json')
    test_output = (REPORTS / 'TEST_OUTPUT.txt').read_text('utf-8-sig')
    dry_output = (REPORTS / 'DRY_RUN_OUTPUT.txt').read_text('utf-8-sig')
    image_rows = '\n'.join(f'- {p["paper_id"]} ({p["production_id"]}): {p["pdf_pages"]} pages; '
                           f'inventory render {p["render_seconds"]:.3f} s; full local mock pipeline {p["wall_seconds"]:.3f} s; '
                           f'{p["image_count"]} images, {p["all_image_bytes"]:,} bytes total; inventory JPEGs {p["inventory_image_bytes"]:,} bytes.'
                           for p in dry['papers'])
    tree = '\n'.join(dry['tree_sample'][:32])
    report = f'''# GPT figure-recognition runner build report

Task: task_189f0ae5011b. Incoming question: msg_b91369f31f1d. Parent Run: run_56cff0c49a6f. Checkpoint: gpt-figures-runner-v1, plan version 1. Built at {iso()}.

The bounded runner is implemented and verified offline. No provider call, paid or unpaid, was made. No real key was requested, read or searched. The original project was read only, no core tables or formal ingestion were changed, and no git commit was made. Recognition outputs are configured for drive D. Every result remains source_accuracy_verified=false and analysis_ready=false. Offline structural/mock checks do not establish scientific source accuracy.

## What was built

`figure_run/` contains an independent package: preparation and deterministic queue; immutable per-paper inventory; strict inventory and extraction schemas; native-PDF text hints and fresh image renders; numeric-figure extraction; one per-panel repair round; conservative SQLite reservations; shared stop/deadline/backoff gates; official Responses transport; hidden-key launcher; stop CLI; reporting; mocked tests and dry-run fixtures. `SOURCE_MANIFEST.json` records all six referenced files, their current source hashes, destinations, destination hashes and adaptation notes.

The cap is USD 107 across measured settlements, unknown-at-maximum attempts and outstanding reservations. Reservations use BEGIN IMMEDIATE with integer nanodollars. Before each generation, the SDK count endpoint receives the exact supported token-bearing argument projection, then input+maximum output must be <=272000, and the maximum reservation is ((input+512)*1.25 + max_output*5)/1e6. The final dispatch boundary checks STOP, deadline, pause and budget again. 429 attempts without quota/billing signals settle at zero; ambiguous failures remain at maximum. Auth, permission, billing, credit and model errors stop the whole run. The fifth 400/422 also stops globally, with a persistent counter across resume.

The launcher uses the official endpoint, gpt-6.1-terra, Standard/default tier, store=False, SDK retries=0 and httpx timeout=300 s. It requires a TTY, never falls back to echoed getpass, and uses one model preflight before creating the live ledger. One paper runs until an inventory validates, after which four refillable paper slots become available, with four figure slots per paper. An OS file lock prevents duplicate launchers. Resume keeps the same ledger and all uncertain/outstanding reservations, skips terminal papers, and preserves frozen inventory and successful panels. Ctrl+C writes the stop signal and waits for in-flight settlement and final reports.

The pipeline checks each PDF hash at paper start, inventories every rendered page, retains original units and source distinctions, always sends 200-dpi full pages alongside any 300-dpi crops, and binds extraction to the frozen inventory SHA256, figure key and panel label. Nonnumeric figures do not create extraction calls. Values remain provisional source transcriptions or labeled graph approximations; there is no conversion, pooling or effect estimation.

## Queue and policy

Verified segments: excluded_survey=134; deferred_prior_wave01=94; deferred_prior_dev30_completed=20; excluded_dev30_unfinished_user_instruction=10; main_queue=1616. The main queue has {read(REPORTS / 'MANIFEST_SUMMARY.json')['total_main_queue_pages']:,} registered pages. It is sorted by production_id, then shuffled by random.Random(20261201). All queued PDF paths existed; PDFs were not batch-hashed up front. Per-paper hash checks remain mandatory.

Policy SHA256: `{policy_hash}`.

Queue SHA256: `{policy['queue_sha256']}`.

Registry SHA256: `{policy['registry_sha256']}`.

Live directory: `{RUN}`. At handoff it contains queue.json and run_policy.json only. No live ledger, STARTED marker or papers directory exists. All test/mock artifacts are separate under `{DRY}`. The policy also binds the Python file set and file hashes; editing code requires an offline re-prepare and a newly reviewed policy hash.

Exact launch command, from `{ROOT}`:

```powershell
{execute}
```

The exact hidden prompt is `OpenAI key (hidden): `. RUN_COMMANDS.md contains the offline check, execute, resume, stop and report commands. No paid run has been started by this worker.

## Offline tests

Command: `C:\\Python314\\python.exe -B -m unittest discover -s figure_run/tests -v`. Socket connections are denied in the test suite. The OpenAI SDK is exercised through httpx.MockTransport with a fake key and an injected clock. The test output below includes deliberately triggered STOP messages from mocked failures; these are expected assertions, not real provider errors.

```text
{test_output.rstrip()}
```

## Real-PDF offline dry run

Output directory: `{dry['run_dir']}`. The first three shuffled main-queue PDFs were used. The SDK responses and numeric values are explicitly synthetic fixtures, not recognized source data. Real provider calls=0 and real spend=USD 0. Six mock generation calls and six mock input-count calls exercised inventory plus extraction. The fake-key artifact scan passed, and the live run directory remained free of ledger/STARTED/papers.

{image_rows}

These timings measure local rendering, hashing, artifacts and mocked responses only. They do not measure actual network or model latency. The third PDF emitted MuPDF structure-tree warnings during native text access; rendering and the complete mock pipeline still passed. The source PDF was not modified.

Artifact layout sample:

```text
{tree}
```

The machine-readable records are DRY_RUN_EVIDENCE.json and the D-drive paper_result.json, packet.json, request/response/receipt files, frozen inventories, PNG/JPEG images and synthetic ledger. Full dry-run console output is DRY_RUN_OUTPUT.txt.

## Planning estimates, not measured provider spend or a quote

The supplied Dev-30 observation was about 27k-33k input and 1k-3k output tokens per extraction call, or approximately USD 0.032-0.048 at uncached Standard prices, with 15-40 s latency. This runner sends a shorter native-text context but all relevant images, so those token totals are a comparison basis, not an empirically verified forecast for this runner.

For a planning scenario of six numeric figures per paper, six extraction calls would cost about USD 0.192-0.288. Assuming an inventory uses 30k-60k input and 2k-6k output tokens adds USD 0.040-0.090, giving approximately USD 0.232-0.378 per paper before repair, retries or uncertain usage. Inventory token counts are an explicit assumption, not measured. A reserve for one extra extraction/repair would raise the scenario by roughly USD 0.032-0.048, while unknown attempts are held at their larger maximum-output reservation. The corpus-wide median of six figures includes nonnumeric figures and is not proof of six numeric extraction calls per paper.

At four concurrent figure calls, six figures take roughly two waves: 30-80 s of extraction latency, plus an assumed 30-60 s inventory and local rendering, giving about 60-145 s per paper absent queuing, rate limits and failures. The mock run confirms only the small local rendering component. USD 107 would cover roughly 283-461 papers in the no-repair six-figure scenario, before the USD 2 admission floor, uncertain attempts and in-flight reservations. Full coverage of 1616 papers is not promised. Actual progress, measured usage and uncertain estimates are separated in REPORT.md.

## Explicit interpretations and limitations

Four rate-limit attempts means at most three retry waits: 5, 15 and 45 seconds plus jitter. The contract's 90-second fourth backoff is retained in the policy but is unreachable under the stricter four-total-attempt ceiling. A transport retry can occur within the single per-panel repair round, with a separate reservation each time; there is no second content-repair round.

The count endpoint does not accept generation-only fields such as max_output_tokens, service_tier or store. Its request uses the identical model/instructions/input/reasoning/text fields from the generation request; the output ceiling is then included explicitly in the context and cost gates.

The undefined offline phrase “large images/drawings” is implemented conservatively as a visual covering at least 5% of page area, or at least eight drawing objects whose union covers that fraction. This is a no-figures dispute hint only, never a coverage proof or a source value. Bounding boxes with missing/invalid coordinates fall back to a full page. STOP and hard-stop markers are never auto-cleared by resume.

The optional OCR candidate hint was omitted. No OCR text or crops are sent. No paid connectivity, model access, real hidden-prompt interaction, recognition quality or provider latency was tested, because this task forbids provider calls and real key access. Those remain for the coordinator-authorized launcher and subsequent source review. There is no unfinished required code step or known offline test failure. Existing full-pipeline dry-run evidence was preserved when final verification used a new output label.

Offline self-check: {check_text.strip()}

source_accuracy_verified=false; analysis_ready=false.
'''
    textfile(REPORTS / 'BUILD_REPORT.md', report)
    print('PASS: source manifest, policy, command guide and build report written.')

if __name__ == '__main__':
    main()
