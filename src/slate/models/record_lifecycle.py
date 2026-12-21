"""The lifecycle an initiative and a pursuit share: the statuses each moves through, in the order a list shows them.

`someday` is work set aside but not given up. `completed` and `dropped` end the record, and a dropped
one says why.
"""

LIFECYCLE_STATUSES = ['active', 'someday', 'completed', 'dropped']
ACTIVE, SOMEDAY, COMPLETED, DROPPED = LIFECYCLE_STATUSES
TERMINAL_LIFECYCLE_STATUSES = [COMPLETED, DROPPED]
