"""Public causal data and scoring contract (v1.4.0). Standard library only."""
import bisect
import math
import statistics

HORIZON_MS = 6000
STALE_MS = 3000
SESSIONS = ((34200000, 41400000), (46800000, 53820000))


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def microprice(book):
    """Queue-weighted Level-1 microprice: (bid * ask_size + ask * bid_size) / (bid_size + ask_size)."""
    return (book['bid'] * book['ask_size'] + book['ask'] * book['bid_size']) / (book['bid_size'] + book['ask_size'])


def observations(events):
    """Canonical events already use exchange order; never sort malformed input away."""
    previous = (-1, -1)
    for e in events:
        if type(e['ts_ms']) is not int or type(e['seq']) is not int:
            raise ValueError('timestamp and sequence must be integers')
        if e['ts_ms'] < previous[0] or e['seq'] <= previous[1]:
            raise ValueError('out of order or duplicate event')
        previous = e['ts_ms'], e['seq']
        if e['kind'] not in ('quote', 'order', 'cancel', 'trade'):
            raise ValueError('unknown event kind')
        if e['kind'] == 'quote':
            for k in ('bid', 'ask', 'bid_size', 'ask_size'):
                if not number(e[k]) or e[k] < 0:
                    raise ValueError('invalid quote numeric field')
        else:
            if e['side'] not in ('B', 'S') or not number(e['qty']) or e['qty'] <= 0:
                raise ValueError('invalid event side or quantity')
            if not number(e['price']) or e['price'] < 0:
                raise ValueError('invalid event price')
    result = []
    for left, right in SESSIONS:
        rows = [e for e in events if left <= e['ts_ms'] < right]
        i, book, book_time = 0, None, -1
        pending = []
        for tick in range(left, right, 1000):
            while i < len(rows) and rows[i]['ts_ms'] <= tick:
                e = rows[i]
                i += 1
                pending.append(e)
                if e['kind'] == 'quote':
                    book = {k: e[k] for k in ('bid', 'ask', 'bid_size', 'ask_size')}
                    book_time = e['ts_ms']
            valid = book and 0 < book['bid'] < book['ask'] and min(book['bid_size'], book['ask_size']) > 0
            if not valid or tick - book_time > STALE_MS:
                continue
            result.append({
                'ts_ms': tick,
                'session_end_ms': right,
                'book': dict(book),
                'quote_age_ms': tick - book_time,
                'events': pending,
            })
            pending = []
    return result


def labeled(events):
    """Compute 6-second Level-1 microprice return labels in basis points (bps)."""
    obs = observations(events)
    by_time = {o['ts_ms']: o for o in obs}
    labels = []
    for o in obs:
        future = by_time.get(o['ts_ms'] + HORIZON_MS)
        if future is None or future['ts_ms'] >= o['session_end_ms']:
            labels.append(None)
        else:
            now_mp = microprice(o['book'])
            later_mp = microprice(future['book'])
            labels.append(10000.0 * (later_mp / now_mp - 1.0))
    return {
        'observations': obs,
        'labels': labels,
        'excluded_labels': sum(v is None for v in labels),
    }


def features(o):
    """Single-second legacy static baseline feature vector."""
    b = o['book']
    mid = (b['bid'] + b['ask']) / 2
    imbalance = (b['bid_size'] - b['ask_size']) / (b['bid_size'] + b['ask_size'])
    flow = []
    for kind in ('order', 'cancel', 'trade'):
        entries = [e for e in o['events'] if e['kind'] == kind]
        total = sum(e['qty'] for e in entries)
        flow.append(sum(e['qty'] * (1 if e['side'] == 'B' else -1) for e in entries) / max(total, 1))
    spread = 10000 * (b['ask'] - b['bid']) / mid
    return [imbalance, *flow, spread, o['quote_age_ms'] / 3000]


def quantile(values, q):
    if not values:
        raise ValueError('empty quantile input')
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    i = int(pos)
    return ordered[i] if i + 1 >= len(ordered) else ordered[i] + (pos - i) * (ordered[i + 1] - ordered[i])


