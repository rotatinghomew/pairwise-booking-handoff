"""联调用虚拟秒钟。

观测资料里的 ``at`` / ``updated_at`` 都是“演练开始后的秒数”，整套服务
共用一个可显式拨快的时钟，便于复现登记停用、回调恢复、改签与认领的交错。
"""


class Clock:
    def __init__(self, start=0):
        self._now = int(start)

    def now(self):
        return self._now

    def set(self, second):
        self._now = int(second)
        return self._now

    def advance(self, seconds=1):
        self._now += int(seconds)
        return self._now
