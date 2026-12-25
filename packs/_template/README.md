# Make a new pack

A pack is a folder under `packs/` with a `pack.json` manifest.
Copy this folder, rename it, edit the manifest:

```bash
cp -r packs/_template packs/my-pack
```

Manifest fields:

- `name` — display name
- `description` — one line
- `departments` — department names from the template library
- `agents` — agent ids from `templates/agents.json` (e.g. `R1`, `W2`)
- `starter_tasks` — ready-made tasks, each naming its agent id

Then enable it:

```bash
python3 agency.py setup list
python3 agency.py setup enable my-pack
python3 agency.py run --pack my-pack --task "..."
```

Disable or delete the folder to remove the pack. Nothing else changes.
Folders starting with `_` are ignored by setup.
