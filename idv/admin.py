"""园区管理员端。

管理员可以按 *单个预约登记号* 核对办理权流转，但身份端不向任何运营端或
管理端开放“全园区身份关联表”。本模块刻意不提供按主体列出预约/关联的
能力，审计事件中也剔除一切主体字段。
"""


class AdminError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class AdminService:
    def __init__(self, migration, bookings, admin_token):
        self.migration = migration
        self.bookings = bookings
        self.admin_token = admin_token

    def authenticate(self, token):
        if token != self.admin_token:
            raise AdminError("unauthorized", "管理员凭据无效")

    def booking_audit(self, token, booking_id):
        self.authenticate(token)
        booking = self.bookings.get(booking_id)
        trail = self.migration.audit_trail(booking_id)
        return {
            "booking": booking["booking"],
            "resource": booking["resource"],
            "time": booking["time"],
            "revision": booking["revision"],
            "current_operator": booking["current_operator"],
            "trail": trail,
        }

    def registry_snapshot(self, token):
        """管理员核对登记名录各代次（同样不含任何主体信息）。"""
        self.authenticate(token)
        return self.migration.registry.all_rows()
