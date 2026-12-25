# Fork maintenance workflow

Local fork of RoomMind with independent heat-source schedules and overrides. Base upstream tag:
`v2.2.1`. Feature branch: `feature/heat-source-scheduler`.

Latest known upstream tag at the time of writing: `v2.2.1`.

## Remotes

```bash
git remote -v
# origin    -> https://github.com/snazzybean/roommind.git  (upstream, until a fork is added)
# upstream  -> https://github.com/snazzybean/roommind.git
```

When a personal fork is available, set `origin` to the fork and keep `upstream` pointing at the
original repository.

## Rebase onto a new upstream release

Run from the clone (`/data/v2/cache/opencode/roommind-heat-source-scheduler`):

```bash
git fetch upstream --tags
# identify the new tag, e.g. v2.5.0
git checkout feature/heat-source-scheduler
git rebase v2.5.0
# resolve conflicts, then:
git status
```

Re-run every check before shipping:

```bash
# backend
python3 -m venv .venv-ha
.venv-ha/bin/pip install -r requirements-dev.txt
.venv-ha/bin/pytest -q
.venv/bin/ruff check custom_components/roommind tests
.venv-ha/bin/mypy custom_components/roommind

# frontend
cd frontend
npm ci
npm test
npm run typecheck
npm run lint
npm run format:check
npm run build
cd ..
```

Bump the fork version (const.py and manifest.json), commit, and produce the install archive:

```bash
git add -A
git commit -m 'chore: rebase onto upstream v2.5.0'
git format-patch --stdout v2.2.1..HEAD > roommind-heat-source-scheduler.patch
tar -czf roommind-heat-source-scheduler.tar.gz custom_components/roommind docs
```

## Installation without overwriting

Until the feature is merged upstream, do not let HACS update RoomMind from the original
repository: it would overwrite the fork. Install from the generated archive, back up the current
`custom_components/roommind` first, then restart Home Assistant.

## Future upstream PR

`docs/upstream-request.md` contains the proposal text for the maintainer. Once the feature is
merged upstream, the fork can be abandoned and the standard update channel used again.
