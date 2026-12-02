---
name: create-pr
description: Use this skill when asked to create a new PR
---

# Create draft PR

All `gh` / `git push` commands need unrestricted shell (`required_permissions: ["all"]`).

## Steps

```bash
# 1. Base branch + inspect
BASE=$(git symbolic-ref --short refs/remotes/origin/HEAD | sed 's|^origin/||')
# fallback if origin/HEAD unset:
# BASE=$(git remote show origin | awk '/HEAD branch/{print $NF}')
git status
git diff
git log --oneline "origin/$BASE..HEAD"
git branch --show-current

# 2. Username + branch
USER=$(gh api user --jq .login)
# branch_name: short kebab-case from the change; ask only if unclear
git checkout -b "$USER/<branch_name>"

# 3. Commit if needed (only when user asked / changes uncommitted)
git add <files>
git commit -m "$(cat <<'EOF'
<why-focused message>

EOF
)"

# 4. Push + draft PR
git push -u origin HEAD
gh pr create --draft --base "$BASE" --title "<title>" --body "$(cat <<'EOF'
## Summary
- <1-3 bullets>

## Test plan
- [ ] <checks>
EOF
)"
```

## Rules

- Branch format: `<gh-username>/<branch_name>` — never bare `branch_name`
- Always `--draft` unless user asks otherwise
- Resolve `$BASE` from `origin/HEAD`; never hardcode `master`/`main`
- Return the PR URL
- Do not push/force-push to `$BASE`
