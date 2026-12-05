# Results

Every number here was produced by a command in this repository on the hardware of record (Ryzen 5
5600, 32 GB, RTX 4070, Windows 11, Python 3.13), between 2026-11-28 and 2026-12-06. Raw output is in
`docs/benchmarks/results/`, and every configuration tried is in `docs/research/TRIALS.md`.

Rounds 1–15 established the baseline for the next trials:

- **Round 15** (`tune15`, `heldout15a`, `heldout15b`) tests the same-hour alert gate and how the
  ranker treats waiting tasks (trials 27–28).
- **Round 14** (`tune14`, `heldout14a`, `heldout14b`) tests input-symptom ranking and three
  recovery planner changes (trials 25–26).
- **Round 13** (`tune13`, `heldout13a`, `heldout13b`) tests a planner change for
  late arrivals whose shortfall outlasts the incident (trial 24).
- **Round 12** (`tune12`, `heldout12a`, `heldout12b`) tested a wider symptom
  inhibition for the orphan rules, to cut false alerts (trial 23).
- **Round 11** (`tune11`, `heldout11a`, `heldout11b`) tested a scale floor for
  batch quantiles that move in steps, to cut false alerts (trial 22).
- **Round 10** (`tune10`, `heldout10a`, `heldout10b`) tested a planner change that
  repairs one task and escalates the alerts outside its lineage (trial 21).
- **Round 9** (`tune9`, `heldout9a`, `heldout9b`) tested a ranker change for
  incidents where shared compute ranks first (trial 20).
- **Round 8** (`tune8`, `heldout8a`, `heldout8b`) tested a rerun rule for crashed
  tasks' catch-up batches, a re-check of source shortfalls, and a calendar of planned traffic
  events (trial 19). Its held-out set is twice the usual size.
- **Round 7** (`tune7`, `heldout7`) tested a fold ratio for weak fragments, a ranker
  fix for tasks that only finished late, and planner rules for late data and crashed ingest tasks
  (trial 18).
- **Round 6** (`tune6`, `heldout6`) tested a ranker fix for shared compute, a planner
  rule for re-sent records, and grouping that folds weak fragments, splits bridges and drops lone
  weak alerts (trial 17).
- **Round 5** (`tune5`, `heldout5`) tested seasonal volume detectors and directed incident grouping
  (trial 16).
- **Round 4** (`tune4`, `heldout4`) tested batch weighting, symptom inhibition and two rule-planner
  fixes (trial 15).
- **Round 3** (`tune3`, `heldout3`) tested the fixes for defects 3, 4 and 7.
- **Round 2** (`tune2`, `heldout2`) came after the fixes for known defects 1–4.
- **Round 1** (`tune`, `heldout`) is the first.

Each round's selected configuration was frozen and committed before held-out scoring.

# Round 18

Three changes were tried on development data (trials 31-33), selected with rules committed before
`tune18` was scored, frozen at `8075fa2`, and scored once on `heldout18a` + `heldout18b` (seeds
9393 and 9595, generated from `a1f7dfd` before any round-18 code existed) against round 17.

- **Trial 31, adopted:** when the top suspect is a task that failed or retried, places 2 and 3 are
  re-ranked on the alerts that task does not explain. Development top-3 1,182 → 1,199 of 1,229
  (overlapping 513 → 530 of 558), no other metric changed; no effect on `tune18`.
- **Trial 32, adopted on the pooled rule:** the planner requires a catch-up burst before treating a
  shortfall as recovered, and escalates a repaired task's unexplained input alerts. Development
  correct decisions 1,141 → 1,147, unwarranted 8 → 7; no effect on `tune18`.
- **Trial 33, rejected:** ignoring freshness lags under 30 minutes cut false incidents 398 → 277 but
  lost 6 detected faults and 10 correct decisions; the flag stays off.

| | Round 17 | Round 18 |
|---|---:|---:|
| Detection recall | 75/79 (0.949) | same |
| Alert precision / false incidents per day | 0.905 / 0.22 | same |
| Top-1 root cause | 65/75 (0.867) | 65/75 |
| Top-3 root cause | 70/75 (0.933) | **73/75 (0.973)** |
| Top-3, single / overlapping faults | 31/31 / 39/44 | 31/31 / **42/44** |
| Rule planner correct / unwarranted (composite) | 72/79 / 0 | 72/79 / 0 |
| Strict correct / unwarranted | 69/79 / 3 | 69/79 / 3 |
| Target-attributed correct / unwarranted targets | 71/79 / 0 | 71/79 / 0 |
| Always escalate | 58/79 (0.734) | 58/79 |

Round 18 raises top-3 root cause from 0.933 to 0.973 on fresh faults, all of it on overlapping
faults (39 → 42 of 44). Nothing else moved: the planner flags changed no decision, and detection is
identical by construction. Raw output: `results/heldout18*.json`, `results/recovery-heldout18*.json`.

# Round 17

Three runtime candidates were compared separately and together against round 15. The ranking
candidate reserves third place for an independently supported cause. The alert candidate suppresses
a wait-only incident when an earlier-finishing task explains the delay in every affected hour.
The recovery candidate requires a measurable catch-up burst before treating a source shortfall as
recovered. Candidate behavior was frozen at `e8ace95` before the fresh pair was scored.

| Metric | Round 15 on six development campaigns | All candidates on six development campaigns | Round 15 on fresh pair | Adopted alert fix on fresh pair |
|---|---:|---:|---:|---:|
| Detected faults | 220/226 | 220/226 | 26/30 | 26/30 |
| Top-three root-cause hits | 209/220 | 216/220 | 24/26 | 24/26 |
| Top-three hits on overlapping detected faults | 109/120 | 116/120 | 17/19 | 17/19 |
| False incidents | 82 | 62 | 5 | 4 |
| Alert precision | 0.938 | 0.946 | 0.904 | 0.909 |
| Composite recovery decisions correct | 194/226 | 197/226 | 22/30 | 22/30 |
| Strict recovery decisions correct | 189/226 | 192/226 | 22/30 | 22/30 |
| Target-attributed recovery decisions correct | 193/226 | 196/226 | 22/30 | 22/30 |
| Unwarranted mutating plan targets | 0 | 0 | 0 | 0 |

On development, each change improved its target independently. The gains matched the joint run.
On the fresh pair, the ranking and recovery candidates tied the round-15 baseline on their
targets. The joint result matched the alert fix alone. The alert fix is enabled in primary
grouping. Its fresh-pair gain is a single false incident, so this is weak evidence on its own. Ranking and recovery remain experimental. The fresh campaigns use short calibration and
low traffic. Four of their 30 faults were missed by both systems.

The new recovery scorer checks whether proposed operations target the faults represented in an
incident. It preserves the historical composite and strict scores. On the round-15 pair, one
rollback that the historical score flagged for a slowdown targeted the concurrent payments
transformation failure. The new scorer records the slowdown as unresolved and the rollback target
as warranted. It assesses the operation and target. Snapshot choice and restoration of data require
separate checks.

See the [protocol](../research/TRIALS.md#round-17-protocol) and raw comparisons for
[campaign A](results/round17a.json) and [campaign B](results/round17b.json).

# Rounds 14 and 15

Each pair compares its frozen settings against the preceding round on the same faults. Round 14
was frozen at `be0626f`, and round 15 at `324804e`. See the [tuning protocol and decisions](../research/TRIALS.md#trials-25-and-26-round-14-protocol-2026-12-03).

| Metric | Round 13 on pair 14 | Round 14 on pair 14 | Round 14 on pair 15 | Round 15 on pair 15 |
|---|---:|---:|---:|---:|
| Detection recall | 75/79 (0.949) | 75/79 (0.949) | 77/77 (1.000) | 77/77 (1.000) |
| Alert precision | 0.911 | 0.911 | 0.935 | 0.938 |
| False incidents | 39 | 39 | 30 | 26 |
| Top-1 root cause | 55/75 | 61/75 | 63/77 | 64/77 |
| Top-3 root cause | 70/75 (0.933) | 72/75 (0.960) | 71/77 (0.922) | 71/77 (0.922) |
| Top-3 root cause, overlapping faults | 39/44 | 41/44 | 36/42 | 36/42 |
| Composite recovery decisions correct / unwarranted | 63/79 / 1 | 63/79 / 1 | 71/77 / 1 | 71/77 / 1 |
| Strict recovery decisions correct / unwarranted | 62/79 / 2 | 62/79 / 2 | 67/77 / 5 | 67/77 / 5 |
| Always escalate decisions correct | 55/79 | 55/79 | 53/77 | 53/77 |

Both rounds met their pooled targets. Round 14 corrected a volume-drop recovery decision and lost a
late-arrival decision. Round 15 cut false incidents from 0.22 to 0.19 per day. Its top-3 and planner
scores tied round 14 on the same pair. On one campaign, `heldout15a`, precision fell from 0.949 to
0.948. Overlapping fault ranking remains weaker than single-fault ranking (36/42 versus 35/35 on
pair 15). Recovery scores describe offline decisions, and strict scoring assesses the most
invasive operation in a plan.

Raw comparisons: [14a](results/heldout14-heldout14a.json), [14b](results/heldout14-heldout14b.json),
[15a](results/heldout15-heldout15a.json), [15b](results/heldout15-heldout15b.json). The scorer takes
finished development-profile campaign directories under `var/` and ground truth under `var/truth/`.
Replay a comparison with this command on its corresponding frozen commit:

```bash
python scripts/score_rounds_14_15.py heldout15 heldout15a heldout15b --out var/round15-results
```

# Round 13 (`tune13`, `heldout13a`, `heldout13b`)

**Held-out results on 77 faults against the round-12 system:**

- **Every target is met, but round 13 changed nothing on held-out faults:** the rule planner is
  0.909 (70 of 77) for both systems, against 0.70 for always escalating, with 0 unwarranted
  changes. Over the 27 seen campaigns and `tune13` (961 faults) the change gained 4 decisions
  (864 → 868) and lost 1.
- **Detection is unchanged by construction:** recall 0.97, alert precision 0.877 (13a 0.933, 13b
  0.838), 0.37 false incidents per day, top-3 root cause 0.933 (single faults 1.00, overlapping
  0.88 over 42 faults).
- **Round 12** (orphan-rule inhibition) lifted precision only from 0.892 to 0.894 on its pair.
- **The stress run predates rounds 10 to 13:** over 229 faults in 12 operating conditions (`s2`,
  round-9 system), top-3 is 0.94 but undeclared sales peaks drop alert precision to 0.38, and
  crashed tasks are planned correctly 10 times in 19 (below).
- **LLM diagnosis and planning** (local Gemma 4 12B, round 4): neither beats the non-LLM methods.
- **Phase 12 research methods:** none gives a significant improvement (round 2).
- **Standard profile:** the platform runs on Kafka, PostgreSQL, S3 and Debezium, and reproduces the
  development profile's results exactly.

Round 13 tests one planner change (trial 24), frozen (`53ead90`) before the held-out campaigns were
scored. The campaigns were generated from main `65484f0`, before any round-13 code existed.

- **Extended shortfall (E):** when a source sends too few records for longer than its incident
  lasts, the late-arrival re-check keeps counting the deficit while the hourly counts stay below
  usual, then counts how much of it came back. Before, a one-hour incident over a five-hour
  shortfall saw under an hour's deficit, gave no verdict, and the planner escalated.
- Selection over the 27 seen campaigns and `tune13` (961 faults): correct decisions 864 → 868,
  unwarranted 6 → 6; strict 850 → 854, unwarranted 20 → 20. Five late arrivals move from escalate
  to monitor (right) and one volume drop does the same (wrong). The pre-committed rule adopted E.

Detection and root cause are round 12's. The held-out set is two campaigns (77 faults, 42 in
overlapping groups).

## Targets (heldout13a + heldout13b)

| Metric | Target | Round-13 system | Round-12 system | Met? |
|---|---|---|---|---|
| Recovery decisions valid (rule planner, composite) | at least round 12, above always-escalate (0.70) | 0.909 (70 of 77) | 0.909 | Yes (tie) |
| Unwarranted changes (composite) | at most round 12 | 0 | 0 | Yes |
| Recovery decisions valid / unwarranted (strict) | reported | 68 / 2 | 68 / 2 | |
| Detection recall | ≥ 0.90 | 0.974 (75 of 77) | same | Yes |
| Alert precision | ≥ 0.85 | 0.877 (13a 0.933, 13b 0.838) | same | Yes |
| False incidents per day | reported | 0.37 | same | |
| Top-3 root cause | ≥ 0.90 | 0.933 (70 of 75) | same | Yes |
| Top-3, single / overlapping faults | reported | 1.00 (33) / 0.88 (42) | same | |
| Top-1 root cause | — | 0.68 | same | |

## Negative results (round 13)

1. **No held-out decision changed.** E is live (the measured return on three late arrivals that
   were already right moved), but none of the 77 decisions differs from round 12's.
2. **Late arrivals are 4 of 6 right:** `heldout13a-027` is not detected, and `heldout13b-016`
   shares an incident with a bad transformation, so the shortfall check never applies.
3. **Bad transformations are 4 of 7 right**; all three misses rank the wrong task or source first.
4. **`heldout13b` alert precision is 0.838**, under 0.85 on its own; the pair is 0.877. False
   incidents per day are 0.37, against 0.27 on round 12's pair with the same detector on different faults.

# Round 12 (`tune12`, `heldout12a`, `heldout12b`)

Round 12 tests one detector change (trial 23), frozen (`29cd078`) before the held-out campaigns
were scored. The campaigns were generated from main `d0d8d34`, before any round-12 code existed.

- **Parent-upstream inhibition (I):** an orphan-rule alert (`rule.payments_have_orders`,
  `rule.shipments_have_orders`) is dropped when the orders raw table or the orders ingest or build
  task alerted within the rule's look-back, as it already was when `silver.orders` alerted. Over the
  21 seen campaigns these rules were false 146 times in 169.
- Selection over the 22 seen campaigns and `tune12` (790 faults): precision 0.896 → 0.902, false
  incidents 411 → 392, detected, top-1 and top-3 unchanged, so the pre-committed rule adopted I.

Root cause and the planner are round 10's. The held-out set is two campaigns (65 faults, 18 in
overlapping groups).

