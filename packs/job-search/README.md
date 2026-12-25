# Job search pack

Find work without inventing facts.

- **Research (R2)** finds listings and verifies each one on the official
  employer or platform page: title, city, pay as stated, contract,
  deadline, link, date checked. Pay is never invented.
- **Writing (W2)** drafts CV bullets and cover letters from experience
  the human supplies. No invented experience, dates, or credentials.
- **Personal work (L1, L2)** scans opportunities and prepares the
  application pack checklist from official requirements.
- **Operations (O1)** tracks applications and statuses, each change
  tied to a source event.

**Sending or submitting an application always requires human approval.**
Agents prepare; the human sends. Identity documents and CV files should
not be pasted into free-tier APIs.

Enable it:

```bash
python3 agency.py setup enable job-search
python3 agency.py run --pack job-search --task "Find remote support roles"
```
