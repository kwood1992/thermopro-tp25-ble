# Wayfinder

This effort is mapped on GitHub Issues, not in this directory.

**Map:** [TP25 BLE library + HA integration](https://github.com/kwood1992/thermopro-tp25-ble/issues/1)

The map holds the destination, the standing decisions, and the fog. Tickets are
sub-issues of it, wired with native `blocked_by` dependencies, and some live in
[`thermopro-tp25-hacs`](https://github.com/kwood1992/thermopro-tp25-hacs/issues).

Find what's takeable right now — open, unassigned, no open blockers:

```bash
gh issue list -R kwood1992/thermopro-tp25-ble --search "no:assignee -label:wayfinder:map"
```

Claim a ticket by assigning it to yourself **before** starting work, so concurrent
sessions skip it. Resolve it by commenting the answer, closing the issue, and adding a
line to the map's **Decisions so far**.
