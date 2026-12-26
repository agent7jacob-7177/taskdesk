# Offline sync

The phone stores every change as an operation and sends the operations in order when the network is back.

## Operations

| Field | Meaning |
| --- | --- |
| `id` | made on the phone, so that a second send changes nothing |
| `tree` | the tree the change belongs to |
| `at` | the time on the phone |

## Conflicts

The server keeps both values and asks the person who made the later change. See [Testing](testing.md).
