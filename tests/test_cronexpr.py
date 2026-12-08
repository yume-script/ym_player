from datetime import datetime

import pytest

from ym_player.cronexpr import Cron, next_times, prev_time


def test_fields():
    c = Cron("*/15 4-6,22 * * *")
    assert c.minutes == {0, 15, 30, 45} and c.hours == {4, 5, 6, 22}
    assert Cron("0 0 * * 7").dows == {0} and Cron("0 0 * * mon-fri").dows == {1, 2, 3, 4, 5}
    assert Cron("0 0 1 jan *").months == {1}
    assert Cron("5/20 * * * *").minutes == {5, 25, 45}


@pytest.mark.parametrize("bad", ["", "* * * *", "* * * * * *", "60 * * * *", "* 24 * * *", "* * 0 * *",
                                 "* * * 13 *", "* * * * 8", "5-1 * * * *", "*/0 * * * *", "0 0 31 2 *"])
def test_bad(bad):
    with pytest.raises(ValueError):
        Cron(bad)


def test_prev_next():
    d = datetime(2026, 12, 8, 10, 30)   # 화요일
    c = Cron("0 4,16 * * *")
    assert c.prev_at_or_before(d) == datetime(2026, 12, 8, 4, 0)
    assert c.next_after(d) == datetime(2026, 12, 8, 16, 0)
    assert c.prev_at_or_before(datetime(2026, 12, 8, 4, 0)) == datetime(2026, 12, 8, 4, 0)   # 딱 그 시각 포함
    assert c.next_after(datetime(2026, 12, 8, 16, 0)) == datetime(2026, 12, 9, 4, 0)       # 다음은 뒤로
    assert Cron("30 6 * * sat").prev_at_or_before(d) == datetime(2026, 12, 5, 6, 30)
    assert Cron("0 0 29 2 *").next_after(d) == datetime(2028, 2, 29, 0, 0)


def test_day_or_weekday():
    """일과 요일을 둘 다 정하면 둘 중 하나 (보통 cron과 같음)"""
    c = Cron("0 0 1 * mon")
    assert c.day_ok(datetime(2026, 12, 1)) and c.day_ok(datetime(2026, 12, 7)) and not c.day_ok(datetime(2026, 12, 8))


def test_epoch_helpers():
    now = datetime(2026, 12, 8, 10, 30).timestamp()
    assert prev_time("0 4 * * *", now) == datetime(2026, 12, 8, 4, 0).timestamp()
    assert next_times("0 */6 * * *", now, 3) == [datetime(2026, 12, 8, h).timestamp() for h in (12, 18)] + \
        [datetime(2026, 12, 9, 0).timestamp()]
