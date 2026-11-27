"""设备预约分营后的本机 OIDC 依赖方隔离与预约认领服务。

模块划分：

- ``clock``     可回放的虚拟秒钟（联调观测以“开始后的秒数”计时）
- ``registry``  依赖方登记名录：客户端、回调、扇区、有效代次与停用
- ``crypto``    RS256 签发/校验（优先 cryptography，缺失时回退 OpenSSL 3 命令行）
- ``identities`` 身份端：核验登录、授权码、成对主体与令牌
- ``relying``   通用依赖方应用：授权码往返、nonce/state、回调校验
- ``bookings``  预约台账：修订代次、唯一当前办理方、改签历史
- ``migration`` 认领受理：去向确认、信任边界复核、办理权流转
- ``admin``     园区管理员审计视图
- ``web``       回环 HTTP 路由与会话小工具
- ``app``       由 inputs/ 联调资料装配整套服务
"""

__all__ = [
    "clock",
    "registry",
    "crypto",
    "identities",
    "relying",
    "bookings",
    "migration",
    "admin",
    "web",
    "app",
]
