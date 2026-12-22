# AI usage note (DRAFT: edit so every sentence is true for you)

**Tools.** Kiro (AI coding agent). I used it to read the brief and data, plan the stages, write the code and tests, and draft the docs.

**Rejected or fixed output.** [Pick one real example and keep it. Candidates from this build:
(a) the first plan dead-lettered claims for members not yet loaded, which made the result depend on file order. It was changed to store them and join later.
(b) A shell command the agent used to edit `main.py` emptied the file. I had it rewrite the file.
(c) The first no-PHI log test scanned successful responses, which legitimately contain names, so it was narrowed to errors and logs.]

**What I did myself.** [Write this yourself: for example choosing SQLite and Render, deciding that pending members are not contactable, setting the worklist priority, reviewing every merge and safety rule, and running the deployment.]
