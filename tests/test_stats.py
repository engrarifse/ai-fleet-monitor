"""The statistics decide if somebody gets a message in the night. So their error rates are measured."""
import random

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fleet import stats


def alarm_after(rate, seed, most):
    r, answers = random.Random(seed), []
    wrong, right, value = 1.7918, -0.3054, 0.0
    for n in range(1, most + 1):
        ok = r.random() < rate
        answers.append(ok)
        value = max(0.0, value + (right if ok else wrong))
        if value >= stats.ALARM:
            assert stats.suspicion(answers[-60:], 0.95, 0.70)[1]
            return n
    return None


def test_a_good_agent_rarely_makes_an_alarm():
    """98 percent right: fewer than 5 of 100 agents make an alarm in 2000 questions."""
    assert sum(alarm_after(0.98, s, 2000) is not None for s in range(100)) < 5


def test_a_bad_agent_is_found_fast():
    """60 percent right: found after about 12 questions, and always in 100."""
    found = [alarm_after(0.60, s, 100) for s in range(200)]
    assert None not in found and sorted(found)[100] <= 15


def test_one_wrong_answer_is_only_luck():
    assert not stats.suspicion([1] * 20 + [0] + [1] * 5, 0.95, 0.7)[1]


def test_the_alarm_ends_after_enough_right_answers():
    bad = [1] * 10 + [0] * 30
    assert stats.suspicion(bad, 0.95, 0.7)[1] and stats.suspicion(bad + [1] * 5, 0.95, 0.7)[1]
    assert not stats.suspicion(bad + [1] * 16, 0.95, 0.7)[1]


@given(st.lists(st.booleans(), max_size=200))
def test_suspicion_has_limits(answers):
    assert 0 <= stats.suspicion(answers, 0.95, 0.7)[0] <= 1.25 * stats.ALARM


def test_a_slow_rise_is_found_because_the_start_stays_fixed():
    values = [100 + n % 3 for n in range(20)]
    assert stats.higher_than_usual(values + [101, 180, 102]) is None
    assert stats.higher_than_usual(values + [100 + n for n in range(1, 30)]) is None
    assert stats.higher_than_usual(values + [100 + n for n in range(1, 60)])[0] == 101
    assert stats.higher_than_usual(values[:10] + [900] * 3) is None


@pytest.mark.parametrize("kind", ["numbers", "words"])
def test_drift(kind):
    r = random.Random(3)
    make = (lambda move: [r.gauss(100 + move, 20) for _ in range(300)]) if kind == "numbers" else (lambda move: [r.choice("AAAB" + "C" * move) for _ in range(300)])
    size, chance = stats.changed(make(0), make(25 if kind == "numbers" else 3))
    assert size > 0.2 and chance < 0.001
    false = sum(c < 0.05 for c in (stats.changed(make(0), make(0), shuffles=500, seed=n)[1] for n in range(200)))
    assert false <= 20      # about 10 are right for 5 percent


def test_drift_with_little_data_needs_more_than_a_high_number():
    """With 30 rows the index alone is often above 0.2, although nothing changed."""
    r = random.Random(5)
    both = [stats.changed([r.gauss(0, 1) for _ in range(300)], [r.gauss(0, 1) for _ in range(30)], shuffles=2000, seed=n) for n in range(100)]
    assert sum(size >= 0.2 for size, _ in both) > 20 and sum(size >= 0.2 and chance < 0.001 for size, chance in both) == 0


def test_error():
    assert stats.error_share([(90, 100), (220, 200)]) == pytest.approx(0.1) and stats.error_share([(1, 0)]) == 0
    low, high = stats.error_interval([(90, 100), (110, 100)] * 50)
    assert low == pytest.approx(0.1) == pytest.approx(high)


@settings(max_examples=50)
@given(st.integers(0, 50), st.integers(1, 50))
def test_wilson(hits, runs):
    low, high = stats.wilson(min(hits, runs), runs)
    assert 0 <= low <= min(hits, runs) / runs + 1e-9 and min(hits, runs) / runs - 1e-9 <= high <= 1