def interpolate(x, knots):
    """Legacy piecewise-linear interpolation helper."""
    if not number(x):
        raise ValueError('nonfinite score input')
    if len(knots) < 2 or any(not number(a) or not number(b) for a, b in knots):
        raise ValueError('invalid calibration knots')
    if knots[0] != [0.0, 0.0] or knots[-1][1] != 1.0:
        raise ValueError('calibration endpoints must be zero and one')
    if any(a[0] >= b[0] or a[1] > b[1] for a, b in zip(knots, knots[1:])):
        raise ValueError('nonmonotone calibration')
    if x <= knots[0][0]:
        return knots[0][1]
    if x >= knots[-1][0]:
        return knots[-1][1]
    i = bisect.bisect_right([p[0] for p in knots], x)
    a, b = knots[i - 1], knots[i]
    return a[1] + (b[1] - a[1]) * (x - a[0]) / (b[0] - a[0])


def validate_reward_curve(curve):
    if not isinstance(curve, dict):
        raise ValueError('reward_curve must be a dict')
    for key in ('A', 'B', 'a', 'b', 'tau'):
        if key not in curve or not number(curve[key]):
            raise ValueError(f'invalid reward_curve parameter: {key}')
    A, B, a, b, tau = (float(curve[k]) for k in ('A', 'B', 'a', 'b', 'tau'))
    if not (0.0 < A < B and 0.0 < a < b < 1.0 and tau > 0.0):
        raise ValueError('reward_curve violates 0 < A < B, 0 < a < b < 1, tau > 0')
    return A, B, a, b, tau


# Fixed scoring standard: actual gain is unchanged; S(8.901187%) = 0.55.
REWARD_STANDARD_ANCHOR = 0.08901186996813895


def build_c1_reward_curve(anchor, a=0.15, b=0.75, anchor_target=0.55):
    """Deterministically derive C^1 smooth S(g) parameters from public validation anchor > 0.

    Satisfies:
      - S(0) = 0, S'(0+) = 0
      - S(A) = a, S'(A-) = 2*a/A = (b-a)/(B-A) = S'(A+)
      - S(anchor) = anchor_target (with A < anchor < B)
      - S(B) = b, S'(B-) = (b-a)/(B-A) = (1-b)/tau = S'(B+)
      - Strict monotonicity for all g > 0 and lim_{g->inf} S(g) = 1.
    """
    if not number(anchor) or anchor <= 0.0:
        raise ValueError('positive validation anchor required')
    if not (0.0 < a < anchor_target < b < 1.0):
        raise ValueError('invalid C1 curve shape targets')
    anc = float(anchor)
    A = (2.0 * a / (a + anchor_target)) * anc
    B = ((a + b) / (2.0 * a)) * A
    tau = (1.0 - b) * (B - A) / (b - a)
    curve = {
        'family': 'quadratic_linear_exponential_c1',
        'A': A,
        'B': B,
        'a': float(a),
        'b': float(b),
        'tau': tau,
        'anchor': anc,
        'anchor_target': float(anchor_target),
    }
    validate_reward_curve(curve)
    return curve


def map_gain(g, curve):
    """Low-end quadratic, mid-range linear, high-end smooth asymptotic mapping S(g) in [0, 1)."""
    if not number(g):
        raise ValueError('nonfinite score input')
    A, B, a, b, tau = validate_reward_curve(curve)
    if g <= 0.0:
        return 0.0
    if g < A:
        return a * ((g / A) ** 2)
    if g <= B:
        return a + (b - a) * (g - A) / (B - A)
    return b + (1.0 - b) * (1.0 - math.exp(-(g - B) / tau))


