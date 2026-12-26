# Tutorial Skill

Create a tutorial for re-implementing this repo from scratch, so the human can understand what is actually going on.

Reference implementation: the `integration/...` branch contains a complete implementation of what this repo is supposed to achieve. It was done entirely by an agent according to the human's grill-me input. The human now wants to re-implement from scratch, in individual lessons.

## How to structure the lessons

- Start simple, show that the easy path works. Then introduce/point out problems, which then get fixed (making the state more and more complex, but starting from a manageable easy solution. Even if that means that larger parts have to be re-implemented later). Think top-down: easy main use-case first, then get into the nitty-gritty of what can go wrong.
- Only introduce concepts and give syntax examples where needed. No full implementation; that is supposed to be done by hand by the human.
- Every coding (or else) task should result in a verifiable change — verifiable by the human. Vertical slices are probably a good idea.

## Deliverable

From these instructions, give an overview of which lessons would be created and what they would be about.
