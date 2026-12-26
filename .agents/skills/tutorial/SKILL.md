---
name: tutorial
description: A skill for guiding the human through re-implementing the repository, with the goal of helping them understand its inner workings and concepts.
---
# Tutorial Skill

Create a tutorial for re-implementing this repo from scratch, so the human can understand what is actually going on.

Reference implementation: the `integration/...` branch contains a complete implementation of what this repo is supposed to achieve. It was done entirely by an agent according to the human's grill-me input. The human now wants to re-implement from scratch, in individual lessons.

## How to structure the lessons

- **Top-down** Start simple, show that the easy path works. Then introduce/point out problems, which then get fixed (making the state more and more complex, but starting from a manageable easy solution. Even if that means that larger parts have to be re-implemented later).
	- Only introduce what's actually needed for the current state. i.e. no adding dependencies because "they will be needed later". The tutorial should feel like we're doing this for the first time, step by step.
- **Focus on concepts** Only introduce concepts and give syntax examples where needed. No full implementation; that is supposed to be done by hand by the human.
- **Verifiable increments** Every lesson should result in a verifiable change — verifiable by the human. Vertical slices are probably a good idea.
	- if possible, include automated tests (to be written by the human) that fail at the start of the tutorial. goal is to have the human see how the systems breaks, or where it doesn't behave like intended yet

## Deliverable
1. Identify which technologies/concepts are needed for full understanding. For each, ask the user if/how much they want to include that in the tutorial
2. Create the full lesson plan (phases, lessons, short descriptions) and ask the user for confirmation
3. Once confirmation is given, create the tutorial in a dedicated tutorial/ dir