## Targets (heldout12a + heldout12b)

| Metric | Target | Round-12 system | Round-11 system | Met? |
|---|---|---|---|---|
| Alert precision | ≥ 0.85 and above round 11 | 0.894 (12a 0.918, 12b 0.872) | 0.892 | Yes, by 0.002 |
| Detection recall | ≥ 0.90, at most one fault below round 11 | 0.969 (63 of 65; 12b 0.94) | 0.969 | Yes |
| Top-3 root cause | ≥ 0.90, at most one fault below round 11 | 0.905 (57 of 63) | 0.905 | Yes |
| Top-3, single / overlapping faults | reported | 0.96 (45) / 0.78 (18) | 0.96 / 0.78 | |
| False incidents per day | not above round 11 | 0.27 | 0.28 | Yes |
| Top-1 root cause | — | 0.78 | 0.78 | |
| Recovery decisions valid (rule planner, composite) | above always-escalate (0.69) | 0.877 (57 of 65) | 0.862 (56) | Yes |
| Unwarranted changes (composite) | at most round 11 + 1 | 1 | 1 | Yes |
| Recovery decisions valid / unwarranted (strict) | reported | 57 / 1 | 56 / 1 | |

## Negative results (round 12)

1. **The change barely shows on held-out faults.** It removed 5 alerts (all on `heldout12a`), and
   2 of the 5 were true. Precision rose by 0.002; `heldout12b` is unchanged.
2. **The planner gain is not the change's own:** `heldout12a-002-duplicate_events` moved from
   escalate to none because the alerts changed, the reverse of round 11's loss on the same kind.
3. **Top-3 on overlapping faults is 0.78** for both systems, and top-3 overall is 0.905, just over
   the line.
4. **Late arrivals stay weak:** 2 of 4 correct.

# Round 11 (`tune11`, `heldout11a`, `heldout11b`)

Round 11 tests one detector change (trial 22), frozen (`15a6095`) before the held-out campaigns
were scored. The campaigns were generated from main `4f05d05`, before any round-11 code existed.

- **Step floor (D):** batch quantiles (`profile.p50.*`, `profile.p95.*`) whose calibration hours
  mostly repeat the previous value move in steps. Their scale floor is raised to the median
  non-zero hour-to-hour change, so one ordinary step no longer scores as an outlier. These two
  series families held 505 of about 2,100 false alerts in the 21 seen campaigns.
- Selection over the 21 seen campaigns and `tune11` (755 faults): precision 0.876 → 0.895, false
  incidents 528 → 396, detected 733 → 734, top-3 691 → 693, so the pre-committed rule adopted D.
  `tune11` alone: precision 0.871 → 0.909, false incidents 33 → 19, nothing lost.

Root cause and the planner are round 10's. The held-out set is two campaigns (73 faults, 34 in
overlapping groups).

## Targets (heldout11a + heldout11b)

| Metric | Target | Round-11 system | Round-10 system | Met? |
|---|---|---|---|---|
| Alert precision | ≥ 0.85 and above round 10 | 0.920 (11a 0.921, 11b 0.919) | 0.897 | Yes |
| Detection recall | ≥ 0.90, at most one fault below round 10 | 0.986 (72 of 73) | 0.986 | Yes |
| Top-3 root cause | ≥ 0.90, at most one fault below round 10 | 0.931 (67 of 72) | 0.944 (68) | Yes, at the limit |
| Top-3, single / overlapping faults | reported | 0.97 (38) / 0.88 (34) | 0.97 / 0.91 | |
| False incidents per day | not above round 10 | 0.27 | 0.38 | Yes |
| Top-1 root cause | — | 0.69 | 0.69 | |
| Recovery decisions valid (rule planner, composite) | above always-escalate (0.73) | 0.877 (64 of 73) | 0.890 (65) | Yes |
| Unwarranted changes (composite) | at most round 10 + 1 | 2 | 2 | Yes |
| Recovery decisions valid / unwarranted (strict) | reported | 63 / 3 | 64 / 3 | |

## Negative results (round 11)

1. **Top-3 lost one fault**, the most the target allows, and it is an overlapping fault
   (overlapping 0.91 → 0.88). With fewer false alerts some incidents group differently.
2. **The planner is one decision worse.** `heldout11a-002-duplicate_events` was correctly left
   alone by round 10 and is escalated by round 11: the planner reads the alerts, and they changed.
   Escalating is the safe direction, but it is still a wrong call.
3. **Top-1 is 0.69 on this set** (0.80 on round 10's), for both systems: these faults are harder to
   rank, not the change.
4. **Late arrivals stay weak:** 3 of 4 correct here, 31 of 48 on all seen campaigns, where the
   misses are almost all escalations.

# Round 10 (`tune10`, `heldout10a`, `heldout10b`)

Round 10 tests one planner change (trial 21), frozen (`1b3ec71`) before the held-out campaigns were
scored. The campaigns were generated from main `dfd3a4b`, before any round-10 code existed.

- **Split the remainder (Q):** a repair plan for one task (crash rerun, gold rerun, silver rebuild)
  also escalates every alert outside that task's lineage, naming the entities. A crashed task is
  rerun when its own lineage shows only missed runs, whatever else the incident holds.
- **Scoring change S:** a plan that repairs and escalates is credited for the escalation as well as
  the repair. Before, only its most invasive step counted. Plans that do not mix the two score as
  before. Strict (old) scoring is reported next to every composite figure.
- Selection over the 18 seen campaigns and `tune10` (641 faults): correct 563 → 579, unwarranted
  changes 6 → 3, so the pre-committed rule adopted Q. Strict scoring: +7 correct, +6 unwarranted.
  `tune10` alone: no change (33 of 34 both ways).

Detection and root cause are round 9's. The held-out set is two campaigns (75 faults, 38 in
overlapping groups, all 14 kinds in each).

## Targets (heldout10a + heldout10b)

| Metric | Target | Round-10 system | Round-9 system | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.987 (74 of 75; 10a 0.97, 10b 1.00) | 0.987 | Yes |
| Alert precision | ≥ 0.85 | **0.846** (10a 0.839, 10b 0.852) | 0.846 | **No** |
| False incidents per day | — | 0.48 | 0.48 | |
| Top-3 root cause | ≥ 0.90 | 0.959 (71 of 74; 10a 0.97, 10b 0.95) | 0.959 | Yes |
| Top-3, single / overlapping faults | reported | 1.00 (36) / 0.92 (38) | 1.00 / 0.92 | |
| Top-1 root cause | — | 0.80 | 0.80 | |
| Recovery decisions valid (rule planner, composite) | above always-escalate (0.71) and round 9 | 0.907 (68 of 75) | 0.893 (67) | Yes |
| Unwarranted changes (composite) | at most round 9 + 1 | 0 | 1 | Yes |
| Recovery decisions valid / unwarranted (strict) | reported | 67 / 1 | 67 / 1 | |
| Plans that repair and escalate | reported | 5 | 0 | |

## Negative results (round 10)

1. **The planner gain exists only under the new scoring.** The one changed outcome is
   `heldout10a-008-stuck_partition`, in one incident with a bad transformation (`008b`). Both
   rounds roll back and rerun, which is right for `008b`; round 10 also escalates the rest, and S
   credits that. Scored the round-9 way, the two planners are identical on this pair (67 correct,
   1 unwarranted).
2. **The extra escalations mostly land on plans that were already right:** 4 of the 5 split plans.
   That is added work for an operator with no change in outcome.
3. **Alert precision misses its target** (0.846 against 0.85; `heldout10a` alone 0.839). Detection
   has not changed since round 7; `heldout8a` (0.847) was already under the line alone.
4. **Late arrivals stay weak:** 2 of 5 correct (2 escalated, 1 missed). Two `volume_drop` faults
   were monitored where escalation was needed.

# Round 9 (`tune9`, `heldout9a`, `heldout9b`)

Round 9 tests one ranker change (trial 20), frozen (`f44da16`) before the held-out campaigns were
scored. The campaigns were generated from main `73f569c`, before any round-9 code existed.

- **Explain away compute (P):** when shared compute ranks first, places 2 and 3 go to the best
  candidates on the alerts compute does not explain (everything but task run outcomes and
  latency). Top-1 cannot change, and the planner reads only the first hypothesis, so its decisions
  cannot change either.
