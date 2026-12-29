# Committing: RZGit

Read by the `commit` skill, which holds the shared rules: what "commit", "land" and "push" mean, and how to land.

## The message

One commit per issue, titled `RZG-N: <the issue's title without its [Type] prefix>`.

## Before the fast-forward

- Rerun the tests once (`verify.md`, stage 2: the rerun before landing).
- Bump the version by the issue's type, from the base's version after the rebase, and amend it into the commit.
  `docs/ARCHITECTURE.md` §11, "The version", has the rule, and says which commits don't bump.
- **Working straight on the base:** bump it before the commit.
