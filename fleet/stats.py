"""The statistics. They decide if something really changed or if it was only luck."""
from bisect import bisect_right
from math import log, sqrt
from statistics import median

import numpy as np

ALARM = 6.0      # see tests/test_stats.py for what this means


def wilson(hits, runs, z=1.96):
    if not runs:
        return 0.0, 1.0
    p = hits / runs
    middle, width = p + z * z / (2 * runs), z * sqrt(p * (1 - p) / runs + z * z / (4 * runs * runs))
    return max(0.0, (middle - width) / (1 + z * z / runs)), min(1.0, (middle + width) / (1 + z * z / runs))


def suspicion(answers, usual, bad):
    """CUSUM for right and wrong answers. A wrong answer adds much, a right one takes a little away, and the value never goes below 0.

    One wrong answer is luck. Many in a short time are not. The alarm stays on until the value is only half as high,
    so it does not switch on and off all the time. Returns the value and the alarm after the last answer.
    """
    wrong, right, value, alarm = log((1 - bad) / (1 - usual)), log(bad / usual), 0.0, False
    for ok in answers:
        value = min(max(0.0, value + (right if ok else wrong)), 1.25 * ALARM)
        alarm = value >= ALARM or alarm and value > ALARM / 2
    return value, alarm


def higher_than_usual(values, start=20, last=3, factor=1.3, least=0.0):
    """Are the last values clearly higher than at the start? Returns (usual, now) or None.

    The start stays fixed. If it moved with the time, a slow change would never be found.
    """
    if len(values) < start + last:
        return None
    usual, now = median(values[:start]), values[-last:]
    noise = 1.4826 * median(abs(v - usual) for v in values[:start])
    border = max(usual * factor, usual + 6 * noise, usual + least)
    return (usual, median(now)) if min(now) > border else None


def counts(reference, recent, groups=10):
    """Sorts both periods into the same groups. Empty cells are not counted here."""
    if all(isinstance(v, float) for v in reference + recent):
        edges = sorted(set(np.quantile(reference, np.linspace(0, 1, groups + 1)[1:-1]).tolist()))
        size, place = len(edges) + 1, lambda v: bisect_right(edges, v)
    else:
        common = {}
        for v in reference:
            common[str(v)] = common.get(str(v), 0) + 1
        names = {v: n for n, v in enumerate(sorted(common, key=lambda v: -common[v])[:groups])}
        size, place = len(names) + 1, lambda v: names.get(str(v), len(names))
    out = np.zeros((2, size), dtype=np.int64)
    for row, values in enumerate((reference, recent)):
        for v in values:
            out[row, place(v)] += 1
    return out


def psi(a, b):
    """Population stability index: 0 is the same, above 0.2 is usually called a clear change."""
    p, q = (a + 0.5) / (a.sum(-1, keepdims=True) + 0.5 * a.shape[-1]), (b + 0.5) / (b.sum(-1, keepdims=True) + 0.5 * b.shape[-1])
    return ((q - p) * np.log(q / p)).sum(-1)


def changed(reference, recent, shuffles=4000, seed=1):
    """How different are two periods, and how often does luck alone make such a difference? Returns (psi, chance)."""
    table = counts(reference, recent)
    real, total = float(psi(table[0], table[1])), table.sum(0)
    mixed = np.random.default_rng(seed).multivariate_hypergeometric(total, int(table[1].sum()), size=shuffles)
    return real, float((1 + (psi(total - mixed, mixed) >= real - 1e-12).sum()) / (shuffles + 1))


def error_share(pairs):
    """Sum of the errors divided by the sum of the true values, so 0.1 means that the model is wrong by 10 percent."""
    truth = sum(abs(t) for _, t in pairs)
    return sum(abs(p - t) for p, t in pairs) / truth if truth else 0.0


def error_interval(pairs, draws=2000, seed=1):
    data = np.array(pairs, dtype=float)
    errors, truth = np.abs(data[:, 0] - data[:, 1]), np.abs(data[:, 1])
    pick = np.random.default_rng(seed).integers(0, len(data), size=(draws, len(data)))
    sums = truth[pick].sum(1)
    low, high = np.quantile(errors[pick].sum(1) / np.where(sums == 0, 1, sums), [0.025, 0.975])
    return float(low), float(high)
