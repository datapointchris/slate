"""Each fitted set of the constants an estimate draws its reference class with, and how well it estimated.

A set is how many of the nearest completed records stand behind an estimate, and what each
difference between two records adds to the distance between them. The newest row is in force, and
every earlier one stays, as each weights file does. With no row, the code's constants in
`services/estimates.py` hold. Each estimate names the row it drew with.

A fit writes a row. `services/estimate_fit.py` scores candidate sets by a walk-forward backtest over
the completed issues that closed in a window, each estimated only from the issues that closed
before it. The row keeps the score of the set it fitted, and of the set in force before it over the
same issues, and the weights file that weighed what each issue spent. A score therefore compares
only with another under the same weights. The trail records each row, so a fit ends every held
derivation that reads an estimate.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import BigInteger
from sqlalchemy import Boolean
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import Double
from sqlalchemy import ForeignKey
from sqlalchemy import Identity
from sqlalchemy import Integer
from sqlalchemy import Text
from sqlalchemy import text
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from slate.database.base import Base
from slate.models.estimate import TOO_LITTLE_HISTORY


class EstimateParams(Base):
    __tablename__ = 'estimate_params'
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    fitted_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text('now()'))
    # The caller whose request ran the fit: a person's username, else their `sub`, or a service's client id.
    fitted_by: Mapped[str] = mapped_column(Text, nullable=False)
    # The weights file in force when the fit ran, which weighed what each scored issue spent, null for slate's defaults.
    weights_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('applied_weights.id'), nullable=True)
    # How many of the nearest completed records stand behind one estimate.
    nearest: Mapped[int] = mapped_column(Integer, nullable=False)
    # What each difference between two records adds to the distance between them.
    other_type: Mapped[float] = mapped_column(Double, nullable=False)
    other_repo: Mapped[float] = mapped_column(Double, nullable=False)
    other_landing: Mapped[float] = mapped_column(Double, nullable=False)
    other_membership: Mapped[float] = mapped_column(Double, nullable=False)
    length_ratio: Mapped[float] = mapped_column(Double, nullable=False)
    paths_ratio: Mapped[float] = mapped_column(Double, nullable=False)
    # The span the scored issues closed in.
    window_start_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    window_end_ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # How many completed issues the backtest estimated.
    targets: Mapped[int] = mapped_column(Integer, nullable=False)
    # The median of |ln(p50 / spent)| over those issues, so 0.69 is a p50 off by a factor of two at the median.
    error: Mapped[float] = mapped_column(Double, nullable=False)
    # The share of those issues whose weighted cost fell between the estimate's p10 and p90.
    coverage: Mapped[float] = mapped_column(Double, nullable=False)
    # The set in force when the fit ran, null for the code's constants, and its score over the same issues.
    previous_params_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('estimate_params.id'), nullable=True)
    previous_error: Mapped[float] = mapped_column(Double, nullable=False)
    previous_coverage: Mapped[float] = mapped_column(Double, nullable=False)
    # How many candidate sets the search scored, how long it took, and whether it ended before its deadline.
    sets_scored: Mapped[int] = mapped_column(Integer, nullable=False)
    search_seconds: Mapped[float] = mapped_column(Double, nullable=False)
    search_converged: Mapped[bool] = mapped_column(Boolean, nullable=False)

    __table_args__ = (
        CheckConstraint(f'nearest >= {TOO_LITTLE_HISTORY}', name='nearest_reaches_an_estimate'),
        CheckConstraint(
            'other_type >= 0 AND other_repo >= 0 AND other_landing >= 0 AND other_membership >= 0 AND length_ratio >= 0 '
            'AND paths_ratio >= 0',
            name='weights_are_not_negative',
        ),
        CheckConstraint('window_start_ts < window_end_ts', name='window_is_ordered'),
        CheckConstraint('targets >= 1', name='scored_a_target'),
        CheckConstraint('coverage BETWEEN 0 AND 1 AND previous_coverage BETWEEN 0 AND 1', name='coverage_is_a_share'),
    )

    def __repr__(self) -> str:
        return f'EstimateParams(id={self.id!r}, nearest={self.nearest!r}, error={self.error!r})'