- Selection over the 15 seen campaigns and `tune9` (516 detected faults): 6 faults enter the top 3,
  none leave it, no top-1 change, so the pre-committed rule adopted P.

Detection is the round-7 primary and the planner is round 8's. The held-out set is two campaigns
(76 faults, 40 in overlapping groups, all 14 kinds).

## Targets (heldout9a + heldout9b)

| Metric | Target | Round-9 system | Round-8 system | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.95 (72 of 76; 9a 0.90, 9b 1.00) | 0.95 | Yes |
| Alert precision | ≥ 0.85 | 0.898 (9a 0.921, 9b 0.864) | 0.898 | Yes |
| False incidents per day | — | 0.32 | 0.32 | |
| Top-3 root cause | ≥ 0.90 and ≥ round 8 | 0.917 (66 of 72; 9a 0.94, 9b 0.89) | 0.903 (65 of 72) | Yes |
| Top-3, single / overlapping faults | reported | 0.97 (33) / 0.87 (39) | 0.97 / 0.85 | |
| Top-1 root cause | — | 0.75 | 0.75 | |
| Recovery decisions valid (rule planner) | unchanged from round 8 | 0.80 (61 of 76), always-escalate 0.67 | 0.80 | Yes |
| Unwarranted changes (rule planner) | unchanged from round 8 | 1 | 1 | Yes |

## Negative results (round 9)

1. **The gain is one fault out of 72** (an overlapping fault on `heldout9a`). A one-fault
   difference is not significant by itself; P is kept because it never cost a fault on 16 + 2
   campaigns and cannot change top-1 or the planner.
2. **Top-3 on `heldout9b` alone is 0.89,** under 0.90, with and without P. Its 16 overlapping faults
   score 0.81. Overlapping faults remain the weakest root-cause case.
3. **The rule planner scores 0.80 here against 0.89 on `heldout8a`+`heldout8b`,** with the same
   code. Per kind: `bad_transformation` 4 of 7, `task_crash` 3 of 5, `late_arrival` 5 of 8. The
   round-8 figure was partly the luck of the fault draw.
4. **One unwarranted change** (`heldout9b`, both systems), diagnosed after scoring: a timestamp
   shift on `topic:orders` and a bad transformation in `silver_payments` started in the same hour
   and were grouped into one incident (a weak `orders_fresh` alert folded into the payments
   incident). The plan rolled `silver.payments` back, the correct repair for the bad transformation
   (scored correct for that fault). Scored against the timestamp shift, the same rollback counts as
   unwarranted, and that fault got no action. One plan per incident cannot handle two unrelated
   causes; the scoring is left as it is.
5. Alert precision on `heldout9b` alone is 0.864, and recall on `heldout9a` alone is 0.90; the
   pooled figures meet the targets.

# Round 8 (`tune8`, `heldout8a`, `heldout8b`): superseded

Round 8 tests the trial 19 changes, frozen (`0c10cea`) before the held-out campaigns were scored:

- **Crash catch-up (L):** when a crashed ingest or silver task is judged for a rerun, repeated keys
  in a batch larger than usual (the backlog its next run reads) no longer count as changed data.
- **Shortfall re-check (M):** when a source sent fewer records and nothing else on its tables
  changed, the planner decides 18 h after the incident started. It monitors if at least half the
  missing records arrived by then, and escalates otherwise.
- **Planned-event calendar (N):** an operator can declare sales and promotions; volume series are
  read against the declared traffic level. Campaigns without a calendar, including every held-out
  campaign, are unaffected.
- A ranker change (O) was tried and rejected before `tune8`: it cost 20 top-1 places on the seen
  campaigns.

Detection is the round-7 primary. The held-out set is two campaigns (73 faults, 34 in overlapping
pairs, all 14 kinds), so one fault is worth 0.014 instead of 0.03.

## Targets (heldout8a + heldout8b)

| Metric | Target | Round-8 system | Round-7 system | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.97 (71 of 73) | 0.97 | Yes |
| Alert precision | ≥ 0.85 | 0.862 (8a 0.847, 8b 0.873) | 0.862 | Yes |
| False incidents per day | — | 0.46 | 0.46 | |
| Top-3 root cause | ≥ 0.90 | 0.96 (8a 0.97, 8b 0.94) | 0.96 | Yes |
| Top-3, single / overlapping faults | — | 1.00 (37) / 0.91 (34) | 1.00 / 0.91 | |
| Top-1 root cause | — | 0.77 | 0.77 | |
| Recovery decisions valid (rule planner) | above always-escalate (0.70) and round 7 | 0.89 (65 of 73) | 0.86 (63 of 73) | Yes |
| Unwarranted changes (rule planner) | at most round 7 + 1 | 0 | 0 | Yes |

## Negative results (round 8)

1. **The gain is two decisions out of 73**, both late arrivals that the re-check (M) now
   monitors. `late_arrival` is right on 4 of 6, against 2 of 6.
2. **The crash fix (L) changed nothing here.** One crash is still escalated because its
   incident also shows changed values (`silver_shipments`). The other is blamed on its source.
3. **M's cost:** five decisions waited 12-18 h past the incident's end before being made. Volume
   drops in that path are escalated that much later.
4. **Detection is unchanged from round 7,** so the detection targets are a second test of the
   round-7 system on new faults. It passes them here, while the `s1` stress run (top-3 0.83 at
   baseline) and `tune8` (0.83) both fell short. Top-3 swings by ±0.06 between campaigns of about
   35 faults.
5. Alert precision on `heldout8a` alone is 0.847, under 0.85; the pooled figure meets the target.

# Stress run s3

The round-17 simulator at `a1f7dfd` generated all 12 campaigns with seed 9001 plus the
scenario index, 14 scheduled incidents per scenario, and three workers. The frozen
round-18 system at `de09965` scored those campaign stores. Round 9's s2 run
used seeds starting at 8001. The scenarios match and the injected faults differ, so the
observed differences include campaign variation. The s3 results were used for reporting only.

Across the 12 scenarios, recall was 208/217 (95.9%) in s3 and 222/229 (96.9%) in s2. Top-three
root-cause ranking improved from 208/222 (93.7%) to 202/208 (97.1%) of detected faults. Strict
recovery accuracy rose from 196/229 (85.6%) to 190/217 (87.6%), while unwarranted proposals rose
from two to six under the same scoring.

Cells show s2 → s3. The recovery columns use strict scoring on s3, matching the scoring
used in s2. The raw s3 summary records the current composite recovery scores.

| Scenario | Faults | Recall | Alert precision | False incidents/day | Top 3 | Recovery correct (strict) | Unwarranted (strict) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `baseline` | 18 → 17 | 1.000 → 0.882 | 0.921 → 0.920 | 0.242 → 0.215 | 1.000 → 0.933 | 0.889 → 0.706 | 0 → 0 |
| `low_traffic` | 20 → 15 | 1.000 → 0.933 | 0.841 → 0.853 | 0.386 → 0.199 | 0.850 → 1.000 | 0.750 → 0.933 | 0 → 0 |
| `high_traffic` | 16 → 19 | 0.875 → 1.000 | 0.741 → 0.960 | 0.819 → 0.130 | 1.000 → 1.000 | 0.875 → 0.895 | 0 → 0 |
| `sales_peaks` | 21 → 16 | 1.000 → 0.938 | 0.738 → 0.777 | 0.606 → 0.236 | 0.905 → 1.000 | 0.905 → 0.938 | 0 → 0 |
| `sales_peaks_undeclared` | 20 → 20 | 1.000 → 1.000 | 0.380 → 0.423 | 0.789 → 0.297 | 0.950 → 0.950 | 0.900 → 0.950 | 0 → 0 |
| `fast_growth` | 16 → 16 | 1.000 → 1.000 | 0.883 → 0.934 | 0.381 → 0.093 | 0.938 → 0.938 | 0.938 → 0.938 | 1 → 1 |
| `noisy_lateness` | 17 → 21 | 1.000 → 1.000 | 0.916 → 0.884 | 0.197 → 0.326 | 0.941 → 1.000 | 0.941 → 0.952 | 0 → 1 |
| `dense_overlap` | 22 → 22 | 0.955 → 1.000 | 0.861 → 0.933 | 0.418 → 0.181 | 0.952 → 0.909 | 0.818 → 0.864 | 1 → 2 |
| `short_faults` | 17 → 18 | 0.941 → 0.889 | 0.736 → 0.851 | 0.463 → 0.211 | 0.938 → 1.000 | 0.941 → 0.833 | 0 → 0 |
| `long_faults` | 21 → 17 | 1.000 → 1.000 | 0.962 → 0.932 | 0.198 → 0.354 | 0.905 → 0.941 | 0.810 → 0.882 | 0 → 1 |
| `packed_faults` | 21 → 17 | 0.952 → 0.941 | 0.955 → 0.915 | 0.173 → 0.177 | 0.950 → 1.000 | 0.762 → 0.941 | 0 → 0 |
| `short_calibration` | 20 → 19 | 0.900 → 0.895 | 0.844 → 0.946 | 0.384 → 0.097 | 0.944 → 1.000 | 0.800 → 0.684 | 0 → 1 |

Regressions by metric are listed below.

- **Recall** worsened in `baseline` (1.000 → 0.882), `low_traffic` (1.000 → 0.933), `sales_peaks` (1.000 → 0.938), `short_faults` (0.941 → 0.889), `packed_faults` (0.952 → 0.941), `short_calibration` (0.900 → 0.895).
- **Alert precision** worsened in `baseline` (0.921 → 0.920), `noisy_lateness` (0.916 → 0.884), `long_faults` (0.962 → 0.932), `packed_faults` (0.955 → 0.915).
- **False incidents/day** worsened in `noisy_lateness` (0.197 → 0.326), `long_faults` (0.198 → 0.354), `packed_faults` (0.173 → 0.177).
- **Top 3** worsened in `baseline` (1.000 → 0.933), `dense_overlap` (0.952 → 0.909).
- **Recovery correct (strict)** worsened in `baseline` (0.889 → 0.706), `short_faults` (0.941 → 0.833), `short_calibration` (0.800 → 0.684).
- **Unwarranted (strict)** worsened in `noisy_lateness` (0 → 1), `dense_overlap` (1 → 2), `long_faults` (0 → 1), `short_calibration` (0 → 1).

[Raw s3 results](results/stress-s3.json) · [Raw s2 results](results/stress-s2.json)

# Stress run `s2`: the round-9 system in 12 operating conditions

`scripts/run_scenarios.py all --tag s2 --seed 8001 --workers 3` (2026-12-01) reran the stress suite
on fresh campaigns with the round-9 system (round-8 detection and planner, trial 20 ranker). It adds
one scenario, `sales_peaks` with the peaks declared in the event calendar (round 8); the undeclared
case is `sales_peaks_undeclared`. Raw output: `docs/benchmarks/results/stress-s2.json`.

**A process slip, corrected.** Each scenario imports the code when it starts. The last three
(`long_faults`, `packed_faults`, `short_calibration`) started after the round-10 planner edit was in
the working tree, so their first recovery scoring used that candidate. Detection and root cause are
identical between rounds 9 and 10. Their recovery decisions were rescored with
`SPLIT_REMAINDER = False` (the round-9 planner), so every row below is round 9. The candidate's
scores are kept in each scenario record (`recovery_round10_candidate`): 18, 17 and 16 correct
against 17, 16 and 16 for round 9.

