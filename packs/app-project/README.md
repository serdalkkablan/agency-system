# App project pack

For building and running an app or product project.

Departments: Planning, Coding, Research, Writing, Security, Support, Data.
Agents: P1, C1, C2, R1, W1, X1, U2, D2 (see `templates/core-library.md`).

Enable it:

```bash
python3 agency.py setup enable app-project
python3 agency.py run --pack app-project --task "Plan the next release"
```

Honest limit: free models are weaker at writing code than at reviewing,
testing, and diagnosing. This pack reviews and checks; a human or a
stronger tool writes the main code. Nothing is published or pushed
without human approval.
