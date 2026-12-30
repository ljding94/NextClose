# NextClose daily incident · December 28–29, 2026

**Both forecasts and the December 28 settlement required manual dispatch.** No scheduled forecast reached GitHub's run list during either morning window. Both eight-model forecasts reached `main` before the opening bell with the 09:10 input cutoff intact. December 28 settled 94 minutes after the 16:15 target. December 29 was correctly pending at the morning audit.

## Timeline

All times are Eastern (EST, UTC−5). The [GitHub Actions API query](https://api.github.com/repos/ljding94/NextClose/actions/runs?created=2026-12-28T05:00:00Z..2026-12-29T14:24:00Z&per_page=100) covers December 28 00:00 through December 29 09:24. It returned five runs, all successful on attempt one. Times below distinguish run creation from the job log's push confirmation. A push confirms Git publication only.

| Date and time | Trigger and evidence | Outcome |
| --- | --- | --- |
| Dec 28 08:47 | [Original New York schedule](https://github.com/ljding94/NextClose/blob/82eff15d1a5e48f1ce8fd0fa0bdc7de4d746889b/.github/workflows/daily.yml#L1-L11) | No scheduled forecast appeared. |
| Dec 28 09:01:32 | [Dispatch 52310527456 · forecast](https://github.com/ljding94/NextClose/actions/runs/52310527456/job/161779703142) | Python started at 09:02:05, waited for cutoff and verified eight forecasts at 09:10:28. Pushed [60c390c](https://github.com/ljding94/NextClose/commit/60c390cd36eb06a4f7100905b28a90cab68de978) at 09:10:30. |
| Dec 28 16:15 and 17:45 | Original settlement and retry times | No scheduled run appeared by either time. The record remained pending. |
| Dec 28 17:48:36 | [Dispatch 52402379861 · settle](https://github.com/ljding94/NextClose/actions/runs/52402379861/job/162093835025) | Settled at 17:49:06. Pushed [91a836b](https://github.com/ljding94/NextClose/commit/91a836b162a3fbc4772206dd6049c67a185d719b) at 17:49:08. |
| Dec 28 17:49:48 | [Workflow change 5875dc3](https://github.com/ljding94/NextClose/commit/5875dc370c4bb266a9a469b884f9853117fa9c97) | Replaced local-time cron with multiple UTC triggers and an Eastern time check. The settlement had already been published. |
| Dec 28 17:49:51 | [Dispatch 52402565964 · settle](https://github.com/ljding94/NextClose/actions/runs/52402565964/job/162094473863) | Found no pending records at 17:50:34. No commit. |
| Dec 28 23:39:35 | [Schedule 52450368407 · settle](https://github.com/ljding94/NextClose/actions/runs/52450368407/job/162254749847) | This is Dec 29 04:39:35 UTC. The only scheduled run found no pending records at 23:40:01. No commit. |
| Dec 29 07:47, 08:05, 08:47 and 09:05 | [UTC triggers and runner gate](https://github.com/ljding94/NextClose/blob/5875dc370c4bb266a9a469b884f9853117fa9c97/.github/workflows/daily.yml#L3-L45) | Only the latter two would pass the 08:40–09:19 gate if on time. No scheduled morning run appeared through 09:24. |
| Dec 29 09:11:50 | [Dispatch 52538419055 · forecast](https://github.com/ljding94/NextClose/actions/runs/52538419055/job/162549603843) | Python started at 09:12:12 and verified eight forecasts at 09:13:42. Pushed [3159046](https://github.com/ljding94/NextClose/commit/315904686083f9db1a404f2009408980089704d8) at 09:13:44, 16 minutes 16 seconds before the open. |

## Cause and limits of the evidence

The dependency that failed was timely delivery of scheduled runs. No scheduled forecast job appears even as queued, skipped or failed. The sole scheduled job started seven seconds after creation, hours after settlement, and correctly did nothing under the [pending-record check](https://github.com/ljding94/NextClose/blob/315904686083f9db1a404f2009408980089704d8/arena/daily.py#L49-L60). Even the latest configured evening trigger was 18:17 EST. The logs do not identify which cron entry produced that run.

[GitHub documents](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule) timezone support and possible delays or drops under load. The available evidence cannot distinguish delayed delivery from dropped events or establish a platform root cause. Switching to UTC retries still depended on the same scheduler. There is no recorded morning runner rejection, API failure or failed push explaining the missing automation.

## Frozen data and settlement

The [forecast guards](https://github.com/ljding94/NextClose/blob/315904686083f9db1a404f2009408980089704d8/arena/daily.py#L63-L89) allow a late start before 09:20 and require completion before 09:30. Both packets specify 09:10 ET (14:10 UTC). The [record timestamp](https://github.com/ljding94/NextClose/blob/315904686083f9db1a404f2009408980089704d8/arena/pipeline.py#L691-L695) is taken before model calls. It was 09:10:03 on Dec 28 and 09:12:17 on Dec 29. The cutoff limits input timestamps and does not certify that the files already existed at 09:10.

| Session | Adjusted prior close | SPY premarket | Latest of eight headlines | Recomputed packet SHA-256 |
| --- | --- | --- | --- | --- |
| [Dec 28 packet](https://github.com/ljding94/NextClose/blob/60c390cd36eb06a4f7100905b28a90cab68de978/data/packets/2026-12-28.json) | Dec 24 · 740.23 | 736.72 (−0.4742%) | 09:07:55 | `25ffd83aad879b6959818689a5f7ddba81c60e205bafeb4e711b5f4ca7e99499` |
| [Dec 29 packet](https://github.com/ljding94/NextClose/blob/315904686083f9db1a404f2009408980089704d8/data/packets/2026-12-29.json) | Dec 28 · 738.58 | 738.52 (−0.0081%) | 09:03:05 | `9e32b16898a4c009327094e2f5e14bf07b9485cc7687357fe8eb9cf272e8ef62` |

- Both SPY bars started at 09:05. All SPY, QQQ, IWM and TLT [five-minute bars](https://github.com/ljding94/NextClose/blob/315904686083f9db1a404f2009408980089704d8/arena/data_packet.py#L431-L466) ended by cutoff. All headlines passed the timestamp check. Daily observations were dated no later than the prior session.
- Recomputed SHA-256 over each [canonical JSON payload](https://github.com/ljding94/NextClose/blob/315904686083f9db1a404f2009408980089704d8/arena/data_packet.py#L66-L81). Both matched the packet, job log, prediction record and [scoreboard](https://github.com/ljding94/NextClose/blob/315904686083f9db1a404f2009408980089704d8/site/data/scoreboard.json). All 16 calls matched the [pinned models](https://github.com/ljding94/NextClose/blob/315904686083f9db1a404f2009408980089704d8/config/models.json) and scoreboard values, ranges and reasons.
- Comparing the [Dec 28 morning record](https://github.com/ljding94/NextClose/blob/60c390cd36eb06a4f7100905b28a90cab68de978/predictions/2026-12-28.json) with the [settled record](https://github.com/ljding94/NextClose/blob/91a836b162a3fbc4772206dd6049c67a185d719b/predictions/2026-12-28.json), only `settlement` changed. The packet remained byte-identical. Offline [rescoring](https://github.com/ljding94/NextClose/blob/315904686083f9db1a404f2009408980089704d8/arena/scoring.py#L167-L211) using the recorded 738.58 close reproduced the full settlement, including −0.2229%, eight model scores and three baselines. Claude and GPT beat the premarket baseline. The next packet independently records 738.58 as its prior close.
- The [Dec 29 record](https://github.com/ljding94/NextClose/blob/315904686083f9db1a404f2009408980089704d8/predictions/2026-12-29.json) was pending ahead of the 16:15 target. Both packets, both prediction files and the scoreboard had identical Git blob IDs at publication of the second forecast and the [audited remote main revision](https://github.com/ljding94/NextClose/tree/6a1d520302f8fee17fe717b286bcf800e92fa18f). No duplicate daily records appeared.

## Corrective actions and remaining risk

[Change 25b3e18](https://github.com/ljding94/NextClose/commit/25b3e18) expands weekday UTC triggers and classifies each arrival by actual Eastern time. The scheduled runner can prepare at 08:40–09:19, waits until 09:10, and must start model work before 09:20. A second deadline check before push blocks a late morning publication. Settlement runs from 16:15. Holiday and outside-window exits explicitly identify skips in the Actions job summary. A green skipped run is still possible and does not establish publication.

After a change or a no-op, eligible daily jobs now fetch the public scoreboard and compare it with the verified packet, model roster, original forecasts, status and settled scores. A missing forecast fails the settlement check. A website mismatch after retries fails verification. Check the existing commit and deployment before retrying. Never rerun a saved forecast or backfill a missed one.

[Check run 52540931857](https://github.com/ljding94/NextClose/actions/runs/52540931857) passed 44 offline Python tests and verified the December 29 live row from GitHub's runner without inference. Local checks also verified the December 28 settled row, and mobile browser checks confirmed both dates on the public website. No production forecast or packet changed in this repair.

The new schedule still depends on GitHub delivering a trigger within the allowed window. The independent Orca monitor remains enabled. Only an unassisted trading-day forecast and settlement can verify scheduling end to end. No extra paid service was added.

## December 29 settlement follow-up

At 16:17 ET, main and production both showed eight pending forecasts. No daily run was active or queued. The Actions API listed zero scheduled runs between 09:25 and 16:18 ET after the schedule change. At 16:36 the last scheduled run was still the previous evening's. No runner or time gate received the expected job in time. GitHub's records cannot distinguish a dropped event from a delayed one.

One [settlement-only dispatch](https://github.com/ljding94/NextClose/actions/runs/52615787372) at 16:17:39 produced [4e90aed](https://github.com/ljding94/NextClose/commit/4e90aed) at 16:18:12. Cloudflare finished at 16:19:18 and the public check passed at 16:19:51. Offline scoring reproduced all eight model scores and three baselines at $736.27. Only settlement changed in the prediction record. The packet remained byte-identical. No inference was repeated.

### Independent settlement start

On the designated Eastern-time Mac, run `python3 ops/install_settle_trigger.py` once and after script changes. This installs a standalone copy and a user LaunchAgent. At 16:16 local time on weekdays it gives the GitHub schedule a minute's head start, then checks main for today's pending eight-model live record, active daily runs and a changed branch head. It can request only settlement. The Eastern gate closes at 16:30 even on late wake. GitHub concurrency and the existing settled-record check guard against a schedule arriving during dispatch. No local forecast task or additional monitor was added.

This requires a logged-in Mac awake during the window, network, Python and authenticated Homebrew gh access. Check `~/Library/Logs/NextClose-settle.log`. To disable, run `launchctl bootout gui/$(id -u)/com.ljding.nextclose.settle` and remove `~/Library/LaunchAgents/com.ljding.nextclose.settle.plist`. A dry run cannot prove future unattended delivery. Morning forecasts still depend on timely scheduling and the existing independent monitor.

The first [scheduled run after recovery](https://github.com/ljding94/NextClose/actions/runs/52618989803) appeared at 16:36:25 ET. At 16:36:58 it found no pending records and verified the public settlement without another write. This confirms safe handling of a later trigger. It does not identify which cron tick arrived. Read-only trigger tests against the original pending revision and settled main returned dispatch and skip respectively.

## December 30 morning failover

At 09:06:22 ET the active daily workflow had no queued or running job. Neither main nor the public scoreboard had a December 30 forecast. GitHub listed zero scheduled runs from 07:00 to 09:06:30 ET, including the nominal 08:47 and 09:05 starts. The last [scheduled run](https://github.com/ljding94/NextClose/actions/runs/52664967572) was at 21:42:16 ET on December 29. The four scheduled runs visible from December 28 UTC through this check all had identical creation and run-start timestamps. The evidence points to missing or delayed event delivery before run creation. GitHub exposes no reason for an absent run.

A single [forecast dispatch](https://github.com/ljding94/NextClose/actions/runs/52766261756) at 09:06:30 ET started its job at 09:06:39 and reached the daily operation at 09:06:57, in time to wait for the normal 09:10 cutoff.

### Morning operations

Run `python3 ops/install_settle_trigger.py --forecast` on the designated Eastern-time Mac after changes to the trigger or calendar. The installer bundles the checked-in calendar and trigger independently of the checkout. It leaves settlement and Orca monitoring unchanged. The Mac must be awake, logged in and connected with authenticated Homebrew gh. Look in `~/Library/Logs/NextClose-forecast.log` for results. Disable with `launchctl bootout gui/$(id -u)/com.ljding.nextclose.forecast` and remove `~/Library/LaunchAgents/com.ljding.nextclose.forecast.plist`.

The one-shot LaunchAgent starts at 09:02 local time. It permits only a trading day from 09:02 up to 09:05 ET, including after wake. It skips a saved packet or prediction, any active daily job, a completed attempt since 08:40, or a changing main branch. Missing GitHub access or a truncated tree blocks dispatch. It sends only a date-bound forecast request. GitHub serializes daily jobs, checks the Eastern date and saved forecasts, and enforces the original cutoff and deadlines. A simultaneous GitHub schedule can still queue a second job. A saved forecast makes that job a no-op.

After 09:05 the existing Orca monitor handles exceptions. Check active runs, logs, packet and forecast before intervention. A failed attempt may already have incurred charges. Never backfill or rerun a saved forecast. During installation a temporary read-only launchd probe using the packaged code confirmed authenticated GitHub access and skipped the active job. Unattended dispatch still needs confirmation on an eligible morning.

### Verified outcome

[Forecast commit 762f7ca](https://github.com/ljding94/NextClose/commit/762f7ca) landed at 09:10:48 ET with eight live forecasts, a 09:10 cutoff and the five-minute SPY bar starting at 09:05. Only the new packet, new record and scoreboard changed. The workflow verified the public row against all eight frozen forecasts at 09:11:50 ET. Cloudflare recorded build success at 09:11:52. Mobile Chrome opened on December 30 with nine rows including the baseline and a matching copied morning summary. No trading day was missed.