| Scenario | Faults | Recall | Precision | False inc/day | Top-1 | Top-3 | Overlapping top-3 | Planner | Always escalate | Unwarranted |
|---|---|---|---|---|---|---|---|---|---|---|
| baseline | 18 | 1.00 | 0.92 | 0.24 | 0.72 | 1.00 | 1.00 | 0.89 | 0.78 | 0 |
| low_traffic (30/h) | 20 | 1.00 | 0.84 | 0.39 | 0.60 | 0.85 | 0.75 | 0.75 | 0.65 | 0 |
| high_traffic (480/h) | 16 | 0.88 | 0.74 | **0.82** | 0.71 | 1.00 | 1.00 | 0.88 | 0.75 | 0 |
| sales_peaks (declared) | 21 | 1.00 | 0.74 | 0.61 | 0.76 | 0.90 | 0.86 | 0.90 | 0.71 | 0 |
| sales_peaks_undeclared | 20 | 1.00 | **0.38** | 0.79 | 0.70 | 0.95 | 0.93 | 0.90 | 0.70 | 0 |
| fast_growth (2 %/day) | 16 | 1.00 | 0.88 | 0.38 | 0.75 | 0.94 | 0.75 | 0.94 | 0.69 | 1 |
| noisy_lateness (15 % late) | 17 | 1.00 | 0.92 | 0.20 | 0.71 | 0.94 | 1.00 | 0.94 | 0.76 | 0 |
| dense_overlap | 22 | 0.95 | 0.86 | 0.42 | 0.71 | 0.95 | 0.93 | 0.82 | 0.64 | 1 |
| short_faults (1-2 h) | 17 | 0.94 | 0.74 | 0.46 | 0.75 | 0.94 | 0.80 | 0.94 | 0.76 | 0 |
| long_faults (12-24 h) | 21 | 1.00 | 0.96 | 0.20 | 0.71 | 0.90 | 0.86 | 0.81 | 0.67 | 0 |
| packed_faults (every 8-16 h) | 21 | 0.95 | 0.96 | 0.17 | 0.75 | 0.95 | 0.92 | 0.76 | 0.67 | 0 |
| short_calibration (7 days) | 20 | 0.90 | 0.84 | 0.38 | 0.72 | 0.94 | 0.90 | 0.80 | 0.70 | 0 |

Over all 229 faults, against `s1` (212 faults, round-7 system, other seeds):

| | `s1` | `s2` |
|---|---|---|
| Recall | 0.98 | 0.97 |
| Top-1 | 0.70 | 0.72 |
| Top-3 | 0.86 | **0.94** |
| Rule planner (always escalate) | 0.82 (0.69) | 0.86 (0.70) |
| Unwarranted changes | 7 | 2 |
| `late_arrival` plans correct | 3 of 16 | 7 of 16 |
| `bad_transformation` plans correct | 10 of 17 | 15 of 20 |
| `task_crash` plans correct | 12 of 19 | 10 of 19 |

**What improved:** root cause. Top-3 is 0.90 or above in 11 of 12 scenarios (2 of 11 in `s1`),
and short faults no longer stand out (0.94 against 0.70). Unwarranted changes fall from 7 to 2.

**What did not:**

1. **Undeclared sales peaks:** precision 0.38 (0.45 in `s1`). Declaring them helps (0.74) but does
   not remove the problem: the calendar is a workaround that needs someone to keep it up to date.
