# Offline sync plan

The Orchard app keeps working with no network and syncs when it is back.

## Order of work

1. Store every change as a local operation with a client time.
2. Send operations in order; the server answers with the accepted version.
3. On a conflict, keep both values and ask the person who made the later change.

## Open points

| Question | Current answer |
| --- | --- |
| How long are operations kept? | 30 days |
| Are photos synced on mobile data? | Only when the user turns it on |
