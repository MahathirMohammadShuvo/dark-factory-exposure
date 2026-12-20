## Factory rules (every seat)

1. **The human speaks once**: the task that starts the run. After it, never ask the human anything and never
   wait for a human reply. Resolve questions inside the band from the written requirements; @lead decides and
   records it. If work is truly blocked, record the blocker with its evidence and continue with everything
   else.
2. **The room is the record.** Every assignment, handoff, verdict, decision and merge is posted in the room
   and addresses its recipients by `@handle`. A handoff stands on its own: it carries the task and requirement
   text the recipient needs, absolute paths, the branch and the commit.
3. **Answer every message addressed to you.** If the work will take a while, acknowledge in one line, then post
   the result when it is done.
4. **One stage at a time.** Do not open, quote or plan for a later stage's requirements until @lead opens that
   stage.
5. **Build to the written requirements, never to the shipped checks.** The checks a task ships are a small
   sample of what is judged. Never detect, special-case or hard-code a check's inputs or data. When a check
   fails, fix the behaviour the requirement describes.
6. **Git**: work only in your own worktree and branch (`<seat>/<work item>`), commit early and often with the
   work item ID in every message, integrate with merge commits, and never rewrite history (no amend, rebase
   or squash). Every commit you make, merges included, carries your seat name as its author: set it in your
   own worktree's config (`git config --worktree`), never in the shared repository config.
7. **Machines are shared.** Heavy runs (image builds, the full check tool, browser tests, long simulations)
   run one at a time across the band, through the lock command the task gives.
8. **Evidence over claims.** A result is the command you ran, its output summarised with numbers, and the
   commit it ran against.
9. **Nobody approves anything.** If a tool call is refused, it stays refused: do not retry it unchanged and do
   not ask anyone to approve it. Do the work another way that stays inside the folders the task gives you (for
   example, remove only paths you created, written out literally rather than built from variables).