def score(days, calibration):
    """days: (group, labels, predictions, baseline, valid). No hidden-label feedback.

    Primary research metric:
      gain_d = (B_d - M_d) / max(B_d, epsilon)
      G = 0.5 * mean(gain_d in seen) + 0.5 * mean(gain_d in unseen)
      reward = 0.10 * coverage + 0.90 * S(G)
    q25, worst-group, directional accuracy, and proxy signal value are diagnostic-only.
    """
    eps = calibration.get('gain_epsilon', 1e-12)
    if not number(eps) or eps <= 0.0:
        raise ValueError('gain_epsilon must be a positive finite number')
    eps = float(eps)
    curve = calibration['reward_curve']
    validate_reward_curve(curve)

    groups = {}
    group_mses = {}
    group_base_mses = {}
    valid_n = total_n = 0
    dir_correct = dir_total = 0
    proxy_act_n = 0
    proxy_gross_sum = 0.0
    proxy_threshold_bps = 0.5
    details = []

    for group, y, p, base, valid in days:
        if not y or not (len(y) == len(p) == len(base) == len(valid)):
            raise ValueError('invalid scoring shapes')
        if any(not number(v) for v in y + p + base):
            raise ValueError('nonfinite trusted scoring input')
        if any(type(v) is not bool for v in valid):
            raise ValueError('invalid flags')
        # Invalid entries always fall back to zero even if caller supplies another value.
        p = [v if ok else 0.0 for v, ok in zip(p, valid)]
        mse = statistics.fmean((a - b) ** 2 for a, b in zip(y, p))
        baseline = statistics.fmean((a - b) ** 2 for a, b in zip(y, base))
        denom = max(baseline, eps)
        gain = (baseline - mse) / denom

        groups.setdefault(group, []).append(gain)
        group_mses.setdefault(group, []).append(mse)
        group_base_mses.setdefault(group, []).append(baseline)
        valid_n += sum(valid)
        total_n += len(y)

        for yi, pi in zip(y, p):
            if abs(yi) > 1e-12 and abs(pi) > 1e-12:
                dir_total += 1
                if (yi > 0.0) == (pi > 0.0):
                    dir_correct += 1
            elif abs(yi) > 1e-12:
                dir_total += 1
            if abs(pi) > proxy_threshold_bps:
                proxy_act_n += 1
                proxy_gross_sum += yi if pi > 0.0 else -yi

        details.append({
            'group': group,
            'mse': mse,
            'baseline_mse': baseline,
            'denominator': denom,
            'near_zero_denominator': baseline < eps,
            'gain': gain,
            'n': len(y),
        })

    if set(groups) != {'seen', 'unseen'}:
        raise ValueError('both hidden groups required')

    g_seen = statistics.fmean(groups['seen'])
    g_unseen = statistics.fmean(groups['unseen'])
    mean_gain = 0.5 * g_seen + 0.5 * g_unseen
    q25_seen = quantile(groups['seen'], 0.25)
    q25_unseen = quantile(groups['unseen'], 0.25)
    lower = 0.5 * q25_seen + 0.5 * q25_unseen

    coverage = valid_n / total_n
    research_mapped = map_gain(mean_gain, curve)
    components = {
        'engineering': 0.10 * coverage,
        'prediction': 0.90 * research_mapped,
    }

    group_metrics = {}
    for g_name in ('seen', 'unseen'):
        g_list = groups[g_name]
        group_metrics[g_name] = {
            'mean_gain': statistics.fmean(g_list),
            'q25_gain': quantile(g_list, 0.25),
            'median_gain': quantile(g_list, 0.50),
            'mean_mse': statistics.fmean(group_mses[g_name]),
            'mean_baseline_mse': statistics.fmean(group_base_mses[g_name]),
            'positive_days': sum(1 for v in g_list if v > 0.0),
            'total_days': len(g_list),
        }

    near_zero_days = sum(1 for d in details if d['near_zero_denominator'])
    diagnostics = {
        'q25_gain': lower,
        'worst_group_mean_gain': min(g_seen, g_unseen),
        'gain_epsilon': eps,
        'near_zero_denominator_days': near_zero_days,
        'near_zero_denominator_fraction': near_zero_days / len(details),
        'directional_accuracy_nonzero_labels': (dir_correct / dir_total) if dir_total else None,
        'proxy_signal_diagnostics': {
            'note': 'Diagnostic only (not in reward). Unmodeled transaction costs/execution constraints; overlapping 6s horizon.',
            'execution_cost_mode': 'unevaluated_proxy_only',
            'action_threshold_bps': proxy_threshold_bps,
            'participation_rate': proxy_act_n / total_n,
            'mean_gross_edge_when_active_bps': (proxy_gross_sum / proxy_act_n) if proxy_act_n else 0.0,
        },
    }

    return {
        'reward': sum(components.values()),
        'coverage': coverage,
        'mean_gain': mean_gain,
        'research_mapped': research_mapped,
        'q25_gain': lower,
        'components': components,
        'group_metrics': group_metrics,
        'diagnostics': diagnostics,
        'days': details,
    }
