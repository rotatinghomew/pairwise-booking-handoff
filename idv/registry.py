"""依赖方登记名录（信任边界的唯一来源）。

每条登记描述一个依赖方：运营方、客户端号、回调 URI、所属扇区、有效代次。
带 ``disabled`` 的条目表示该客户端/回调在 ``at`` 时刻被停用；不带
``disabled`` 的后续条目是重新登记（回调可能变更、代次递增）。

身份端、依赖方、认领服务在任何一次安全判断时都向登记名录查询“此刻有效”
的登记，而不是缓存旧结论——这样扇区调整或回调停用才能让在途认领按新
信任边界重新开始。
"""


class RegistryError(Exception):
    """登记名录拒绝某次解析。"""


class Registry:
    def __init__(self, rows):
        # 保留登记的原始顺序与全部代次，便于管理员审计。
        self._rows = [dict(row, key=key) for key, row in rows.items()]

    def all_rows(self):
        return [dict(row) for row in self._rows]

    def rows_for(self, client_id):
        return [dict(row) for row in self._rows if row["client"] == client_id]

    def effective(self, client_id, at):
        """返回该客户端在 ``at`` 秒时生效的登记。

        规则：取生效时间不晚于 ``at`` 的最新一条；若该条是停用条目，
        客户端此刻没有有效登记，抛出 :class:`RegistryError`。
        """
        candidates = [
            row for row in self._rows
            if row["client"] == client_id and row.get("at", 0) <= at
        ]
        if not candidates:
            raise RegistryError(f"客户端 {client_id} 在 {at}s 尚无登记")
        latest = max(candidates, key=lambda row: (row.get("at", 0), row["revision"]))
        if latest.get("disabled"):
            raise RegistryError(f"客户端 {client_id} 的回调已被管理员停用")
        return dict(latest)

    def require_callback(self, client_id, redirect_uri, at):
        """授权请求/换码时逐条核对回调 URI。"""
        row = self.effective(client_id, at)
        if redirect_uri != row["callback"]:
            raise RegistryError(
                f"回调 {redirect_uri} 与登记的 {row['callback']} 不一致"
            )
        return row

    def require_revision(self, client_id, relying_revision, at):
        """认领确认核对依赖方登记代次，旧代次必须按新边界重来。"""
        row = self.effective(client_id, at)
        if relying_revision != row["revision"]:
            raise RegistryError(
                f"登记代次已由 {relying_revision} 变更为 {row['revision']}，须重新登录"
            )
        return row

    @classmethod
    def from_source(cls, records):
        return cls(records)
