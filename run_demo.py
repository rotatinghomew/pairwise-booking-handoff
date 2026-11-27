"""本机联调剧本：走通拆分后的身份隔离、认领、改签与审计全流程。

运行：

    python3 run_demo.py            # 进程内剧本（无需端口）
    python3 run_demo.py --serve    # 同时在回环端口启动全部 HTTP 服务

剧本时间线与 inputs/ 观测一致（单位：演练开始后的秒）。
"""
import argparse
import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from idv.app import Assembly, DEFAULT_PORTS  # noqa: E402
from idv.web import (make_admin_handler, make_idp_handler,  # noqa: E402
                     make_migration_handler, make_rp_handler, serve)


def line(title=""):
    print("\n" + "=" * 72)
    if title:
        print(title)
        print("-" * 72)


def show(label, value):
    print(f"[{label}]")
    print(json.dumps(value, ensure_ascii=False, indent=2))


def run_scenario(inputs_dir: Path):
    a = Assembly(inputs_dir, admin_token="park-admin-demo-token")
    clock = a.clock

    line("1. 身份端公布本机 OIDC 资料（RS256，内部主体绝不出端）")
    print("issuer:", a.idp.issuer, "| JWK kid:", a.idp.key.kid,
          "| 授权码寿命", a.idp.code_lifetime, "s")

    line("2. 同一人在三个扇区拿到互不相同、无法对照的成对主体")
    subs = {sector: a.idp.subject_for("person-126", sector)
            for sector in ("shared-park", "red-only", "blue-only")}
    show("pairwise subjects（内部编号 person-126 不出现）", subs)

    line("3. 旧端登录只识别旧扇区，不能据此进入新运营方扇区")
    clock.set(4)
    park_sid = a.login_flow("park-original", "owner-old")
    show("旧端 park-original 会话", a.rp("park-original").whoami(park_sid))

    line("4. 用户按具体运营方确认去向（t=11，red 承接 b-245）")
    clock.set(11)
    offer = a.migration.create_offer("b-245", "red", "red-booking")
    show("去向确认单（asked，不含内部编号）", offer)
    print("办到一半时可查当前应去哪家：")
    show("b-245 在途确认单", a.migration.pending_for_booking("b-245"))

    line("5. 必须在 red 侧完成本人的新登录后才能确认认领（t=12）")
    clock.set(12)
    red_sid = a.login_flow("red-booking", "owner-red")
    red_me = a.rp("red-booking").whoami(red_sid)
    show("red-booking 登录会话", red_me)
    # 同名但另一个人（person-305）的登录会被拒
    other_sid = a.login_flow("red-booking", "other-red")
    try:
        a.migration.confirm(offer["offer_id"],
                            a.rp("red-booking").session(other_sid))
    except Exception as exc:
        print(f"同名他人 person-305 认领被拒：{getattr(exc, 'code', '')} {exc}")

    line("6. 旧端 t=17 改签、t=18 新修订生效；在途认领变 stale 而非被覆盖")
    clock.set(17)
    a.migration.begin_rebook("b-245",
                             a.rp("park-original").session(park_sid))
    clock.set(18)
    show("旧端改签落定后的预约", a.bookings.get("b-245"))
    try:
        a.migration.confirm(offer["offer_id"],
                            a.rp("red-booking").session(red_sid))
    except Exception as exc:
        print(f"按旧版本确认被拒：{getattr(exc, 'code', '')} {exc}")
    stale = a.migration.get_offer(offer["offer_id"])
    show("确认单状态", stale.public_view())

    line("7. 用户确认实际有效的新版本后重新认领")
    refreshed = a.migration.refresh_offer(offer["offer_id"])
    show("刷新后的确认单", refreshed)
    confirmed = a.migration.confirm(
        offer["offer_id"], a.rp("red-booking").session(red_sid))
    show("认领完成", confirmed)
    show("b-245 当前办理方", a.bookings.get("b-245"))

    line("8. 回调停用/恢复：在途认领按新信任边界重新开始")
    # blue 的 b-989 确认单在停用窗口之前建立
    clock.set(16)
    offer2 = a.migration.create_offer("b-989", "blue", "blue-booking")
    # red 回调在 t=19 被停用，构造一张 red 在途单验证阻断
    red_offer2 = a.migration.create_offer("b-245", "red", "red-booking")
    clock.set(20)
    try:
        a.migration.confirm(red_offer2["offer_id"],
                            a.rp("red-booking").session(red_sid))
    except Exception as exc:
        print(f"停用窗口确认被拒（须重来）：{getattr(exc, 'code', '')} {exc}")
    clock.set(23)  # red-restored：revision 5、新回调
    a.migration.refresh_offer(red_offer2["offer_id"])
    restored_sid = a.login_flow("red-booking", "owner-red-restored")
    show("用当前登记的客户端/回调完成新登录",
         a.rp("red-booking").whoami(restored_sid))
    # blue 的 b-989 独立认领，不受 red 边界变化影响
    blue_sid = a.login_flow("blue-booking", "owner-blue")
    blue_done = a.migration.confirm(
        offer2["offer_id"], a.rp("blue-booking").session(blue_sid))
    show("blue 独立认领 b-989", blue_done)

    line("9. 运营方作用范围：各自只看得到自己一侧")
    show("red 视图", a.migration.operator_view(
        a.rp("red-booking").session(restored_sid)))
    show("blue 视图", a.migration.operator_view(
        a.rp("blue-booking").session(blue_sid)))

    line("10. 园区管理员按预约核对办理权流转（无主体编号、无关联枚举）")
    report = a.admin.booking_audit("park-admin-demo-token", "b-245")
    show("b-245 审计轨迹", report)
    return a


def serve_all(a: Assembly):
    servers = []
    factories = [
        ("idp", make_idp_handler(a.idp)),
        ("park-original", make_rp_handler(a.rp("park-original"))),
        ("red-booking", make_rp_handler(a.rp("red-booking"))),
        ("red-mobile", make_rp_handler(a.rp("red-mobile"))),
        ("blue-booking", make_rp_handler(a.rp("blue-booking"))),
        ("migration", make_migration_handler(a.migration)),
        ("admin", make_admin_handler(a.admin)),
    ]
    for name, handler in factories:
        port = DEFAULT_PORTS[name]
        server = serve(handler, port)
        if name in a.rps:
            a.rps[name].rebind_loopback(f"http://127.0.0.1:{port}")
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        servers.append(server)
        print(f"  {name:14s} http://127.0.0.1:{port}")
    print("\n仅监听回环地址，Ctrl+C 退出。")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        for server in servers:
            server.shutdown()


def main():
    parser = argparse.ArgumentParser(description="本机 OIDC 隔离与预约认领联调")
    parser.add_argument("--inputs", type=Path,
                        default=Path(__file__).resolve().parent / "inputs")
    parser.add_argument("--serve", action="store_true",
                        help="剧本结束后保持回环 HTTP 服务运行")
    args = parser.parse_args()
    assembly = run_scenario(args.inputs)
    if args.serve:
        line("回环 HTTP 服务已就绪")
        serve_all(assembly)


if __name__ == "__main__":
    main()
