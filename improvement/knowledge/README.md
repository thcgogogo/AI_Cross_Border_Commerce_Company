# Project knowledge

`records.jsonl` is the append-only project knowledge log used by the bounded
improvement loop. Each line is one JSON record. Records are deduplicated by a
content fingerprint (`id`); `created_at` does not participate in the
fingerprint. The writer rejects credential-like values, secret-like keys and
email addresses so private customer data cannot enter project knowledge.

Required fields:

- `kind`: `finding`, `opportunity`, `decision`, `lesson`, `cycle`, `report`,
  `research` or `audit`
- `source`, `title`, `summary`
- `evidence` (list of paths, URLs or digests)
- `tags` (list), `confidence` (`0..1`)
- `trust`: `internal`, `synthetic` or `untrusted-external`

Online research is always `untrusted-external` and must be reviewed before it
can drive implementation. Cycle records also carry the opportunity, acceptance
criteria, implementation result, independent evaluation, policy review, draft
PR payload, budget status and lessons. `validation_only` cycles are pipeline
drills; they never count toward the 20 shadow-development-cycle gate.

Use the CLI for writes:

```sh
.venv/bin/python -I -B improvement/autonomy_cli.py status
.venv/bin/python -I -B improvement/autonomy_cli.py report --week 2026-W51
```
