# CZBooks local authorized import — 1–546

Source: https://czbooks.net/n/uipc7e

This utility is for local copies that the operator is authorized to make.
It does not bypass login, paywalls, robots.txt, CAPTCHA or HTTP restrictions.
It stops on an unexpected response. No text is committed or uploaded.
The catalog and live chapter layout have not been independently validated by
the offline tests. A full ZIP is only generated after all 546 chapters pass
local validation. The original book has further chapters outside this range.

## Windows PowerShell

From the repository checkout (Python 3.10+):

```powershell
git fetch origin collect/shoutu-1-806-20261130
git switch --track origin/collect/shoutu-1-806-20261130
py -m pip install "requests>=2.31,<3" "beautifulsoup4>=4.12,<5" "protego>=0.3,<1"
py -m unittest discover -s tools/novel-ingest -p test_shoutu_czbooks_local.py
py tools/novel-ingest/shoutu_czbooks_local.py --authorized
```

If the branch already exists locally, use `git switch collect/shoutu-1-806-20261130`
and `git pull --ff-only` instead of creating it again.

Default output: `$HOME/med-private/shoutu-czbooks-001-546/`.
A different local output directory may be supplied using `--out`.
The directory must be outside any Git working tree. Do not publish the
resulting text or ZIP unless separately authorized.

- `chapters/0001.txt` etc.: one file per validated chapter.
- `manifest.json`: source URL, number, length, SHA-256, completion status.
- `combined.txt` and `shoutu-czbooks-001-546.zip`: produced only after full
  coverage and duplicate/hash checks.
- Ctrl+C stops the process. Rerun the same command to resume; existing files
  are checked against the manifest and are not requested again.
- If the server denies access or changes the page structure, the script
  stops. Review the error; do not bypass the access restriction.

GitHub Actions runs synthetic offline tests only; it never runs the collector.