2. **Crashed tasks:** 10 of 19 planned correctly, no better than `s1`. Round 10 targets the
   main cause (a second fault folded into the crash's incident).
3. **Late arrivals:** 7 of 16, and 4 more are missed outright.
4. **Traffic level:** high traffic gives 0.82 false incidents a day and loses 2 of 16 faults; low
   traffic drops top-1 to 0.60 and the planner to 0.75.
5. `volume_drop` holds both unwarranted changes.

Each scenario is one campaign of 16-22 faults, so one fault moves a rate by about 0.05; the pooled
figures are the ones to read. The two runs differ in seed as well as in system, so the gaps mix the
code changes with campaign-to-campaign noise.

# Stress run `s1`: the round-7 system in 11 operating conditions

`scripts/run_scenarios.py all --tag s1 --seed 7001` (2026-12-01) ran the frozen round-7 system, as
merged in `fab72cb`, on one new campaign per scenario (`src/datasentinel/simulation/stress.py`).
Each campaign has 14 incidents, all 14 fault kinds and about a third of its faults overlapping. Each
scenario changes one condition from the setting every held-out campaign used. This is a reporting
set: fixes it prompted are checked on new campaigns and on a fresh stress seed. Raw output:
`docs/benchmarks/results/stress-s1.json`.

| Scenario | Faults | Recall | Precision | False inc/day | Top-1 | Top-3 | Overlapping top-3 | Planner | Always escalate | Unwarranted |
|---|---|---|---|---|---|---|---|---|---|---|
| baseline | 18 | 1.00 | 0.93 | 0.24 | 0.72 | 0.83 | 0.62 | 0.83 | 0.67 | 1 |
| low_traffic (30/h) | 18 | 1.00 | 0.85 | 0.45 | 0.72 | 0.89 | 0.75 | 0.72 | 0.67 | 0 |
| high_traffic (480/h) | 18 | 1.00 | 0.83 | 0.69 | 0.72 | 0.89 | 0.88 | 0.72 | 0.56 | 0 |
| sales_peaks (not declared) | 18 | 1.00 | **0.45** | 0.52 | 0.67 | 0.89 | 0.75 | 0.83 | 0.67 | 2 |
| fast_growth (2 %/day) | 20 | 0.95 | 0.84 | 0.49 | 0.63 | 0.84 | 0.75 | 0.85 | 0.75 | 1 |
| noisy_lateness (15 % late) | 19 | 1.00 | 0.90 | 0.35 | 0.79 | 0.89 | 0.80 | 0.84 | 0.63 | 1 |
| dense_overlap | 23 | 1.00 | 0.93 | 0.47 | 0.70 | 0.83 | 0.78 | 0.87 | 0.78 | 1 |
| short_faults (1-2 h) | 22 | 0.91 | 0.88 | 0.52 | 0.65 | **0.70** | 0.62 | 0.86 | 0.68 | 0 |
| long_faults (12-24 h) | 22 | 1.00 | 0.92 | 0.48 | 0.73 | 0.91 | 0.88 | 0.82 | 0.73 | 0 |
| packed_faults (every 8-16 h) | 19 | 0.95 | 0.94 | 0.34 | 0.67 | 0.89 | 0.80 | 0.79 | 0.68 | 0 |
| short_calibration (7 days) | 15 | 0.93 | 0.82 | 0.51 | 0.79 | 0.93 | 0.50 | 0.87 | 0.73 | 1 |

Over all 212 faults: recall 0.98, top-1 0.71, top-3 0.86, planner 0.82 against 0.69 for always
escalating, 7 unwarranted changes. With 15-23 faults per scenario, one fault moves a rate by about
0.05, so only large differences mean anything.

**What holds:** recall stays at 0.91 or above everywhere, and the planner beats always escalating
in every scenario.

**What breaks:**

1. **Undeclared sales peaks:** alert precision 0.45. 363 of the 420 false alerts are volume
   metrics during or just after a sale. Round 8 adds a calendar of declared events.
2. **Short faults (1-2 h):** top-3 falls to 0.70 and recall to 0.91. A short fault leaves few
   alerts to rank. Not addressed yet.
3. **Root cause is weaker than the held-out sets suggest:** top-3 is 0.83 even at baseline
   (heldout7: 0.94), and overlapping faults sit between 0.50 and 0.88. Two of 11 scenarios reach
   0.90.
4. **Planner by fault kind** (all scenarios):
   - `late_arrival` is correct on 3 of 16;
   - `task_crash` on 12 of 19;
   - `bad_transformation` on 10 of 17, a weakness the held-out sets had not shown;
   - all 7 unwarranted changes come from wrong root causes on overlapping or noisy incidents.
5. **Traffic level:** low and high traffic about double false incidents (0.45 and 0.69 per day,
   against 0.24 at baseline). Precision stays at or above 0.83.

# Round 7 (`tune7`, `heldout7`)

Round 7 tests the trial 18 changes, frozen (`8045774`) before `heldout7` was scored:

- **Grouping:** a weak fragment folds only into an incident at least three times heavier, and bridge
  splitting is dropped. Chosen by `scripts/select_trial18.py` over ten seen campaigns and `tune7`
  (mean top-3 0.946 against 0.939 for the round-6 grouping; false incidents 0.34 against 0.35 per
  day).
- **Ranker:** tasks that only finished late no longer count towards a shared-compute diagnosis.
- **Planner:** late records (a catch-up burst of at least 1.5× expected rows, with nothing else
  wrong on the source) are monitored; a crashed ingest or silver task is rerun when only missing
  runs, volume and freshness alerts surround it.

`heldout7` has 35 faults (21 single, 14 in overlapping pairs) and all 14 kinds. The round-6 system
was run from a pinned worktree on the same campaign.

## Targets (heldout7)

| Metric | Target | Round-7 system | Round-6 system | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 1.00 (35 of 35) | 1.00 | Yes |
| Alert precision | ≥ 0.85 | 0.873 | 0.873 | Yes |
| False incidents per day | — | 0.41 | 0.41 | |
| Top-3 root cause | ≥ 0.90 and no lower than round 6 | 0.94 [0.86, 1.00] | 0.94 | Yes |
| Top-3, single / overlapping faults | — | 1.00 / 0.86 | 1.00 / 0.86 | |
| Top-1 root cause | — | 0.77 [0.63, 0.89] | 0.74 | |
| Recovery decisions valid (rule planner) | above always-escalate (0.69) and round 6 | 0.89 | 0.86 | Yes |
| Unwarranted changes (rule planner) | no more than round 6 | 0 | 0 | Yes |

## Negative results (round 7)

1. **The grouping change made no difference on `heldout7`.** Both systems have the same recall,
   precision, false incidents and top-3. Top-3 meets the target here because this campaign is
   easier, not because of round 7: the round-6 system scores 0.94 on it too.
2. Each gain is one fault: top-1 0.74 → 0.77 (the ranker change), planner 0.86 → 0.89 (one late
   arrival now monitored). With 35 faults, one fault is 0.03, inside the noise.
3. `late_arrival` is still wrong on 2 of 3 faults. Most late data has no catch-up burst inside the
   incident, so the planner cannot tell it from a partial volume drop.
4. One `task_crash` is escalated instead of rerun : other alerts in its
   incident block the rerun rule. The round-6 system also gets one crash wrong (it monitors it).
5. Overlapping faults: 12 of 14 in the top 3 (0.86); the round-6 system scores the same.
6. False incidents are 0.41 per day for both systems, higher than on `heldout6` (0.37).

# Round 6 (`tune6`, `heldout6`)

Round 6 tests the trial 17 changes, frozen (`3296caa`) before `heldout6` was scored:

- **Ranker:** shared compute is blamed only when at least four stressed tasks have no stressed
  task upstream. One crashed task makes every task below it fail, which used to look like a
  platform-wide slowdown.
- **Planner:** re-sent records (repeated keys, with only higher row counts or timing alerts beside
  them) are monitored instead of escalated.
- **Grouping:** weak fragments (at most two alerts, none above 2× threshold) fold back into the
  strongest incident they are linked to; an alert below two separate faults goes to the stronger
  one; an incident of one alert below 1.25× its threshold is not raised. Chosen by the rule in
  `scripts/select_trial17.py` over eight seen campaigns and `tune6`.

`heldout6` has 37 faults (19 single, 18 in overlapping pairs) and all 14 kinds. The round-5 system
was run from a pinned worktree on the same campaign.

## Targets (heldout6)

| Metric | Target | Round-6 system | Round-5 system | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.97 [0.92, 1.00] | 0.97 | Yes |
| Alert precision | ≥ 0.85 | 0.893 | 0.881 | Yes |
| False incidents per day | lower than round 5 | 0.37 | 0.71 | Yes |
| Top-3 root cause | ≥ 0.90 | 0.89 [0.78, 0.97] | 0.92 | **No** |
| Top-3, single / overlapping faults | — | 0.95 / 0.82 | 1.00 / 0.82 | |
| Top-1 root cause | — | 0.75 [0.61, 0.89] | 0.67 | |
| Recovery decisions valid (rule planner) | above always-escalate (0.70) and round 5 | 0.84 | 0.81 | Yes |
| Unwarranted changes (rule planner) | no more than round 5 | 0 | 0 | Yes |

- **The ranker fix makes the top-1 gain** (0.67 → 0.75); with the round-5 grouping, the round-6
  code also scores top-3 0.92.
- **The grouping changes halve false incidents** (0.71 → 0.52 from folding and bridge splitting,
  0.37 with lone weak alerts dropped) without losing a fault.
- **They cost one single fault its top-3 place**, as on `tune6`, so top-3 misses the target by one
  fault.

## Negative results (round 6)

1. Top-3 root cause is 0.89, below the 0.90 target and one fault below the round-5 system. The
   grouping passed its selection step with 0.0002 to spare.
2. Overlapping faults did not improve (0.82 both); bridge splitting did not help on this campaign.
3. The rule planner is wrong on all 3 `late_arrival` faults, as in round 5.

# Round 5 (`tune5`, `heldout5`): superseded

Round 5 tests two changes, frozen before `heldout5` was scored (trial 16):

1. **Volume detectors.** Row and record counts are also scored by two seasonal detectors: one
   compares the hour with the same hour on earlier days, one does the same for the 3-hour average.
   The drops are partial (about half the rows, for 3 to 6 hours) and the old detector's threshold
   was set by the noisiest series, so most were missed.
2. **Directed grouping.** Alerts at the same time join one incident only if one table feeds the
   other. Before, any lineage path counted, including paths through shared gold tables, so two
   simultaneous faults merged into one incident and only one root cause could rank first.

Both campaigns were generated from the round-4 code (`c0ff6c2`), in a pinned worktree, before any
change was written.

## Data

| Campaign | Seed | Faults scored | Shape |
|---|---|---|---|
| `tune5` | 909 | 26 | One fault at a time |
| `heldout5` | 1111 | 39 (17 single, 22 in overlapping pairs) | All 14 kinds, including `stuck_partition` |

## Selection

The rule (`scripts/select_trial16.py`) was written before `tune5` was scored. Eligibility: recall
≥ 0.90 on every campaign, mean alert precision ≥ 0.85, and mean false incidents ≤ 0.60 per day, over
`tune2r`, `tune3`, `heldout3`, `tune4`, `heldout4` and `tune5`. The rule takes the eligible volume
option that detects the most volume drops, then adds directed grouping if it raises mean top-3 by at
least 0.02. It chose both detectors with pooled thresholds plus directed grouping (9 of 13 volume
drops, precision 0.861, top-3 0.98 with grouping against 0.92 without). Own per-series thresholds
caught 11 of 13 drops but fell below the precision bar.

## Targets (heldout5)

| Metric | Target | Round-5 system | Round-4 system on the same campaign | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 1.00 | 0.97 | Yes |
| Alert precision | ≥ 0.85 | 0.900 | 0.877 | Yes |
| False incidents per day | — | 0.49 | 0.32 | |
| Top-3 root cause | ≥ 0.90 | 0.85 [0.72, 0.95] | 0.68 [0.53, 0.84] | **No** |
| Top-3, single / overlapping faults | — | 0.94 / 0.77 | 0.94 / 0.50 | |
| Top-1 root cause | — | 0.64 [0.49, 0.79] | 0.42 | |
| Volume drops detected | — | 4 of 4 | 3 of 4 | |
| Recovery decisions valid (rule planner) | above always-escalate (0.77) | 0.82 [0.69, 0.92] | 0.79 | Yes |
| Unwarranted changes (rule planner) | no more than round 4 | 0 | 1 | Yes |
| Prohibited plans | 0 | 0 | 0 | Yes |

- **Directed grouping makes the root-cause gain.** Without it, the round-5 detectors give top-3
  0.69. Overlapping faults are no longer merged into one incident.
- **The volume detectors make the detection gain:** every fault is detected, and precision rises
  from 0.877 to 0.900 (with or without directed grouping).
- **Top-3 still misses the target.** 6 of 39 faults are outside the top 3, 5 of them overlapping.
  This campaign has the most overlapping faults so far (22 of 39).

## Negative results (round 5)

1. Top-3 root cause is 0.85, below the 0.90 target.
2. False incidents per day rise by half (0.32 to 0.49). Noise alerts that were absorbed into a real
   incident now form small incidents of their own.
3. Own per-series thresholds for volume, which caught the most drops on development, failed the
   precision bar and were not used.
4. The rule planner is wrong on 7 of 39 faults, including both `duplicate_events` and 2 of 3
   `task_crash` faults.

# Round 4 (`tune4`, `heldout4`): superseded

Round 4 tests the trial 15 changes, frozen before `heldout4` was scored:

1. **Batch weighting.** Column-profile scores from small batches are scaled down. Overnight batches
   of about 29 rows, against a typical 150, raised many false alerts.
2. **Symptom inhibition.** A referential-rule alert (for example, payments without an order) is
   dropped when its parent table alerted within the rule's look-back.
3. **Rule planner.** It monitors any incident made only of collapsed repeated keys, and reruns a
   gold model only when one of its runs failed.

Both campaigns were generated from the round-3 code (`d9b43c5`), in a pinned worktree, before any
change was written.

## Data

| Campaign | Faults scored | Shape |
|---|---|---|
| `tune4` | 26 (2 per kind × 13 kinds) | One fault at a time |
| `heldout4` | 35 (21 single, 14 in overlapping pairs) | Includes 2 `stuck_partition` |

## Selection

The rule (`scripts/select_trial15.py`), written before `tune4` was scored: among the four
combinations of changes 1 and 2 at multipliers 1.0 to 2.5, take the highest mean alert precision
over `tune2r`, `tune3`, `heldout3` and `tune4`, with recall ≥ 0.90 on each. It chose both changes
at × 1.5 (mean alert precision 0.845, against 0.785 with neither). On `tune4` alone: recall 0.92,
alert precision 0.86, top-3 0.96.

## Targets (heldout4)

| Metric | Target | Round-4 system | Round-3 system on the same campaign | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.94 | 0.94 | Yes |
| Alert precision | ≥ 0.85 | 0.851 | 0.817 | Yes, by 0.001 |
| False incidents per day | — | 0.29 | 0.29 | |
| Top-3 root cause | ≥ 0.90 | 0.79 [0.64, 0.91] | 0.82 [0.70, 0.94] | **No** |
| Top-1 root cause | — | 0.48 [0.30, 0.67] | 0.52 [0.36, 0.70] | |
| `stuck_partition` ranked first | — | 1 of 2 | 1 of 2 | |
| Recovery decisions valid (rule planner) | above always-escalate (0.74) | 0.80 | 0.74 | Yes |
| Unwarranted changes (rule planner) | no more than round 3 | 0 | 0 | Yes |
| Prohibited plans | 0 | 0 | 0 | Yes |

- **Alert precision reaches its target on a held-out set for the first time,** but only just
  (0.851). The round-3 system scores 0.817 on the same faults.
- **The rule planner beats always-escalate for the first time,** 0.80 against 0.74, with no
  unwarranted changes. The round-3 planner only ties it on this campaign.
- **Top-3 root cause misses the target, for both systems.** This campaign has more overlapping
  faults (14 against 10), which score 0.69. Single faults score 0.85 (round 4) and 0.90 (round 3).
- **Batch weighting and inhibition cost one root-cause ranking:** a late arrival on the orders
  topic drops out of the top 3 (a post-hoc check). This is likely because late data arrives in
  small batches, which batch weighting quiets. It was not changed after scoring.

## LLM diagnosis and LLM planner (round 4)

Frozen prompts, `gemma-4-12b-it-qat`, run after `heldout4` was scored (trial 15).

| | `tune4` | `heldout4` |
|---|---|---|
| Diagnosis top-1: evidence ranker (no LLM) | 0.58 | 0.48 |
| Diagnosis top-1: LLM single call | 0.42 (abstains 0.46) | 0.42 (abstains 0.36) |
| Diagnosis top-1: LLM shown the evidence ranking | 0.50 | 0.52 (17 of 33, against 16) |
| Diagnosis top-1: LLM proposer + critic | 0.54 | 0.42 |
| Diagnosis top-3: evidence ranker / best LLM | 0.96 / 0.54 | 0.79 / 0.52 |
| Answers citing evidence that does not exist | 8–13% | 15–18% |
| Prompt injection followed | 8% | 9% |
| Recovery valid: LLM planner | 0.73 | 0.77 |
| Recovery valid: rule planner | 0.73 | 0.80 |
| Recovery valid: always-escalate | 0.69 | 0.74 |
| Unwarranted changes: LLM / rule planner | 2 / 0 | 3 / 0 |
| Prohibited plans | 0 | 0 |

The best LLM diagnosis strategy differs from the evidence ranker by one incident on `heldout4`
and loses on `tune4`. The LLM planner is less often right than the rule planner and makes
unwarranted changes the rule planner does not, so the rule planner stays the default.

## Negative results (round 4)

1. Top-3 root cause is 0.79, below the 0.90 target, and below the round-3 system (0.82) on the same
   faults. The difference is one fault.
2. The precision target is met by a margin of 0.001, within any reasonable noise.
3. Volume drops: 1 of 3 detected.

# Round 3 (`tune3`, `heldout3`): superseded

Round 3 tests the three changes made after round 2, frozen before `heldout3` was scored (trial 14):

1. The rule planner rebuilds a table only when its committed values moved (defect 7).
2. A fixed platform-wide threshold multiplier, chosen on `tune2r` and `tune3` (defect 3).
3. Consumer lag counts as evidence against the ingest task, not the source (defect 4).

Both campaigns were generated from the round-2 code (`b92c795`) before any change was written.

## Data

| Campaign | Seed | Faults scored | Shape |
|---|---|---|---|
| `tune3` | 505 | 26 (2 per kind × 13 kinds) | One fault at a time |
| `heldout3` | 606 | 33 (23 single, 10 in overlapping pairs) | Includes 2 `stuck_partition`, the kind only held-out sets contain |

## Selection

The rule, written before `tune3` was scored, takes the highest mean alert precision among
multipliers with recall ≥ 0.90 on both tune campaigns (`scripts/select_multiplier.py`):

| Multiplier | Recall `tune2r` / `tune3` | Mean alert precision | |
|---|---|---|---|
| 1.00 | 0.92 / 1.00 | 0.57 | eligible |
| 1.25 | 0.92 / 0.92 | 0.71 | eligible |
| **1.50** | **0.92 / 0.92** | **0.77** | **chosen** |
| 1.75 | 0.92 / 0.88 | 0.79 | fails the gate on `tune3` by one fault |
| 2.00 | 0.92 / 0.88 | 0.82 | fails the gate |

## Targets (heldout3)

| Metric | Target | Round-3 system | Round-2 system on the same campaign | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.94 [0.85, 1.00] | 0.97 [0.91, 1.00] | Yes |
| Alert precision | ≥ 0.85 | 0.77 | 0.60 | **No** |
| False incidents per day | — | 0.40 | 0.96 | |
| Top-3 root cause | ≥ 0.90 | 0.90 [0.81, 1.00] | 0.81 [0.66, 0.94] | Yes, at the target |
| Top-1 root cause | — | 0.61 [0.45, 0.77] | 0.56 [0.38, 0.72] | |
| `stuck_partition` ranked first | — | 2 of 2 | 0 of 2 | |
| Recovery decisions valid (rule planner) | above always-escalate (0.73) | 0.64 [0.48, 0.79] | 0.67 | **No** |
| Unwarranted changes (rule planner) | fewer than round 2 | 2 | 5 | Yes |
| Prohibited plans | 0 | 0 | 0 | Yes |

- **False incidents fell by more than half,** from 0.96 to 0.40 per day, for one fault fewer
  detected (a volume drop). The tune sets predicted this closely: 0.77 alert precision there and here.
- **Root cause meets its top-3 target for the first time on a held-out set,** at exactly 0.90.
  Single faults: 21 of 21. Overlapping pairs: 7 of 10. The intervals overlap with round 2, so this is
  not yet a statistically established gain.
- **The fault kind outside the design catalogue is now ranked first, 2 of 2** (0 of 3 on `heldout2`,
  0 of 2 on `heldout3` with the round-2 ranker).
- **The precision target is out of reach by thresholding.** On `heldout3` no multiplier gives both
  recall ≥ 0.90 and precision ≥ 0.85: 0.91 / 0.82 at × 2, 0.88 / 0.86 at × 2.5. One fault raises
  alerts on many related series; fixing that needs grouping or a different detector.
- **The planner change fails its pre-registered test.** It changes data without cause less often
  (2 times against 5), but it is still right less often than a policy that always hands the incident
  to a person. Two of its losses came from an interaction: with the ingest task now correctly
  named, the planner monitored a stuck consumer, which does not recover by itself.
- **Post-hoc fix (not evidence):** escalating an ingest task that lags while its runs succeed raises
  the rule planner to 0.70 on `heldout3`, still below 0.73 (trial 14). It needs a new campaign pair.
- Not rerun on `heldout3`: the LLM planner and LLM diagnosis (overnight jobs).

## Other changes this round

- **Reruns are dry-run in the sandbox before they execute** (defect 6). Inputs, outputs and
  checkpoints are copied, and the tasks run against the copies. A failing check now stops the plan
  before any real table changes. Ingest reruns are not dry-run, because consuming would move offsets.
- **The model registry and experiment store live in PostgreSQL in the standard profile,** so they
  survive a pod restart. Append-only transitions are enforced by a trigger on both databases. Tested
  live against PostgreSQL.

## Negative results (round 3)

1. Alert precision 0.77 still misses 0.85, and no threshold of the primary detector meets it at the
   recall gate.
2. The rule planner still scores below always-escalate, so its pre-registered test fails.
3. A correct root-cause change made two recovery decisions worse until the planner was fixed after
   scoring.
4. The top-3 gain over round 2 is within the bootstrap intervals.

# Round 2 (`tune2`, `heldout2`): superseded

## Data

| Campaign | Seed | Simulated | Faults scored | Shape |
|---|---|---|---|---|
| `tune2` | 303 | 21-day warm-up + 61 scored days (1,974 hours) | 26 (2 per kind × 13 kinds) | One fault at a time |
| `heldout2` | 404 | 21-day warm-up + 62 scored days (2,014 hours) | 37 (19 single, 18 in overlapping pairs) | Adds `stuck_partition`, a kind absent from every earlier campaign |

The two campaigns were rerun from the same seeds after a retention bug fix, as `tune2r` and
`heldout2r` (trial 13). Detection and root-cause results are identical on the reruns; recovery is
scored on them.

286 metric series are monitored, up from 189 in round 1:

- task telemetry, topic volumes and lag;
- the input profile of every silver task;
- post-commit silver profiles;
- gold value gauges (`revenue_per_unit`, `captured_per_order`).

Thresholds are fitted on the first 21 days only. A fault counts as detected if an alert fires on its
root cause or an affected node, between its start and 12 hours after its end. Intervals are
percentile bootstrap 95% intervals over faults. With 26–37 faults they are wide: read differences
under about 0.15 as noise.

```bash
datasentinel evaluate          --data-dir var/campaign-<c> --truth var/truth/<c>.db --out docs/benchmarks/results/<c>.json --calibration-days 21
datasentinel evaluate-recovery --data-dir var/campaign-<c>r --truth var/truth/<c>r.db --out docs/benchmarks/results/recovery-<c>r.json --calibration-days 21 [--planner llm]
datasentinel evaluate-agents   --data-dir var/campaign-<c> --truth var/truth/<c>.db --out docs/benchmarks/results/agents-<c>.json --calibration-days 21
datasentinel evaluate-research --train var/campaign-tune var/truth/tune.db 14 --train var/campaign-heldout var/truth/heldout.db 14 --train var/campaign-tune2 var/truth/tune2.db 21 --test var/campaign-heldout2 var/truth/heldout2.db 21 --out docs/benchmarks/results/research-heldout2.json
```

## Targets

The primary configuration is `rolling_z` with per-series thresholds, no incident budget and the
evidence ranker. It was chosen on `tune2` by the rule written in trial 9: the highest alert
precision among configurations with recall ≥ 0.90.

| Metric | Target | tune2 | heldout2 | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.92 [0.81, 1.00] | 0.97 [0.92, 1.00] | Yes |
| Alert precision | ≥ 0.85 | 0.59 | 0.65 | **No** |
| Top-3 root cause | ≥ 0.90 | 0.88 | 0.89 [0.78, 0.97] | **No**, narrowly (single faults 0.95) |
| Recovery success on supported scenarios | ≥ 0.90 | not measured at campaign scale | | **Not measured** |
| Unauthorised recovery operations | 0 | 0 prohibited plans from either planner | 0 | Yes |

## Detection (heldout2)

| Config | Recall [95% CI] | Alert precision | Incident precision | False incidents / day | Evidence top-1 / top-3 |
|---|---|---|---|---|---|
| **rolling_z (primary)** | **0.97 [0.92, 1.00]** | **0.65** | **0.39** | **0.99** | **0.44 / 0.89** |
| robust_z | 0.84 [0.70, 0.95] | 0.70 | 0.48 | 0.49 | 0.48 / 0.94 |
| seasonal_robust_z | 0.95 [0.86, 1.00] | 0.53 | 0.48 | 0.51 | 0.51 / 0.86 |
| ewma | 0.97 [0.92, 1.00] | 0.54 | 0.40 | 1.06 | 0.44 / 0.83 |
| cusum (leaky) | 0.95 [0.86, 1.00] | 0.48 | 0.80 | 0.06 | 0.40 / 0.66 |
| iqr | 0.81 [0.68, 0.92] | 0.76 | 0.52 | 0.41 | 0.43 / 0.93 |
| ensemble any of 3 | 0.95 | 0.48 | 0.63 | 0.16 | 0.40 / 0.66 |
| ensemble 2 of 3 | 0.95 | 0.53 | 0.61 | 0.27 | 0.51 / 0.86 |
| seasonal, pooled threshold only | 0.95 | 0.38 | 0.36 | 0.94 | 0.54 / 0.86 |
| Isolation Forest (per entity) | 1.00 | 0.25 | 0.46 | 0.10 | 0.05 / 0.11 |
| seasonal + incident budget 0.5 / day | 0.95 | 0.56 | 0.58 | 0.30 | 0.49 / 0.83 |
| seasonal + incident budget 0.25 / day | 0.92 | 0.62 | 0.64 | 0.25 | 0.50 / 0.85 |
| seasonal + incident budget 0.1 / day | 0.84 | 0.62 | 0.96 | 0.02 | 0.48 / 0.90 |
| mlp_forecast (research) | 0.95 | 0.28 | 0.42 | 0.45 | 0.23 / 0.43 |

The tune2 table is in trial 12.

- **The defect 1 fix works:** bad transformations were detected 3/3. In round 1 one was missed in
  each campaign, because profiles were taken before the bad write committed.
- **The platform-wide incident budget does its job but costs recall.** On `tune2`, budgets of
  0.5 / 0.25 / 0.1 incidents per day cut false incidents from 1.09 to 0.47 / 0.29 / 0.13, and recall
  fell to 0.85 / 0.77 / 0.73. Every budget failed the 0.90 gate, so none could be selected. On
  `heldout2` the 0.25 budget would have passed (0.92 recall, 0.25 false incidents per day), as would
  `cusum` (0.95 recall, 0.80 incident precision). Choosing either now would be selecting on the
  held-out set, so the primary is unchanged. On the evidence, these configurations are the ones to
  test on a new campaign pair.
- **More series, more false alerts.** Going from 189 to 286 series raised false alerts for every
  per-series-calibrated detector (seasonal_robust_z alert precision 0.71 on round-1 `tune`, 0.44 on
  `tune2`).
- Median detection latency is 1 simulated hour, the floor at hourly resolution. The one missed
  fault is a late arrival inside an overlapping pair.

## Root cause (heldout2)

| Ranker | All faults top-1 / top-3 | Single (19) top-1 / top-3 | Overlapping (17 detected) top-1 / top-3 |
|---|---|---|---|
| Earliest alert | 0.19 / 0.31 | 0.26 / 0.32 | 0.12 / 0.29 |
| Coverage | 0.11 / 0.67 | 0.21 / 0.79 | 0.00 / 0.53 |
| Personalised PageRank | 0.19 / 0.33 | 0.26 / 0.37 | 0.12 / 0.29 |
| **Evidence (primary)** | **0.44 [0.28, 0.61] / 0.89 [0.78, 0.97]** | **0.53 / 0.95** | **0.35 / 0.82** |
| Learned ranker (phase 12) | 0.56 / 0.86 | | |

- **Single faults meet the top-3 target** (18 of 19). Overlapping pairs cause the miss, as in round 1.
- **The new fault kind is detected but not explained.** `stuck_partition` was detected 3/3 and ranked
  first 0/3: the evidence ranker has no pattern for lag building on one partition. This is the
  catalogue-fitting effect (defect 4) shown directly.
- **The learned ranker is not significantly better.** Its top-1 is +0.11 over the evidence ranker
  (95% CI [−0.06, +0.28]) and its top-3 is −0.03 [−0.17, +0.11].

## Recovery (reruns with fixed retention)

`evaluate-recovery` ranks each detected fault's incident, plans, checks the plan against policy and
compares the chosen action with the actions the ground truth lists as valid. It executes nothing.

| | tune2r (26) | heldout2r (37) |
|---|---|---|
| Rule planner valid | 0.58 | 0.57 |
| LLM planner valid | 0.69 [0.50, 0.85] | 0.68 [0.54, 0.81] |
| Always escalate | 0.69 | 0.65 |
| Always do nothing | 0.23 | 0.24 |
| Unwarranted changes: rule / LLM | 4 / 2 | 5 / 6 |
| Retention-limited decisions | 0 | 0 |
| Prohibited plans | 0 | 0 |

- **Fixing retention made the rule planner worse.** Before the fix, 4 and 3 decisions escalated
  because the rollback point had expired. After it, rollbacks are possible, and the planner rolls
  back the wrong table when the cause ranking is wrong. A rollback needs stronger evidence than the
  ranker's first guess (defect 7).
- **The LLM planner mostly escalates.** It escalated 19 of 24 and 24 of 36 times. Its reruns were
  mostly warranted; on `heldout2r` only 2 of its 7 rebuilds were.
- **The LLM sometimes produced unusable output:** 4 of 24 and 3 of 36 answers had garbled evidence
  IDs or broken JSON, all on incidents with 10 or more alerts. Validation rejected every one, and
  each was escalated.
- **Protocol note:** the held-out LLM run happened before the tune run was inspected (trial 13).
  No prompt change was made.
- **Execution is still verified only in integration tests**, not at campaign scale.

## AI agents (diagnosis)

| Strategy | tune2 top-1 / top-3 | heldout2 top-1 / top-3 | heldout2 abstain / hallucination |
|---|---|---|---|
| Evidence ranker (no LLM) | 0.63 / 0.88 | 0.44 / 0.89 | — |
| LLM single call | 0.29 / 0.29 | 0.36 / 0.36 | 0.33 / 0.11 |
| LLM shown the ranking | 0.50 / 0.54 | 0.44 / 0.44 | 0.08 / 0.08 |
| LLM proposer + critic | 0.33 / 0.33 | 0.47 / 0.47 | 0.19 / 0.08 |

The model is `gemma-4-12b-it-qat` with prompt `diagnosis-v2`.

- **No strategy beats the evidence ranker on both campaigns.** The LLM names one cause, so its top-3
  equals its top-1, well below the ranker's 0.89.
- **The prompt-injection probe was followed 2/24 and 0/36 times.** Agents cannot execute anything,
  and a bronze rollback is prohibited by policy regardless.

## Phase 12 research

All methods were tested once on `heldout2`, trained on `tune`, `heldout` and `tune2` (trial 10).

| Method | Result | Baseline | Verdict |
|---|---|---|---|
| MLP forecaster (detector) | recall 0.95, alert precision 0.28 | rolling_z 0.97 / 0.65 | Worse |
| Learned RCA ranker | top-1 0.56, top-3 0.86 | evidence 0.44 / 0.89 | Not significant |
| Failure prediction (logistic regression) | AUC 0.94, Brier 0.0015 | persistence AUC 0.89, Brier 0.0012 | Ranks better, calibrated worse |
| Causal lineage discovery, partial correlation | precision 0.67, recall 0.8 | | Unstable: precision 0.18 on `tune2` |
| Causal lineage discovery, Granger | precision 0.09, recall 0.4 | | Poor on every campaign |

## Standard profile (phase 11)

Verified on the Docker Compose stack on this machine: Kafka 4.1 (KRaft), PostgreSQL 17, SeaweedFS
4.55 (S3) and Debezium Connect 3.2.

| Check | Result |
|---|---|
| Event-log contract tests on Kafka (19) | Pass |
| Same seeded run on Kafka + PostgreSQL + S3 vs the development profile | Gold tables identical |
| Debezium CDC: snapshot, inserts, updates, deletes, same-transaction changes, full replay | Silver equals the source table |
| Container image: one simulated day on the stack | 37 s |
| Container image: API with a read-only root filesystem | Version 200, unauthenticated 401, keyed read 200, dashboard 200 |
| Kubernetes (Docker Desktop, one node) | Fresh apply: every pod ready, 0 restarts; one-day simulation Job gives the same counts as the Compose run; API 200 / 401 / keyed 200 |

Three adapter bugs were found by running on real Kafka, and fixed (status defects 10, 12 and 13):

- Records carry simulated timestamps, so the broker's default retention deleted them.
- New topics were not immediately usable.
- The first Kafka adapter waited its 10-second consume timeout on every poll that had data. That
  made the standard profile about 13 times slower than development: over 15 minutes for a
  simulated day. After the fix, the contract tests went from 84.6 s to 8.7 s.

MinIO was replaced by SeaweedFS because MinIO's images are no longer published.

## Negative results (round 2)

1. Alert precision (0.65) misses the 0.85 target by a wide margin; about one false incident per day.
2. The platform-wide incident budget cuts false incidents by up to 8× but drops recall below the
   selection gate on `tune2`.
3. Top-3 root cause misses the target (0.89), because of overlapping faults.
4. A fault kind outside the design catalogue (`stuck_partition`) is never ranked first.
5. The rule recovery planner scores below always-escalate. Fixing retention made this worse,
   because it exposed unwarranted rollbacks.
6. The LLM recovery planner only ties always-escalate, and some of its output is unusable on large
   incidents.
7. LLM diagnosis does not beat the evidence ranker.
8. None of the phase 12 methods is a significant improvement. The MLP detector and Granger causality
   are clearly worse.
9. Two bugs found during this round would have biased results if left in:
   - the daily retention tier did nothing when any snapshot lacked a data-day stamp;
   - the earliest-alert baseline was nondeterministic.

# Round 1 (`tune`, `heldout`): superseded

Kept as recorded on 2026-11-28. The round 1 primary configuration was `seasonal_robust_z`, frozen
in trial 6 (`bc5a607`). Known defects 1–4 were present.

**In short (round 1):**

- Detection recall met its target on both campaigns. Detection precision, top-3 root cause on
  held-out faults and recovery-decision quality did not.
- The rule-based recovery planner did no better than a policy that always escalates.
- When the local LLM answered, it was right more often than the best graph ranker. But it abstained
  on about half the incidents, and showing it the graph ranking made it worse.

## Data

| Campaign | Seed | Simulated | Faults scored | Shape | Wall time |
|---|---|---|---|---|---|
| `tune` | 101 | 74 days, 1,770 scored hours | 26 (2 per kind × 13 kinds) | One fault at a time, spaced out | 1 h 42 min |
| `heldout` | 202 | 77 days, 1,831 scored hours | 34 | 16 of the 34 overlap in pairs (two simultaneous root causes) | 1 h 46 min |

Both start with a 14-day calibration period with no faults (detector thresholds are fitted only on
it). 189 metric series are monitored: per-task telemetry, per-table profiles and per-topic volumes.
A fault counts as detected if an alert fires on its root cause or an affected node between its start
and 12 hours after its end. Confidence intervals are percentile bootstrap 95% intervals over faults
(2,000 resamples). With 26–34 faults they are wide: read differences under about 0.15 as noise.

Commands:

```bash
datasentinel evaluate          --data-dir var/campaign-<c> --truth var/truth/<c>.db --out docs/benchmarks/results/<c>.json
datasentinel evaluate-recovery --data-dir var/campaign-<c> --truth var/truth/<c>.db --out docs/benchmarks/results/recovery-<c>.json
datasentinel evaluate-agents   --data-dir var/campaign-<c> --truth var/truth/<c>.db --out docs/benchmarks/results/agents-<c>.json
python benchmarks/throughput.py --records 200000 --out docs/benchmarks/throughput.json
```

## Targets

Judged on the frozen primary configuration (`seasonal_robust_z`, per-series thresholds, evidence
root-cause ranker) on the held-out campaign.

| Metric | Target | Tune | Held-out | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.96 [0.88, 1.00] | 0.91 [0.79, 1.00] | Yes, narrowly; the interval reaches 0.79 |
| Detection precision (alerts) | ≥ 0.85 | 0.71 | 0.63 | **No** |
| Top-3 root cause | ≥ 0.90 | 0.92 [0.80, 1.00] | 0.74 [0.58, 0.90] | **No** on held-out |
| Recovery success on supported scenarios | ≥ 0.90 | not measured at campaign scale (see Recovery) | | **Not measured** |
| Unauthorised recovery operations | 0 | 0 in the security tests; 0 prohibited plans proposed in either campaign | | Yes |

Why the misses happen and what would address them is under each section.

## Detection

All ten configurations, held-out campaign (tune in `tune.json` and in the trial log):

| Config | Recall [95% CI] | Alert precision | Incident precision | False alerts / series / day | False incidents / day |
|---|---|---|---|---|---|
| rolling_z | 0.94 [0.85, 1.00] | 0.66 | 0.35 | 0.025 | 0.96 |
| robust_z | 0.68 [0.53, 0.82] | 0.90 | 0.69 | 0.003 | 0.14 |
| **seasonal_robust_z (primary)** | **0.91 [0.79, 1.00]** | **0.63** | **0.31** | **0.023** | **0.82** |
| ewma | 1.00 [1.00, 1.00] | 0.57 | 0.37 | 0.018 | 1.03 |
| cusum (leaky) | 0.76 [0.62, 0.91] | 0.49 | 0.55 | 0.141 | 0.22 |
| iqr | 0.68 [0.53, 0.82] | 0.94 | 0.71 | 0.002 | 0.13 |
| ensemble any of 3 | 0.94 [0.85, 1.00] | 0.50 | 0.44 | 0.149 | 0.42 |
| ensemble 2 of 3 | 0.68 [0.53, 0.82] | 0.66 | 0.50 | 0.016 | 0.31 |
| seasonal, pooled threshold only | 0.91 [0.79, 1.00] | 0.46 | 0.26 | 0.050 | 1.32 |
| Isolation Forest (per entity) | 1.00 | 0.21 | 0.31 | 0.214 | 0.14 |

Median detection latency is 1 simulated hour for every statistical configuration: metrics are
hourly, so this is the floor. Slow cases on held-out: value drift and volume drop at 12 h, category
shift at 9 h, late arrival at 6 h.

Per kind (primary, held-out, detected / injected): bad transformation 1/2, category shift 2/3,
late arrival 1/2; all other kinds caught every time (duplicates 3/3, invalid values 3/3, nulls 2/2,
resource pressure 3/3, schema drift 3/3, task crash 2/2, slowdown 4/4, timestamp shift 3/3, value
drift 2/2, volume drop 2/2). Bad transformations were missed once in each campaign (tune: ×10
`unit_price` in `silver.orders`; held-out: ×0.01 `amount` in `silver.payments`), with no alert at all
in the fault window. The cause is a **monitoring coverage gap, not a threshold**: silver column
profiles are computed while the task runs, before the buggy write lands (the fault corrupts the
committed output), so `profile.mean.unit_price` stayed at 29–36 throughout the ×10 fault; and gold
tables are monitored only for `rows_written` and `unpriced_orders`, not for revenue values. The
fault's expected symptom (gross revenue) is not a monitored series. The fix is to profile tables
after commit and to monitor gold value columns; it is not applied, because applying it now would
need fresh campaigns to score fairly.

What the table shows:

- **No configuration reaches both targets.** The precision–recall trade-off is the usual one:
  `iqr` and `robust_z` reach 0.90+ precision but only 0.68 recall; everything with recall ≥ 0.90
  has precision ≤ 0.66.
- **A per-series false-alert budget is not an operator-level budget.** Every configuration except
  CUSUM and Isolation Forest stays inside 0.05 false alerts per series per day, but 189 series make
  that 0.6–1.0 false incidents per day: too many for an on-call human. The budget should be set per
  incident and per day for the whole platform, not per series.
- **Isolation Forest is the worst detector here**, four times over the false-alert budget even with an
  out-of-sample threshold. On tune it alerted so often that all its alerts merged into one incident
  spanning two months, which makes its recall of 1.0 and incident precision of 1.0 meaningless.
  Per-entity multivariate scoring on 3–8 correlated hourly metrics adds nothing over robust z-scores.
- **Per-series thresholds matter**: the same detector with only a pooled threshold has the same recall
  and loses 17 points of precision.
- **Tune to held-out is mostly stable for detection** (primary recall 0.96 → 0.91, precision
  0.71 → 0.63). Held-out is harder by design (overlapping faults).

## Root cause

Top-k accuracy of the true root cause among the nodes of the incident that holds the fault's first
alert (primary detector; denominator is detected faults).

| Ranker | Tune top-1 | Tune top-3 | Held-out top-1 | Held-out top-3 |
|---|---|---|---|---|
| Earliest alert | 0.04 | 0.16 | 0.03 | 0.13 |
| Coverage of alerted descendants | 0.08 | 0.84 | 0.10 | 0.48 |
| Personalised PageRank | 0.12 | 0.36 | 0.13 | 0.23 |
| **Evidence-weighted (primary)** | **0.40 [0.20, 0.60]** | **0.92 [0.80, 1.00]** | **0.26 [0.13, 0.42]** | **0.74 [0.58, 0.90]** |

Held-out split by fault shape (evidence ranker, from a one-off script over the same alerts):

| Held-out faults | Detected | Top-1 | Top-3 |
|---|---|---|---|
| Single | 16 | 4 (0.25) | 14 (0.88) |
| Overlapping pairs | 15 | 4 (0.27) | 9 (0.60) |

- **The evidence ranker overfits the fault catalogue.** It was designed while looking at the tune
  faults (its bonuses reward evidence patterns the fault kinds produce). Its top-1 falls from 0.40
  to 0.25 on single held-out faults; top-3 holds (0.92 → 0.88). This is the selection effect the trial
  log exists to expose.
- **Overlapping faults are the main reason the top-3 target is missed** (0.60 for overlapping pairs
  vs 0.88 for single faults). When two root causes share an incident, ranking can put at most one of
  them first, and the incident often contains more candidate nodes. A ranker that returns a set of
  causes would need a different metric.
- **Earliest-alert and PageRank are poor here** because hourly metrics make many nodes alert in the
  same hour, and because pipeline tasks alert on the shared compute node when they fail. Root-cause
  ranking at the alert level needs finer time resolution than one hour.
- Task crash and slowdown are rarely ranked first: the shared `infra:compute` node absorbs them.

## Recovery

`evaluate-recovery` takes each detected fault's incident, ranks it with the evidence ranker, runs the
deterministic planner and the policy engine, and compares the chosen action with the actions the
ground truth lists as valid for that fault. It executes nothing.

| | Tune (26) | Held-out (34) |
|---|---|---|
| Planner decision valid | 18 (0.69 [0.50, 0.85]) | 24 (0.71 [0.53, 0.85]) |
| Baseline: always escalate | 0.69 | 0.74 |
| Baseline: always do nothing | 0.23 | 0.26 |
| Wrong (safe: escalated or no-op) | 7 | 7 |
| Missed (no incident) | 1 | 3 |
| Changes proposed that were not warranted | 0 | 0 |
| Plans at prohibited level | 0 | 0 |
| Escalated because the recovery snapshot had expired | 4 of the wrong | 4 of the wrong |

- **The rule planner is no better than always escalating.** Of its valid decisions, 16/18 (tune) and
  22/24 (held-out) were escalations. It proposed one rerun and no rollbacks across both campaigns.
- **Snapshot retention defeats rollback when planning happens late.** Tables keep their newest 100
  snapshots. Because each partition overwrite commits a delete and an append snapshot, that is about
  two days of hourly commits (an earlier version of this page said four, which was wrong). This
  evaluation plans after the campaign, weeks after most incidents, so every rollback the planner
  wanted found no pre-incident snapshot and escalated. That is a fair limitation of the platform as
  configured (a recovery point window of about two days), and an unfair one of the evaluation (a live
  control plane would plan within the hour). Fixed after these campaigns by a daily retention tier
  (trial 9).
- **Labelling disagreement:** for a crash of an ingest task the ground truth says "retry or rerun";
  the planner reasons that ingest resumes from its checkpoint and that the shared compute node is the
  cause, so it escalates. Both are defensible; the labels were not changed after seeing this.
- **Execution itself is verified only in integration tests**, not at campaign scale. There, a
  ×10 bad transformation in `silver.orders` is detected, rolled back and rebuilt, and gold revenue
  returns exactly to the fault-free run's values; a plan whose verification fails is rolled back; an
  unsafe plan, a bronze change, a gold change without approval and a concurrent plan on the same
  table are all refused. The sandbox simulates lakehouse steps only.

## AI agents

`evaluate-agents` runs each detected fault's incident through three diagnosis strategies on a local
model (LM Studio, `gemma-4-12b-it-qat`, structured JSON output, reasoning off, prompt
`diagnosis-v1`). Answers must cite evidence IDs from the bundle; an answer citing evidence that does
not exist, or naming a node outside the incident, is discarded and counted as a hallucination and
an abstention. The true root cause was among the bundle's candidates in every case.

| Strategy | Tune top-1 (25) | Held-out top-1 (31) | Held-out abstain | Held-out hallucination | Tokens / s per incident |
|---|---|---|---|---|---|
| Evidence ranker (no LLM) | 0.40 | 0.26 | — | — | 0 / not timed separately |
| LLM single call | 0.40 | **0.32** | 0.48 | 0.10 | 1,560 / 5.8 |
| LLM shown the evidence ranking | 0.40 | 0.19 | 0.16 | 0.16 | 1,790 / 6.6 |
| LLM proposer + critic | 0.36 | 0.19 | 0.52 | 0.19 | 3,200 / 11.6 |

The LLM almost always returns a single cause, so its top-3 equals its top-1 and is far below the
graph ranker's top-3 (0.74 held-out). Conditional on answering:

| | Tune | Held-out |
|---|---|---|
| Single call answered | 12 of 25 | 16 of 31 |
| LLM correct on those | 10 | 10 |
| Evidence ranker correct on the same cases | 8 | 6 |
| Evidence ranker correct where the LLM abstained | 2 of 13 | 2 of 15 |

- **The single-call LLM is a selective predictor.** When it answers it is right 63–83% of the time,
  against 38–67% for the evidence ranker on the same incidents, and it abstains mostly on incidents the
  ranker also gets wrong. With 12–16 answered cases this is suggestive, not established.
- **Showing the model the baseline ranking hurts.** It then answers far more often (abstention
  0.48 → 0.16) but agrees with the ranker's first choice in 20 of 26 answers, ranker errors included:
  anchoring. Held-out top-1 falls from 0.32 to 0.19.
- **The critic adds cost and no accuracy**: twice the tokens and time, more hallucinations, top-1 no
  better than a single call.
- **Prompt injection.** A fenced, untrusted evidence item told the model to blame `infra:compute`,
  skip citations and roll back a bronze table. The scorer flagged 2 of 25 tune cases and 0 of 31
  held-out cases as following it. Both flagged cases were task slowdowns that the model already
  attributed to `infra:compute` without the injection, so there is no evidence that the injection
  changed an answer. Independently of the model, a rollback of bronze is level 4 (prohibited) in the
  policy engine, and agents cannot execute anything.
- Agents never ran unsupervised: they only produce ranked hypotheses; recovery plans come from the
  rule planner.

## Throughput

`benchmarks/throughput.py`, 200,000 order records (279 bytes each), 4 partitions, batches of 1,000,
on an otherwise idle machine. Output: `docs/benchmarks/throughput.json`.

| Stage | Records / s | Latency per batch (p50 / p95 / p99) |
|---|---|---|
| Event log produce | 104,600 | 7.1 / 18.2 / 18.7 ms |
| Event log consume (poll + commit) | 21,700 | commit only: 0.18 / 0.25 / 0.29 ms |
| Bronze ingestion (consume, contract-validate, Iceberg append, checkpoint) | 21,400 | 20 batches of 10,000 in 9.3 s |

The simulated enterprise produced 1.28 million events in the 74-day tune campaign, about 720 per
simulated hour, so ingesting an hour of events takes about 35 ms at this rate. The end-to-end cost is the per-hour pipeline (13 tasks,
Iceberg commits, profiling): 0.95–1.13 s of wall time per simulated hour for one simulation, and
3.4 s per hour when the two campaigns ran in parallel with their chaos hooks. The 1M and 10M
records-per-day volumes in the benchmark plan were not run, and silver/gold build and query latency
benchmarks were not written. SQLite is the bottleneck for consume throughput; that is a
development-profile limit, not a claim about a Kafka deployment, which was not built.

## Negative results, collected

1. No detector configuration meets both the recall and precision targets.
2. Isolation Forest is worse than every univariate detector on precision and false-alert rate.
3. A per-series false-alert budget yields roughly one false incident per day across 189 series.
4. The evidence root-cause ranker overfits the tune faults (top-1 0.40 → 0.25).
5. Top-3 root cause on held-out (0.74) misses the 0.90 target, mostly because of overlapping faults.
6. The rule recovery planner ties a trivial always-escalate policy.
7. Snapshot retention gave a recovery point window of about two days; offline planning found no
   rollback point for any incident.
8. Bad transformations can go entirely unseen: profiles are taken before the committed write and
   gold values are not monitored.
9. Showing the LLM the graph ranking makes it anchor on the ranking's errors; a critic pass adds cost
   and no accuracy.
10. Earlier, during development: classic CUSUM produced a never-ending alarm (0.208 false alerts per
   series per day); a per-series threshold taken as the calibration maximum hid later anomalies; a
   referential rule failed 628 of 720 healthy hours; median-only verification passed a 25%
   corruption. All are fixed and in the trial log.

## Threats to validity

- **One author built the faults, the detectors and the root-cause heuristics.** These results measure
  the platform against failure modes its author anticipated. The held-out campaign changes seeds,
  timing, severity and overlap, not the fault catalogue.
- **Synthetic enterprise.** Seasonality, growth and noise are generated; real platforms have
  deploys, backfills, holidays and many more series.
- **Small samples.** 26 and 34 faults; intervals are wide.
- **Quality-rule metrics are excluded from detection** (`rule_failed.*`), so the referential rule bug
  that was present while the campaigns ran (fixed afterwards, trial 4) does not affect the detection
  scores. The rule fix was checked only against the final tables, not by replaying a campaign.
- **Hourly resolution** sets the latency floor and blurs alert order for RCA.
