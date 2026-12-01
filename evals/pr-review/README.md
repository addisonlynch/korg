# PR review eval

Measures what `/korg:pr-review` finds on pull requests whose real issues are already known, so
a change to the skill or to `pr-review.yml` can be compared before and after.

The cases are the 50 PRs of [Code Review Bench](https://github.com/withmartian/code-review-benchmark)'s
offline set (Sentry, Grafana, Cal.com, Discourse, Keycloak), with its 173 human-verified golden
comments, pinned by commit in `run`.

## Running it

```bash
evals/pr-review/run <label>                      # all 50 PRs
evals/pr-review/run <label> 'grafana/grafana#79265'   # chosen PRs
evals/pr-review/judge <label>                    # score; writes out/<label>/scores.json
```

Needs `claude` and `gh`, both logged in, plus `jq` and PyYAML. A run is resumable: finished
cases are skipped and failed ones retried. To compare two versions, run each from its own
checkout under its own label and compare the two `scores.json`.

`run` executes the checkout's own `.github/workflows/pr-review.yml`: the "Run the reviewers"
step's script and `env:` as written, then the orchestrator with the action step's `claude_args`,
`prompt` and `env:`. A change to any of those is measured as CI would run it; an expression
`run` cannot resolve stops it before any session starts. The rest of the job (the check run,
the model resolution, the action's own setup) is not executed.

Nothing is written to GitHub. `shim/gh` is first on PATH: it forwards reads, records every write
to `out/<label>/<case>/gh.jsonl`, refuses anything else, and returns no existing comments or
reviews, because the benchmark PRs carry other reviewers' findings. The sessions still hold
your `gh` token in their environment, as CI sessions hold the job's.

## Reading the scores

- **recall**: golden comments the review caught, over golden comments.
- **precision**: inline comments that match a golden comment, over inline comments. A floor: an
  unmatched comment is absent from the golden set, which is not the same as wrong.
- **all / gating**: every inline comment, or only `[blocker]` and `[fix here]`.
- **verdicts**: the `agent-review` conclusions. Every benchmark PR has known issues, so
  `success` is a miss.

`scores.json` lists each case's missed golden comments and unmatched comments.

## Limits

- The PRs name no ticket, so the fitness reviewer always skips; evidence, provenance and round
  memory are not exercised either.
- The PRs are public, so a model may have seen them. Scores are comparable between two korg
  versions on the same model, and not as absolute numbers.
- One run of 50 PRs moves by a few points of recall on its own; a small difference between two
  runs is noise until it repeats.
- Each PR's head is fetched live; `case.json` records the `head_sha` a case ran on.
- The judge is an LLM (set by `JUDGE_MODEL`), using the benchmark's judge prompt. Its published
  leaderboard used other judge models and a dedup step, so those numbers are a rough reference
  only.
