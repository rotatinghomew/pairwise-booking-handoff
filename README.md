# 设备预约分营后的成对主体与认领

预约平台拆分使用本地身份方、依赖方登记处和预约受理方提供的联调资料。回调均指向本机演练，不发送外部请求。

## 联调资料

`inputs/` 中每份 JSON 以该来源自己的记录编号为键。记录编号作用于对应来源，检测时可同时查询原始编号与业务引用。相关内容均为合成，回环只读来源用于本机开发。

- `relying.json`。同一 sector 的获准客户端共享一个成对身份域。回调 URI 逐条登记。revision 标明依赖方登记的有效代次，at 是停用或新登记的生效秒数。disabled 是登记处实际报告。
- `login.json`。本人核验事实以 issuer 及 subject 唯一区分，issuer 的 subject 为身份端内部标识，禁止由运营端用作跨扇区索引。一次交互有明确的客户端、回调及本人出示的演练修订。 local-issuer 公布本机 issuer、签名算法和本地时间约定。登记的 .invalid 地址是依赖方预先约定的标识，可通过本地模拟接口交换，不能向公网请求。
- `bookings.json`。预约登记号全站唯一，resource 属于相应承办单位。新旧记录有独立的 revision 和更新时间。time 为 UTC 时段，连同资源号一起识别用户看到的约定。
- `claims.json`。用户确认记录由身份端提供，给定依赖方运营人、客户端及其登记修订、预约、所见预约修订和本人主体。观察时间以开始后的秒数计。

## 运行

使用 CPython 3.11。本机的依赖方登记使用 RS256。联调环境依赖 OpenSSL 3，不需要访问外部身份方。

查看来源或读取一项观测。

```bash
python3 source_reader.py show
python3 source_reader.py show relying old
python3 source_reader.py serve --port 8172
```

读取端只监听回环地址。使用 `GET /observations` 列出来源，`GET /observations/{source}` 读一份原始资料，`GET /observations/{source}/{record}` 取一项记录。未登记的来源或记录返回 404。通过 `--inputs` 可以连接另一组相同格式的本地资料。

## 分营身份隔离与认领服务（idv/）

在本机实现一套完整的 OIDC 依赖方（RP）身份隔离与预约认领服务，全部模块只依赖
标准库和 `cryptography`（RS256，OpenSSL 3 后端；缺失时可回退 openssl 命令行）。

| 模块 | 职责 |
| --- | --- |
| `idv/clock.py` | 可回放的虚拟秒钟，复现停用/恢复/改签交错 |
| `idv/registry.py` | 依赖方登记名录：客户端、回调、扇区、代次与停用的唯一信任来源 |
| `idv/crypto.py` | 内存 RS256 密钥、JWT 签发/校验、JWKS 公布 |
| `idv/identities.py` | 身份端：已验证登录、一次性授权码、成对主体派生与令牌 |
| `idv/relying.py` | 通用 RP：授权码往返、state/nonce、回调与扇区校验 |
| `idv/bookings.py` | 预约台账：修订代次、改签独占、唯一当前办理方、事件留痕 |
| `idv/migration.py` | 认领受理：去向确认、版本失效、信任边界复核、办理权流转 |
| `idv/admin.py` | 园区管理员：按单个预约审计，不提供身份关联枚举 |
| `idv/web.py` | 回环 HTTP 路由（只监听 127.0.0.1） |
| `idv/app.py` | 由 inputs/ 装配整套服务 |

### 关键安全属性

- **成对主体（pairwise sub）**：身份端按 `HMAC(扇区, 内部主体)` 派生不透明
  sub。同一扇区的客户端（red-booking / red-mobile）识别同一个人；独立扇区
  （shared-park、red-only、blue-only）各自拿到无法对照、无法互推的标识。
  内部人员编号（issuer subject）从不进入 id_token 或任何运营端响应。
- **登录与客户端绑定**：授权码只能由完成该次已验证登录的客户端使用；在旧端
  进入过预约页不构成对新客户端的识别授权。授权码一次性、带寿命，换码时
  重新核对客户端与当时登记的回调；重放或换客户端/换回调一律 `invalid_grant`。
- **主体关联只归身份端解释**：`resolve_subject` 必须给出具体 sub 且限扇区，
  跨扇区 sub 解析失败；系统没有任何“列出全园区身份关联”的接口。
- **认领只在去向内部闭合**：用户先按具体运营方建确认单，再在该运营方完成
  本人新登录；确认时由身份端内部解释 sub，核对同一人、同一设备、同一订单。
  平台两侧主体编号从不互发，一次认领不给另一家任何控制权。
- **改签独占与版本保护**：同一预约任意时刻只有一个当前办理方能改签；旧端
  改签期间转移被拒，已落定的新修订让在途确认单变 `stale`，用户须确认新版
  本后重新认领，旧端改签不会被默默覆盖。
- **信任边界变更**：回调停用或扇区/代次变化时，未办完的认领置 stale 并要求
  按新边界重新登录；恢复后须用当前登记的客户端与新回调完成登录。已认领的
  预约继续由有权运营方办理，不自动送回旧端。
- **作用范围**：运营方视图与接口只返回本侧预约；旧端认领后保留本人操作
  历史与现行办理去向的只读视图，不再受理改签。管理员只能按预约号审计
  办理权流转，审计材料剔除一切主体字段。

### 端到端剧本与 HTTP 服务

```bash
# 进程内走通身份隔离 → 认领 → 改签冲突 → 停用恢复 → 管理员审计
python3 run_demo.py

# 同时在回环端口保持全部服务（idp/RP×4/受理/管理员）
python3 run_demo.py --serve
```

默认端口：idp 8180、park-original 8181、red-booking 8182、red-mobile 8183、
blue-booking 8184、认领受理 8190、管理员 8191。`.invalid` 回调由 RP 内的
回环传输映射改写为本机端口；映射只决定数据包送到哪里，回调 URI 仍逐条按
登记名录核对。

主要 HTTP 入口（均为 JSON）：

- `POST {rp}/login` → `GET {rp}/callback` → `GET {rp}/me`（Bearer 会话）
- `POST 8190/offers` 建去向确认单；`POST 8190/offers/{id}/confirm` 带运营方
  会话完成认领；`POST /offers/{id}/refresh` 按新版本刷新
- `POST 8190/bookings/{id}/rebook/begin|complete`（仅当前办理方）
- `GET 8190/bookings/{id}/offers` 办到一半时查询当前应去哪家
- `GET 8191/audit/{booking}`（管理员 Bearer 令牌）核对办理权流转

执行资料与联调入口检查。

```bash
python3 -m unittest discover -s tests -v
```

测试共 44 个用例，覆盖成对主体隔离、授权码一次性与客户端绑定、RS256 签名/
受众/nonce 校验、回调停用与恢复、同名他人拒绝、跨运营方认领拒绝、改签冲突
与 stale 刷新、双运营方独立办理、旧端只读视图、管理员审计边界，以及真实
回环端口的端到端流程。
