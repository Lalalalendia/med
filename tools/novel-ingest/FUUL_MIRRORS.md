# FUUL mirror ingest in MED

Source baseline: [FUUL e7f900f1](https://github.com/Lalalalendia/fuul/tree/e7f900f16b5b104c53c8cac91ddf5c847502341c/src/full_cycle_app/sources).
Adapted public TOC URLs, selectors, bounded logical-page handling, pending-only passes,
adaptive delays, explicit failures, and deterministic reader cleanup from the
site profiles, chapter pipeline, and ChinaManager continuous collector.

MED keeps its existing strict public HTTPS allowlist, same-book identity, robots
check, no redirects, no authentication, and RAW/hash/handoff format. HTTP 429 or
an explicit access restriction stops collection; transient network/5xx failures
are retried in at most three passes, only for failed chapters. No challenge or
paywall bypass and no browser fallback. Source availability is not established by
offline fixtures. 69shuba continuation is accepted only with an explicit same-ID
second physical page; unknown pagination is reported rather than silently joined.

Use the existing Novel source ingest workflow or:
```sh
python tools/novel-ingest/source_ingest.py --source twkan \
  --book-url https://twkan.com/book/100404.html --book-key scp-marvel \
  --start 1 --end 30 --catalog-only --out-dir out/scp-catalog
```
For a public source where collection is permitted, omit catalog-only to collect
an authorized range. The workflow supports 101kks, 101kanshu, 69shuba, twkan, timotxt.
Missing author chapter numbers remain explicit gaps. A parenthesized title
range such as (20-21章) is classified separately under catalog_numbering.
The claim is metadata only; missing chapter content remains unverified, the
batch is PARTIAL if it includes the missing number, and no synthetic RAW entry
or combined.txt is created for that gap. Separate physical source IDs are
preserved independently from author chapter numbers.
This change does not establish semantic story continuity or repair obfuscated text.

## TTKS

TTKS support adapts FUUL [33fd390a](https://github.com/Lalalalendia/fuul/blob/33fd390a258b40e60c2c901369e33e7543817f91/src/full_cycle_app/sources/parsers/builtin_sites/site_ttks_tw.py).
Slug identities are distinct from author ordinals; prefer the full-catalogue heading,
otherwise retain the last DOM occurrence. Keep unnumbered entries in diagnostic
metadata, not as numbered RAW chapters. Reader extraction requires Chinese prose
in paragraph containers, removes known inline site promotions without losing prose,
and does not concatenate the next logical chapter. No browser bypass is used.
The current catalog diagnostic targets only TTKS; previous TimoTXT and TWKAN results
remain in the historical workflow runs. Live TTKS access has not been established.
