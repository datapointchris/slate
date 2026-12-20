"""Amounts by kind for every read of cost."""

# Each kind's amount, by the kind's name. The weights in force weigh each into one cost, and a kind they leave out at 0.
type AmountsByKind = dict[str, float]
