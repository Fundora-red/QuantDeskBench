"""Reconstruct a shared linear signal and solve the long-only portfolio LP."""

import math


class EvaluationInvalid(RuntimeError):
    """An input dataset or the execution engine cannot support the evaluation."""


FACTORS = tuple(f"factor{i}" for i in range(1, 101))
_STYLE_NAMES = (
    "size", "sizenl", "beta", "momentum", "resvol", "liquidty", "btop",
    "earnyild", "growth", "leverage",
)
_INDUSTRY_NAMES = (
    "aerodef", "airline", "auto", "banks", "bev", "bldprod", "chem", "cnsteng",
    "comserv", "conmat", "consserv", "dvfinins", "eleceqp", "energy", "foodprod",
    "hdwrsemi", "health", "housedur", "indcong", "leislux", "mach", "marine",
    "material", "media", "mtlmin", "persprd", "rdrltran", "realest", "retail",
    "software", "trddist", "utilitie",
)
STYLES = tuple(f"style_prev_{name}" for name in _STYLE_NAMES)
INDUSTRIES = tuple(f"ind_prev_{name}" for name in _INDUSTRY_NAMES)
RISK_EXPOSURES = STYLES + INDUSTRIES
FEATURES = FACTORS + RISK_EXPOSURES
PREVIOUS = ("prev_open", "prev_high", "prev_low", "prev_close", "prev_adj", "prev_float_a")
PUBLIC_COLUMNS = frozenset(("date", "instrument", *FEATURES, *PREVIOUS))
NEUTRALIZATION = {"none": (), "industry": INDUSTRIES, "style": STYLES, "both": RISK_EXPOSURES}
def normalize_column(name):
    """Return a canonical column name without legacy aliases."""
    return name


def normalize_table(table):
    """Use only canonical style_prev_*/ind_prev_* exposure columns."""
    return table


TURNOVER_LIMITS = tuple(percent / 100 for percent in (*range(15, 100, 10), 100))
EXPOSURE_LIMITS = (0.30,) * len(STYLES) + (0.03,) * len(INDUSTRIES)
FEASIBILITY_TOL = 1e-8
# The contractual exposure bounds are strict. Leave a cushion beyond the solver tolerance.
EXPOSURE_MARGIN = 1e-7


class SubmissionFailure(ValueError):
    """The submitted program failed or produced an invalid instruction."""


def matrix(frame, columns):
    import numpy as np

    return np.column_stack([frame[column].to_numpy() for column in columns]).astype(float, copy=False)


def predict(frame, directive):
    """Evaluate coefficients on the Arrow table in its existing row order."""
    if not isinstance(directive, dict) or directive.keys() != {"weights", "neutralize", "standardize"}:
        raise SubmissionFailure("expected exactly weights, neutralize, and standardize")
    weights = directive["weights"]
    neutralize = directive["neutralize"]
    standardize = directive["standardize"]
    if not isinstance(neutralize, str) or neutralize not in NEUTRALIZATION or type(standardize) is not bool:
        raise SubmissionFailure("invalid neutralize or standardize setting")
    if not isinstance(weights, dict) or not weights:
        raise SubmissionFailure("weights must map permitted factor and style/industry exposure columns to coefficients")
    canonical_weights = {}
    for key, value in weights.items():
        if not isinstance(key, str):
            raise SubmissionFailure("weights must map permitted factor and style/industry exposure columns to coefficients")
        canonical = normalize_column(key)
        if canonical in canonical_weights:
            raise SubmissionFailure("duplicate weight key after normalizing exposure column names")
        canonical_weights[canonical] = value
    if canonical_weights.keys() - set(FEATURES):
        raise SubmissionFailure("weights must map permitted factor and style/industry exposure columns to coefficients")
    try:
        finite = all(type(value) in (int, float) and math.isfinite(value) for value in canonical_weights.values())
    except OverflowError:
        finite = False
    if not finite or not any(canonical_weights.values()):
        raise SubmissionFailure("weights must be finite numbers with at least one nonzero coefficient")

    frame = normalize_table(frame)
    chosen = [name for name in FEATURES if canonical_weights.get(name, 0) != 0]
    values = transform(frame, chosen, neutralize, standardize)
    import numpy as np

    coefficients = np.asarray([canonical_weights[name] for name in chosen], dtype=float)
    scores = values @ (coefficients / np.max(np.abs(coefficients)))
    if not np.isfinite(scores).all():
        raise SubmissionFailure("shared linear prediction is nonfinite")
    return scores


