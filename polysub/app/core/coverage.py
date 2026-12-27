"""區間集合：記錄影片中已辨識／已翻譯的時間範圍（自動合併）。"""
from __future__ import annotations

import bisect
from typing import Iterable, Iterator

EPS = 1e-6


class IntervalSet:
    """不重疊、已排序的半開區間 [a, b) 集合。相接（間隔 ≤ join）的區間會合併。"""

    def __init__(self, items: Iterable[tuple[float, float]] = (), join: float = 0.05):
        self.join = join
        self._iv: list[list[float]] = []
        for a, b in items:
            self.add(a, b)

    # --- 修改 ---
    def add(self, a: float, b: float) -> None:
        if b - a <= EPS:
            return
        starts = [iv[0] for iv in self._iv]
        i = bisect.bisect_left(starts, a)
        # 往前看一個，可能跟前一個重疊或相接
        if i > 0 and self._iv[i - 1][1] + self.join >= a:
            i -= 1
        j = i
        na, nb = a, b
        while j < len(self._iv) and self._iv[j][0] <= nb + self.join:
            na = min(na, self._iv[j][0])
            nb = max(nb, self._iv[j][1])
            j += 1
        self._iv[i:j] = [[na, nb]]

    def remove(self, a: float, b: float) -> None:
        if b - a <= EPS:
            return
        out: list[list[float]] = []
        for x, y in self._iv:
            if y <= a or x >= b:
                out.append([x, y])
                continue
            if x < a:
                out.append([x, a])
            if y > b:
                out.append([b, y])
        self._iv = out

    def clear(self) -> None:
        self._iv.clear()

    # --- 查詢 ---
    def __iter__(self) -> Iterator[tuple[float, float]]:
        return (tuple(iv) for iv in self._iv)  # type: ignore[misc]

    def __len__(self) -> int:
        return len(self._iv)

    def intervals(self) -> list[tuple[float, float]]:
        return [(a, b) for a, b in self._iv]

    def contains(self, t: float) -> bool:
        return self._find(t) is not None

    def _find(self, t: float) -> int | None:
        starts = [iv[0] for iv in self._iv]
        i = bisect.bisect_right(starts, t + EPS) - 1
        if i >= 0 and self._iv[i][0] - EPS <= t < self._iv[i][1] - EPS:
            return i
        return None

    def covered_until(self, t: float, tol: float = 0.0) -> float:
        """從 t 開始連續覆蓋到哪裡；t 本身沒被覆蓋時回傳 t。tol：容許的小縫隙。"""
        i = self._find(t)
        if i is None:
            return t
        end = self._iv[i][1]
        k = i + 1
        while tol > 0 and k < len(self._iv) and self._iv[k][0] - end <= tol:
            end = self._iv[k][1]
            k += 1
        return end

    def total(self, a: float = 0.0, b: float = float("inf")) -> float:
        s = 0.0
        for x, y in self._iv:
            lo, hi = max(x, a), min(y, b)
            if hi > lo:
                s += hi - lo
        return s

    def gaps(self, a: float, b: float) -> list[tuple[float, float]]:
        """[a, b) 中沒有被覆蓋的部分。"""
        out = []
        cur = a
        for x, y in self._iv:
            if y <= cur:
                continue
            if x >= b:
                break
            if x > cur:
                out.append((cur, min(x, b)))
            cur = max(cur, y)
            if cur >= b:
                break
        if cur < b:
            out.append((cur, b))
        return [(x, y) for x, y in out if y - x > EPS]

    def first_gap(self, a: float, b: float) -> tuple[float, float] | None:
        g = self.gaps(a, b)
        return g[0] if g else None

    def next_start_after(self, t: float) -> float | None:
        for x, _ in self._iv:
            if x > t + EPS:
                return x
        return None

    def minus(self, holes: list[tuple[float, float]]) -> "IntervalSet":
        """回傳 self − holes（holes 需依開始時間排序）；O(n + m)。"""
        out = IntervalSet(join=self.join)
        res: list[list[float]] = []
        j = 0
        m = len(holes)
        for a, b in self._iv:
            cur = a
            while j < m and holes[j][1] <= cur:
                j += 1
            k = j
            while k < m and holes[k][0] < b:
                ha, hb = holes[k]
                if ha > cur:
                    res.append([cur, ha])
                cur = max(cur, hb)
                if cur >= b:
                    break
                k += 1
            if cur < b:
                res.append([cur, b])
        out._iv = [iv for iv in res if iv[1] - iv[0] > EPS]
        return out

    def copy(self) -> "IntervalSet":
        c = IntervalSet(join=self.join)
        c._iv = [list(iv) for iv in self._iv]
        return c
