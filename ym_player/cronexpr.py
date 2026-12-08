"""crontab 형식(분 시 일 월 요일) 시간표 - 외부 라이브러리 없이.

- 필드마다 `*`, 숫자, 범위 `a-b`, 목록 `a,b`, 간격 `*/n` · `a-b/n` · `a/n`
- 요일 0~7 (0·7 = 일요일), 월·요일 이름(jan, mon …)도 됨
- 일과 요일을 둘 다 정하면 둘 중 하나만 맞아도 됨 (보통 cron과 같음)
- 시각 계산은 tz(datetime tzinfo, None이면 로컬)를 기준으로 한다
"""
from datetime import datetime, timedelta

_NAMES = {
    3: {n: i + 1 for i, n in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))},
    4: {n: i for i, n in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat"))},
}
_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_LABELS = ("분", "시", "일", "월", "요일")
SEARCH_DAYS = 366 * 5   # 이 안에 한 번도 안 맞으면 (2월 30일 같은 것) 없는 것으로


def _num(text, idx):
    text = text.strip().lower()
    if text in _NAMES.get(idx, {}):
        return _NAMES[idx][text]
    if not text.isdigit():
        raise ValueError
    return int(text)


def _field(text, idx):
    lo, hi = _RANGES[idx]
    out = set()
    for part in text.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            step = _num(s, -1)
            if step < 1:
                raise ValueError
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = (_num(x, idx) for x in part.split("-", 1))
        else:
            a = _num(part, idx)
            b = hi if step > 1 else a
        if not (lo <= a <= b <= hi):
            raise ValueError
        out.update(range(a, b + 1, step))
    return out


class Cron:
    def __init__(self, expr):
        self.expr = " ".join(str(expr or "").split())
        parts = self.expr.split(" ")
        if len(parts) != 5:
            raise ValueError(f"crontab 형식은 '분 시 일 월 요일' 다섯 칸입니다 (예: 0 4,16 * * *): {expr!r}")
        fields = []
        for i, p in enumerate(parts):
            try:
                fields.append(_field(p, i))
            except (ValueError, TypeError):
                raise ValueError(f"crontab의 {_LABELS[i]} 칸이 잘못됐습니다: {p!r}") from None
        self.minutes, self.hours, self.days, self.months, dow = fields
        self.dows = {d % 7 for d in dow}
        self.any_day, self.any_dow = parts[2] == "*", parts[4] == "*"
        self._sorted_h = sorted(self.hours)
        self._sorted_m = sorted(self.minutes)
        if self.next_after(datetime(2000, 1, 1)) is None:
            raise ValueError(f"crontab이 한 번도 맞는 날이 없습니다: {expr!r}")

    def day_ok(self, d):
        if d.month not in self.months:
            return False
        dom, dow = d.day in self.days, (d.weekday() + 1) % 7 in self.dows
        if self.any_day or self.any_dow:
            return dom and dow
        return dom or dow

    def prev_at_or_before(self, when):
        """when(datetime) 이하에서 가장 늦게 맞는 시각, 없으면 None"""
        when = when.replace(second=0, microsecond=0)
        day = when.replace(hour=0, minute=0)
        for i in range(SEARCH_DAYS):
            if self.day_ok(day):
                for h in reversed(self._sorted_h):
                    for m in reversed(self._sorted_m):
                        t = day.replace(hour=h, minute=m)
                        if t <= when:
                            return t
            day = (day - timedelta(days=1)).replace(hour=0, minute=0)
        return None

    def next_after(self, when):
        """when(datetime) 보다 뒤에서 처음 맞는 시각, 없으면 None"""
        when = when.replace(second=0, microsecond=0)
        day = when.replace(hour=0, minute=0)
        for i in range(SEARCH_DAYS):
            if self.day_ok(day):
                for h in self._sorted_h:
                    for m in self._sorted_m:
                        t = day.replace(hour=h, minute=m)
                        if t > when:
                            return t
            day = (day + timedelta(days=1)).replace(hour=0, minute=0)
        return None


def prev_time(expr, now, tz=None):
    """now(epoch 초) 이하에서 crontab이 마지막으로 맞은 때 (epoch 초), 없으면 0"""
    t = Cron(expr).prev_at_or_before(datetime.fromtimestamp(now, tz))
    return t.timestamp() if t else 0


def next_times(expr, now, count=3, tz=None):
    """now(epoch 초) 뒤로 crontab이 맞는 때 count개 (epoch 초)"""
    c, cur, out = Cron(expr), datetime.fromtimestamp(now, tz), []
    while len(out) < count:
        cur = c.next_after(cur)
        if cur is None:
            break
        out.append(cur.timestamp())
    return out