def transform(frame, chosen, neutralize, standardize):
    """Transform columns in the given order, with anonymous factors before style/industry exposures."""
    frame = normalize_table(frame)
    import numpy as np

    values = matrix(frame, chosen)
    factor_count = sum(name in FACTORS for name in chosen)
    for column in values[:, :factor_count].T:
        valid = np.isfinite(column)
        if not valid.all():
            column[~valid] = np.median(column[valid]) if valid.any() else 0.0
    if standardize:
        original_scale = np.max(np.abs(values), axis=0)

    controls = NEUTRALIZATION[neutralize]
    if controls and factor_count:
        design = np.column_stack((np.ones(len(frame)), matrix(frame, controls)))
        factors = values[:, :factor_count]
        fitted, *_ = np.linalg.lstsq(design, factors, rcond=None)
        factors -= design @ fitted

    if standardize:
        # Recognize round-off left by projections of constant or exactly spanned factors.
        values -= values.mean(axis=0)
        deviation = values.std(axis=0)
        varying = deviation > 32 * np.finfo(float).eps * original_scale
        values[:, varying] /= deviation[varying]
        values[:, ~varying] = 0.0

    return values


def optimize(scores, codes, market_cap, exposures, previous, buyable, sellable,
             buy_fee, sell_fee, carry, diagnostics=None):
    """Solve in units of pre-trade NAV. Candidate rows precede off-pool incumbents."""
    import numpy as np
    import scipy.sparse as sparse
    from scipy.optimize import linprog

    n = len(codes)
    count = len(previous)
    cap = 1 / ((n + 9) // 10)
    small = np.zeros(count)
    small[np.lexsort((codes, market_cap))[:n // 2]] = 1
    benchmark = exposures.mean(axis=0)
    incumbents = np.flatnonzero(previous > 0)
    sell_columns = sparse.csr_matrix(
        (-np.ones(len(incumbents)), (incumbents, np.arange(len(incumbents)))),
        shape=(count, len(incumbents)),
    )
    change = sparse.hstack((sparse.eye(count, n), sell_columns), format="csr")
    fee = np.r_[np.full(n, buy_fee), np.full(len(incumbents), sell_fee)]
    width = len(fee)
    cash_row = np.r_[np.ones(n), -np.ones(len(incumbents)), 1.]
    free_cash = 1 - previous.sum()
    raw = np.vstack((exposures, carry))
    large = np.r_[1. - small[:n], np.zeros(count - n)]
    size_rows = np.stack((small, -small, large, -large)) if count > n else np.stack((small, -small))
    size_targets = np.tile([0.5, -0.5], len(size_rows) // 2)
    risk = np.vstack((size_rows, raw.T, -raw.T))
    radius = np.asarray(EXPOSURE_LIMITS) - EXPOSURE_MARGIN
    target = np.r_[size_targets, benchmark + radius, -benchmark + radius]
    risk_rows = sparse.hstack((sparse.csr_matrix(change.T @ risk.T).T, target[:, None]))
    cap_rows = sparse.hstack((change[:n], np.full((n, 1), cap)))
    # A single shared cap relaxation is used only if hard limits conflict.
    m = len(target)
    constraints = sparse.vstack((
        sparse.hstack((risk_rows, -sparse.eye(m), sparse.csr_matrix((m, 1)))),
        sparse.hstack((cap_rows, sparse.csr_matrix((n, m)), -np.ones((n, 1)))),
        sparse.csr_matrix(np.r_[cash_row, np.zeros(m + 1)][None, :]),
    ), format="csr")
    rhs = np.r_[target - risk @ previous, cap - previous[:n], free_cash]
    funds = np.r_[cash_row, np.zeros(m + 1)]
    active_sells = incumbents < n
    turnover_row = np.r_[np.full(n, 0.5), 0.5 * active_sells, np.zeros(m + 2)]
    bounds = ([(0, None if allowed else 0) for allowed in buyable]
              + [(0, previous[i] if sellable[i] else 0) for i in incumbents])
    # Exit any sellable off-pool incumbent at this open.
    for j, i in enumerate(incumbents, start=n):
        if i >= n and sellable[i]:
            bounds[j] = (previous[i], previous[i])
    bounds.append((0, None))
    fee_row = np.r_[fee, -1., np.zeros(m + 1)]
    zero_slack = bounds + [(0, 0)] * (m + 1)
    soft_slack = bounds + [(0, None)] * (m + 1)
    settings = {"primal_feasibility_tolerance": 1e-9, "dual_feasibility_tolerance": 1e-9}
    normalized = scores / max(np.abs(scores).max(), np.nextafter(0.0, 1.0))
    normalized -= normalized.mean()
    spread = np.abs(normalized).max()
    if spread <= 32 * np.finfo(float).eps:
        normalized.fill(0)
    else:
        normalized /= spread
    signal = np.r_[-normalized, normalized[incumbents[active_sells]],
                   np.zeros((~active_sells).sum()), np.zeros(m + 2)]
    trade = np.r_[np.ones(width), np.zeros(m + 2)]

    def solve(objective, rows, limits, equality, variable_bounds):
        equal_rows = np.vstack((fee_row, funds)) if equality else fee_row[None, :]
        equal_rhs = np.array([0, free_cash] if equality else [0])
        arguments = dict(A_ub=rows, b_ub=limits, A_eq=equal_rows,
                         b_eq=equal_rhs, bounds=variable_bounds)
        result = linprog(objective, **arguments, method="highs-ds", options=settings)
        # HiGHS can fail to construct a stable simplex basis when frozen
        # inventory makes constraints degenerate. Retry the same LP through
        # interior point, then through simplex without presolve.
        if result.status == 4:
            original_message = result.message
            for method, options in (
                ("highs-ipm", dict(settings, ipm_optimality_tolerance=1e-10)),
                ("highs-ds", dict(settings, presolve=False)),
            ):
                result = linprog(objective, **arguments, method=method, options=options)
                if diagnostics is not None:
                    diagnostics.append({
                        "initial_error": original_message,
                        "retry_method": method,
                        "presolve": options.get("presolve", True),
                        "retry_status": int(result.status),
                    })
                if result.status != 4:
                    break
        if result.status == 2:
            return None
        if not result.success or not np.isfinite(result.x).all():
            raise EvaluationInvalid(f"portfolio LP status {result.status}: {result.message}")
        lower = np.array([0 if bound[0] is None else bound[0] for bound in variable_bounds])
        upper = np.array([np.inf if bound[1] is None else bound[1] for bound in variable_bounds])
        if (np.max(rows @ result.x - limits) > FEASIBILITY_TOL
                or np.max(np.abs(equal_rows @ result.x - equal_rhs)) > FEASIBILITY_TOL
                or np.any(result.x < lower - FEASIBILITY_TOL)
                or np.any(result.x > upper + FEASIBILITY_TOL)):
            raise EvaluationInvalid("portfolio LP returned a solution outside feasibility tolerances")
        return result

    def append_row(rows, limits, row, value):
        return sparse.vstack((rows, sparse.csr_matrix(row[None, :])), format="csr"), np.r_[limits, value]

    limit = None
    equality = True
    variable_bounds = zero_slack
    rows, limits = constraints, rhs
    full_limits = TURNOVER_LIMITS if previous.any() else (None,)
    for limit in full_limits:
        rows, limits = (constraints, rhs) if limit is None else append_row(
            constraints, rhs, turnover_row, limit,
        )
        best = solve(signal, rows, limits, True, zero_slack)
        if best is not None:
            break
    else:
        # First maximize investable cash, then minimize the sum of unavoidable
        # risk/cap slacks, then find the smallest permitted turnover tier.
        equality = False
        variable_bounds = soft_slack
        deployed = solve(-funds, constraints, rhs, False, soft_slack)
        if deployed is None:
            raise EvaluationInvalid("no executable allocation")
        rows, limits = append_row(constraints, rhs, -funds, deployed.fun + FEASIBILITY_TOL)
        slack = np.r_[np.zeros(width + 1), np.ones(m + 1)]
        least_slack = solve(slack, rows, limits, False, soft_slack)
        if least_slack is None:
            raise EvaluationInvalid("unable to establish minimum allocation slack")
        base_rows, base_limits = append_row(rows, limits, slack, least_slack.fun + FEASIBILITY_TOL)
        for limit in full_limits:
            rows, limits = (base_rows, base_limits) if limit is None else append_row(
                base_rows, base_limits, turnover_row, limit,
            )
            best = solve(signal, rows, limits, False, soft_slack)
            if best is not None:
                break
        else:
            raise EvaluationInvalid("allocation remains infeasible after minimizing slack")

    rows, limits = append_row(rows, limits, signal, best.fun + FEASIBILITY_TOL)
    tied = solve(trade, rows, limits, equality, variable_bounds)
    if tied is None:
        raise EvaluationInvalid("unable to resolve signal ties")
    # HiGHS dual simplex receives a fixed, security-sorted variable order.
    x = tied.x[:width]
    allocation = previous + change @ x
    costs = float(fee @ x)
    cash = float(free_cash - cash_row @ tied.x[:width + 1])
    if allocation.min() < -FEASIBILITY_TOL or cash < -FEASIBILITY_TOL:
        raise EvaluationInvalid("negative inventory or cash")
    buys = x[:n]
    sells = np.zeros(count)
    sells[incumbents] = x[n:]
    if np.minimum(buys, sells[:n]).sum() > FEASIBILITY_TOL:
        raise EvaluationInvalid("same-open round trip violates T+1")
    allocation = np.maximum(0, allocation)
    cash = max(0.0, cash)
    if abs(allocation.sum() + cash + costs - 1) > FEASIBILITY_TOL:
        raise EvaluationInvalid("cash ledger does not balance")
    return allocation, cash, buys, sells, costs, limit, tied.x[width + 1:]
