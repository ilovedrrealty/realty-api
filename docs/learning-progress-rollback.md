# Learning progress and compatible rollback

Learning progress uses one explicitly saved, account-owned reserved record in
the existing `research_workspaces` table. It adds no table, migration, grants,
provider configuration or automatic backfill. A missing-progress GET does not
insert anything.

After the first learner saves, a backend fallback based on the earlier `d7bd187`
business code must retain **both** of these reviewed changes:

- The complete `utils/learning_storage.py` helper from the learning release.
- The three `ordinary_research_filter(user.id)` applications and helper import
  in `routes/research_workspaces.py`: ordinary list, owned get/update lookup,
  and the 100-worksheet creation count.

The filter excludes only the exact server-derived UUID plus
`kind: learning-progress-v1`; unrelated worksheets and UUID collisions without
that marker remain ordinary records. The reserved learning record does not
consume any of the 100 ordinary property-research slots.

Raw older research endpoints do not understand the reserved JSON shape. Keeping
the helper and filter prevents their list/editor from displaying or overwriting
learning progress while preserving existing worksheet behavior. Keep all
learning data in place: no schema downgrade, progress deletion or data rewrite
is required. A later forward deployment can resume reading it.

This note is source guidance, not an executed fallback or restore test. A
fallback commit has not been created or deployed by this work.
