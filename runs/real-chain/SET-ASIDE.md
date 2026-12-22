# Chains set aside: the machine was busy

Written 22 Dec 2026, 01:39 IST, while the run was going (10 of 30 chains finished, 2 in progress).

**What happened.** Until 01:30:22 IST the laptop that runs both beds was also running the Jira app's test suite,
type-check and lint, several times (four whole-suite runs of about five minutes each, ending 00:50:49, 00:54:23,
01:26:09 and 01:30:22, and shorter ones between). The beds' latency readings are a few tenths of a millisecond when
healthy, so load on the host can show in them. In two chains that overlapped the heaviest stretch (01:19 to 01:30),
the fix check found latency still abnormal in services the rolled-back fault does not touch (chain-n06: payments and
ledger after auth's rollback; chain-h02: orders, payments and ledger after ledger's).

**The rule, by time and not by outcome.** Every chain that started before 01:30:22 IST is set aside, whatever its
outcome (of the 10 finished when this was written, 8 ended with the outage or its symptoms stopped). After the run
ends, their rows move from `outages.jsonl` to `outages-busy-machine.jsonl`, unchanged, and the same command runs those
chains again, same seed and plan, with nothing else of ours running on the machine. The 30 chains counted are the 30
in `outages.jsonl` after that; the set-aside rows are kept and reported beside them.

**Said plainly.** This rule was written after the outcomes of 10 of the chains it covers had been seen. Nothing is
run on the machine by us from 01:30:22 until the run and the re-run end, apart from reading these files. The app's
checkout that decides each next rollback is at commit e372276 from 01:31 on; the functions the decision uses
(`verifyStoreFix`, `expectedFromStore` in `src/run.js`) are unchanged since b0b2452, which the earlier chains used.

## What was done, 22 Dec 2026, 04:04 IST

The first run ended at 03:59 IST: 30 chains, none failed. The 11 chains that started before 01:30:22 IST (chain-n00,
n01, h00, n02, n03, h01, n04, n05, h02, n06, n07) were set aside as the rule says, with one change of place: their rows
went, byte for byte, to `busy-machine/outages.jsonl` and their documents to `busy-machine/docs/`, not to
`outages-busy-machine.jsonl`, so that each row's `doc` path and `doc_sha256` still hold and the re-run cannot overwrite
a document. The whole first file had sha256 `5f9ed1243913aec85aeaed28a646391a7e53709a8cff4f3263d557fb4d64ffb2`. The
first run's log is `run-first.log`; the re-run's is `run-rerun.log`.

Between the two runs, with no chain running (04:00 to 04:03 IST), the Jira app was deployed to production from the
same checkout (commit e372276; the deploy changes no file in it). The re-run of the 11 started at 04:04 IST with the
same command.

**Seen when the first run ended, before the re-run.** One chain that ran wholly after 01:30:22, on the quiet machine,
ended the way chain-n06 did: chain-n08 (auth, latency), where the check did not find the outage stopped after the
culprit's rollback and found it stopped after a third rollback, of a service that was not the cause. So the machine's
load does not by itself explain that ending. The 11 are run again all the same, because the rule was fixed by time.

## The laptop slept during the re-run (written 22 Dec 2026, 10:42 IST)

The re-run should have taken about 90 minutes. The laptop's lid was closed at 04:25:34 IST (`pmset -g log`:
"Clamshell Sleep") and the machine slept, waking for seconds or a couple of minutes every quarter of an hour, until it
was opened at 10:05:52 IST. Six chains ran across that sleep, with the services, the load and the lab script frozen
together for most of it: chain-h00 (04:17:57 to 07:16:11), n02 (04:19:57 to 07:27:54), n03 (07:16:11 to 09:18:12),
h01 (07:27:54 to 09:20:12), n04 (09:18:12 to 10:15:54) and n05 (09:20:12 to 10:17:54). A chain takes 871 seconds; these
took 3,461 to 11,276. A request in flight when the machine freezes is timed across the freeze, so their readings are
not readings of a running system.

**The rule, by what happened and not by outcome.** Every chain whose time from start to finish overlaps the sleep
(04:25:34 to 10:05:52 IST) is set aside: those six. All six ended with the outage or its symptoms stopped after the
culprit's rollback, the good ending; they are set aside all the same. Their rows and documents move, unchanged, to
`slept-machine/`, and the same command runs them again with the machine kept awake. The chains of the re-run that
ran with the machine awake throughout stay: chain-n00 and n01 (04:03 to 04:20), and h02, n06 and n07 (from 10:15).
From 10:05:52 the laptop's owner was also using it; that is not something of ours and is not controlled.

## What was done, 22 Dec 2026, 10:47 IST

The re-run ended at 10:45 IST, none failed. The six chains that ran across the sleep went, byte for byte, with their
documents, to `slept-machine/` (and a copy of that run's log). Between the runs, with no chain running (10:45 to 10:47
IST), one line was added to a draft in a browser and one page of the Jira site was opened; nothing else. The six
started again at 10:47 IST with the same command, this time under `caffeinate -dimsu`, its log in `run-rerun2.log`.
After it ends `pmset -g log` is read for any sleep since 10:46.

So the 30 chains in `outages.jsonl` will be: 19 of the first run (after 01:30:22, 22 Dec), 5 of the re-run that ran
with the machine awake (n00, n01, h02, n06, n07), and these 6. Set aside and kept: 11 in `busy-machine/`, 6 in
`slept-machine/`.

## How it ended, 22 Dec 2026, 11:35 IST

The six ran from 10:47 to 11:34 IST, none failed, each in 871 seconds but chain-n02 (991, three rollbacks), and
`pmset -g log` shows no sleep in that time. `outages.jsonl` now holds the 30 chains that are counted.

- The 30: after the wrong rollback the check said still going in 30 and named the culprit in 30. After the culprit's
  rollback it said stopped in 22, symptoms stopped in 6 (all hard), neither in 2 (chain-n08 and chain-n02, each
  followed by a third rollback, of a service that was not the cause, after which it said stopped).
- `busy-machine/`, 11: named the culprit in 11; stopped 7, symptoms stopped 2, neither 2 (chain-h02, chain-n06).
- `slept-machine/`, 6: named the culprit in 6; stopped 4, symptoms stopped 2, neither 0.

Three outages ended in neither in one run and in stopped or symptoms stopped in another (n02, n06, h02), so that
ending is not only the busy machine's doing: it also happens on a quiet one (n08, n02's third run).
