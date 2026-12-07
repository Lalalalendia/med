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



## GitHub Actions (manual only)

The manual workflow is `MED Shoutu CZBooks 1-546 manual import` in the default branch. The public repository must not expose raw text or plaintext archives. Create a repository Actions secret named `MED_SHOUTU_ARCHIVE_PASSPHRASE` with a strong random single-line passphrase of at least 24 characters. Keep the passphrase private and retain it locally for decryption.

Open Actions, select the workflow, select main, check the authorization input, and click Run workflow. Pushes run offline tests only. A complete validated archive is encrypted with GnuPG AES-256 and verified by a decrypt-and-hash round trip before the encrypted file alone is uploaded as a seven-day artifact. The passphrase is never passed to the collector. No live source request happens when the authorization box is unchecked or the secret is missing.

Download and extract the GitHub artifact wrapper, then decrypt the enclosed file using GnuPG:

```powershell
gpg --output shoutu-czbooks-001-546.zip --decrypt shoutu-czbooks-001-546.zip.gpg
```

Enter your passphrase when prompted. GitHub-hosted runners are ephemeral: if collection stops, the next manual run starts fresh. No incomplete archive is published. A local run supports resume. The live catalog, chapter layout and access policy still require validation; this workflow does not evade restrictions or promise a full result.
