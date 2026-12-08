"""午间可领比例抽查。

抽查在一次发布冻结的不可变版本（Frame）上完成：每轮开始时读取一次 live 版本，
整轮抽样与估计都只引用该帧。闭店或新版发布即使与抽查并发，也不会撕裂本轮结果——
受影响窗口在下一版整批转为不可领；发布失败时 live 仍指向旧版，下一次成功发布后
新帧立即生效。

3 万窗口规模下，发布帧只构建一次并按 (generation, checksum) 缓存，后续每轮只做
内存抽样，p95 耗时控制在毫秒级。
"""

from threading import Lock

from app import policies, releases
from app.domain.availability import blackout_overlaps, remaining
from app.errors import BusinessError
from app.jsoncodec import integer
from app.sampling import Frame, Window, estimate as estimate_frame


class FrameCache:
    """按发布版本缓存不可变抽样框；checksum 不匹配时拒绝使用旧缓存。"""

    def __init__(self, max_entries=8):
        self._frames = {}
        self._order = []
        self._lock = Lock()
        self._max_entries = max_entries

    @staticmethod
    def _build(db, release):
        policy = policies.get(db, release["revision"])
        rows = releases.checked_snapshot(db, release)
        windows = tuple(
            Window(
                id=key,
                shop=row["shop"],
                available=(not blackout_overlaps(policy, row["shop"], row["start"], row["end"])
                           and remaining(row) >= 1),
            )
            for key, _, row in rows
        )
        return Frame(release["generation"], release["checksum"], windows)

    def get(self, db, release):
        key = (release["generation"], release["checksum"])
        with self._lock:
            frame = self._frames.get(key)
        if frame is not None:
            return frame
        # 构建在锁外执行：SQLite 读事务与 JSON 解析不应阻塞其他轮次读取旧帧。
        frame = self._build(db, release)
        with self._lock:
            current = self._frames.get(key)
            if current is not None:
                return current
            self._frames[key] = frame
            self._order.append(key)
            for stale in self._order[:-self._max_entries]:
                self._frames.pop(stale, None)
            del self._order[:-self._max_entries]
        return frame

    def clear(self):
        with self._lock:
            self._frames.clear()
            self._order.clear()


# 进程级缓存：同一 CatalogService 的所有 HTTP 工作线程共享不可变帧。
FRAME_CACHE = FrameCache()


def load_frame(db):
    """读取当前 live 发布并返回其不可变帧；一轮抽查只调用一次以固定版本。"""

    release = releases.active(db)
    if release is None:
        raise BusinessError("Publish a catalog before surveying")
    return FRAME_CACHE.get(db, release)


def estimate(db, sample_size=200, seed=0):
    size = integer(sample_size, "sample_size", 1, 2000)
    integer(seed, "seed", 0, 2**31 - 1)
    frame = load_frame(db)
    return estimate_frame(frame, size, seed)
